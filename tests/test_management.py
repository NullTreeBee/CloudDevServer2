import copy
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock

from clouddev.api import route, actor_from_event
from clouddev.config import WorkspaceConfig
from clouddev.state import initial_state, new_request, approve, active, meter, request_stop, schedule_backup
from clouddev.runner import step, user_data
from clouddev.releases import validate_release, FILES
from clouddev.store import DynamoStore, Conflict
import base64

NOW=datetime(2026,12,30,12,tzinfo=timezone.utc)
ID="test-request-12345678"
ROOT=Path(__file__).resolve().parents[1]


def state():
    s=initial_state(WorkspaceConfig().to_dict())
    s["volume_id"]="vol-0123456789abcdef"
    return s


def event(path,body=None,group="[administrators]",token="access",age=0):
    return {"rawPath":path,"body":json.dumps(body) if body is not None else "",
        "requestContext":{"http":{"method":"GET" if body is None else "POST"},"authorizer":{"jwt":{"claims":{
            "token_use":token,"client_id":"test","sub":"admin","cognito:groups":group,"auth_time":str(NOW.timestamp()-age)}}}}}


class Memory:
    def __init__(self,s=None):self.s=s or state()
    def read(self,default):return copy.deepcopy(self.s)
    def write(self,previous,updated):
        if previous["revision"]!=self.s["revision"]:raise Conflict
        self.s=copy.deepcopy(updated);self.s["revision"]+=1;return self.s


class ApiTests(unittest.TestCase):
    def call(self,ev,store=None,secure=None):
        return route(ev,store or Memory(),state(),"test",NOW,"eu-west-2",secure,"abc12345")

    def test_no_auth_wrong_token_and_nonadmin(self):
        for ev in ({"rawPath":"/api/status"},event("/api/status",group="users"),event("/api/status",token="id")):
            self.assertEqual(self.call(ev)["statusCode"],403)
        self.assertEqual(self.call(event("/api/status"))["statusCode"],200)

    def test_fresh_auth_required_for_mutation(self):
        self.assertEqual(self.call(event("/api/jobs",{"id":ID,"action":"install"},age=901))["statusCode"],403)
        self.assertEqual(self.call(event("/api/status",age=901))["statusCode"],200)

    def test_idempotent_install_request_and_approval(self):
        store=Memory();ev=event("/api/jobs",{"id":ID,"action":"install"})
        self.assertEqual(self.call(ev,store)["statusCode"],202)
        self.assertEqual(self.call(ev,store)["statusCode"],202)
        self.assertEqual(len(store.s["jobs"]),1)
        job=active(store.s)
        wrong=event("/api/approve",{"id":ID,"digest":"invalid"})
        self.assertEqual(self.call(wrong,store)["statusCode"],400)
        good=event("/api/approve",{"id":ID,"digest":job["plan_digest"]})
        self.assertEqual(self.call(good,store)["statusCode"],202)
        self.assertEqual(active(store.s)["status"],"queued")

    def test_pair_secret_not_in_state_or_response(self):
        s=state();s["instance_id"]="i-test";store=Memory(s);secure=Mock()
        key="tskey-auth-ABCDEFGHIJKL123456"
        response=self.call(event("/api/pair",{"id":ID,"key":key}),store,secure)
        self.assertEqual(response["statusCode"],202)
        self.assertNotIn(key,json.dumps(store.s))
        self.assertNotIn(key,response["body"])
        secure.put_parameter.assert_called_once_with(Name=f"/clouddev2/abc12345/pair/{ID}",Value=key,Type="SecureString",Overwrite=False)

    def test_configuration_region_and_unknown_fields(self):
        for config in ({"region":"us-east-1"},{"aws_secret_access_key":"no"}):
            self.assertEqual(self.call(event("/api/jobs",{"id":ID,"action":"configure","config":config}))["statusCode"],400)

    def test_reject_arbitrary_commands(self):
        self.assertEqual(self.call(event("/api/jobs",{"id":ID,"action":"shell"}))["statusCode"],400)


class StateTests(unittest.TestCase):
    def test_restore_requires_existing_snapshot_and_no_compute(self):
        s=state()
        with self.assertRaises(ValueError):new_request(s,"restore",ID,"admin",{"snapshot_id":"snap-other"},NOW)
        s["snapshots"]=["snap-valid"]
        s,j=new_request(s,"restore",ID,"admin",{"snapshot_id":"snap-valid"},NOW)
        with self.assertRaises(ValueError):approve(s,ID,j["plan_digest"],"admin",False,NOW)
        self.assertEqual(active(approve(s,ID,j["plan_digest"],"admin",True,NOW))["status"],"queued")

    def test_exclusive_mutation_and_expiry(self):
        s,j=new_request(state(),"install",ID,"admin",None,NOW)
        with self.assertRaises(ValueError):new_request(s,"install","different-request-id","admin",None,NOW)
        with self.assertRaises(ValueError):approve(s,ID,j["plan_digest"],"admin",False,NOW+timedelta(hours=1))

    def test_persistent_meter_rollover(self):
        s=meter(state(),NOW,True)
        s=meter(s,NOW+timedelta(minutes=10),False)
        self.assertEqual(s["runtime_seconds"],600)
        s=meter(s,NOW+timedelta(days=3),True)
        self.assertEqual(s["runtime_seconds"],0)

    def test_scheduled_backup_opt_in_only_when_stopped(self):
        s=state();s["instance_id"]="i-test";s["power"]="stopped"
        self.assertIsNone(active(schedule_backup(s,NOW)))
        s["config"]["backup_interval_hours"]=24
        self.assertEqual(active(schedule_backup(s,NOW))["status"],"queued")
        s["power"]="running"
        self.assertIsNone(active(schedule_backup(s,NOW)))
        s["power"]="stopped";s["snapshots"]=["snap"+str(i) for i in range(7)]
        self.assertIsNone(active(schedule_backup(s,NOW)))

    def test_store_uses_conditional_revision(self):
        client=Mock();client.get_item.return_value={}
        st=DynamoStore(client,"table","abc12345")
        s=st.read(state())
        old=copy.deepcopy(s)
        updated=st.write(old,s)
        self.assertEqual(updated["revision"],1)
        self.assertIn("attribute_not_exists",client.put_item.call_args.kwargs["ConditionExpression"])
        st.write(updated,updated)
        self.assertEqual(client.put_item.call_args.kwargs["ConditionExpression"],"#r = :old")


class RunnerTests(unittest.TestCase):
    def workspace(self,instance=None):
        obj=Mock()
        obj.owned_instances.return_value=instance
        obj.resize_volume.return_value=True
        obj.env={"ERGO_ALLOWED":"true"}
        obj.volume="vol-0123456789abcdef"
        return obj

    def approved(self,s,action,proposed=None):
        s,j=new_request(s,action,ID,"admin",proposed,NOW)
        return approve(s,ID,j["plan_digest"],"admin",True,NOW)

    def test_install_persists_running_before_launch_and_waits_for_health(self):
        ws=self.workspace();s=self.approved(state(),"install")
        s=step(s,ws,NOW);ws.launch.assert_not_called()
        self.assertEqual(active(s)["status"],"running")
        ws.launch.return_value="i-test"
        s=step(s,ws,NOW+timedelta(minutes=1))
        self.assertEqual(s["instance_id"],"i-test")
        # EC2 describe may be briefly stale.
        s=step(s,ws,NOW+timedelta(minutes=2))
        self.assertEqual(ws.launch.call_count,1)
        ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        ws.attach.return_value=True;ws.health.return_value=("ready",None)
        s=step(s,ws,NOW+timedelta(minutes=3))
        self.assertIsNone(active(s))

    def test_destroy_never_terminates_before_snapshot_and_detach(self):
        s=state();s["instance_id"]="i-test";ws=self.workspace({"InstanceId":"i-test","State":{"Name":"stopped"}})
        s=step(self.approved(s,"destroy-workspace"),ws,NOW)
        ws.snapshot.return_value={"State":"pending","SnapshotId":"snap-a"}
        s=step(s,ws,NOW+timedelta(minutes=1));ws.ec2.terminate_instances.assert_not_called()
        ws.snapshot.return_value={"State":"completed","SnapshotId":"snap-a"}
        ws.volume_info.return_value={"State":"in-use","Attachments":[{"InstanceId":"i-test","State":"attached"}]}
        s=step(s,ws,NOW+timedelta(minutes=2));ws.ec2.detach_volume.assert_called_once();ws.ec2.terminate_instances.assert_not_called()
        ws.volume_info.return_value={"State":"available"}
        s=step(s,ws,NOW+timedelta(minutes=3));ws.ec2.terminate_instances.assert_called_once()
        ws.owned_instances.return_value=None
        s=step(s,ws,NOW+timedelta(minutes=4))
        self.assertIsNone(s["instance_id"]);self.assertIn("snap-a",s["snapshots"])
        self.assertEqual(s["volume_id"],"vol-0123456789abcdef")

    def test_runtime_limit_stops_even_without_active_job(self):
        s=state();s["instance_id"]="i-test";s["runtime_month"]="2026-12";s["runtime_seconds"]=60*3600
        ws=self.workspace({"InstanceId":"i-test","State":{"Name":"running"}})
        result=step(s,ws,NOW)
        ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])
        self.assertEqual(result["power"],"stopping")

    def test_emergency_stop_while_job_active(self):
        s=state();s["instance_id"]="i-test";ws=self.workspace({"InstanceId":"i-test","State":{"Name":"running"}})
        s,j=new_request(s,"stop",ID,"admin",None,NOW)
        s=request_stop(s,"admin",NOW)
        s=step(s,ws,NOW);ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])
        ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"stopped"}}
        s=step(s,ws,NOW+timedelta(minutes=1))
        self.assertIsNone(active(s));self.assertNotIn("stop_requested",s)

    def test_restore_retains_previous_volume(self):
        s=state();s["snapshots"]=["snap-a"];ws=self.workspace()
        s=step(self.approved(s,"restore",{"snapshot_id":"snap-a"}),ws,NOW)
        ws.restore.return_value={"State":"available","VolumeId":"vol-restored","Size":40}
        s=step(s,ws,NOW+timedelta(minutes=1))
        self.assertEqual(s["volume_id"],"vol-restored")
        self.assertEqual(s["retained_volumes"],["vol-0123456789abcdef"])

    def test_user_data_size_and_no_secret_configuration(self):
        assets={dest:(ROOT/"cloud-init"/src).read_text() for dest,src in (
            ("dev-bootstrap","bootstrap.sh"),("dev-runtime.py","runtime_guard.py"),("dev-ergo-token.py","ergo_token.py"),("dev-files.py","files.py"))}
        result=user_data(assets,"vol-0123456789abcdef",WorkspaceConfig().to_dict(),"clouddev2-abc12345")
        self.assertLess(len(result.encode()),16384)
        self.assertEqual(result,user_data(assets,"vol-0123456789abcdef",WorkspaceConfig().to_dict(),"clouddev2-abc12345"))
        self.assertIn("vol-0123456789abcdef eu-west-2 2 clouddev2-abc12345 false true 60",result)


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location("builder",ROOT/"tools"/"build.py")
        cls.builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(cls.builder)
        cls.template=cls.builder.template()

    def test_isolated_template_security_boundaries(self):
        r=self.template["Resources"]
        self.assertNotIn("SecurityGroupIngress",r["SecurityGroup"]["Properties"])
        self.assertTrue(r["WorkspaceDisk"]["Properties"]["Encrypted"])
        self.assertEqual(r["WorkspaceDisk"]["DeletionPolicy"],"Retain")
        self.assertTrue(r["Pool"]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"])
        self.assertEqual(r["Pool"]["Properties"]["MfaConfiguration"],"ON")
        self.assertEqual(r["RunnerFunction"]["Properties"]["ReservedConcurrentExecutions"],1)
        for resource in r.values():
            p=resource["Properties"]
            if resource["Type"]=="AWS::ApiGatewayV2::Route" and "/api/" in p["RouteKey"]:
                self.assertEqual(p["AuthorizationType"],"JWT")
        self.assertLess(len(json.dumps(self.template).encode()),1024*1024)

    def test_committed_installer_matches_source(self):
        expected=json.dumps(self.builder.template(),sort_keys=True,separators=(",",":")).encode()
        self.assertEqual((ROOT/"installer"/"clouddev2-bootstrap.json").read_bytes(),expected)

    def test_bundles_execute_and_load_entrypoints(self):
        # Each bundle is self-contained alongside the AWS runtime's boto3. Compile
        # and load its modules without invoking the AWS entrypoint.
        for name in ("ApiFunction","RunnerFunction","StaticFunction","RecoveryFunction","UpdaterFunction"):
            source=self.template["Resources"][name]["Properties"]["Code"]["ZipFile"]
            proc=subprocess.run(["python3","-c",source+"\nassert callable(handler)"],capture_output=True,text=True)
            self.assertEqual(proc.returncode,0,proc.stderr)


class ReleaseTests(unittest.TestCase):
    def test_real_rsa_signature_and_tamper_rejection(self):
        # Generate a throwaway signing key; no persistent key or secret.
        with tempfile.TemporaryDirectory() as d:
            key=Path(d)/"key.pem";payload=Path(d)/"payload"
            subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:3072","-out",str(key)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
            modulus=subprocess.check_output(["openssl","rsa","-in",str(key),"-noout","-modulus"],text=True).strip().split("=")[1].lower()
            data=json.dumps({"schema":1,"version":"2.0.1","api_version":1,"assets":{k:"test" for k in FILES}}).encode()
            payload.write_bytes(data)
            signature=subprocess.check_output(["openssl","dgst","-sha256","-sign",str(key),str(payload)])
            bundle={"payload":base64.b64encode(data).decode(),"signature":base64.b64encode(signature).decode()}
            digest,release=validate_release(bundle,modulus)
            self.assertEqual(len(digest),64);self.assertEqual(release["version"],"2.0.1")
            bad={**bundle,"payload":base64.b64encode(data+b" ").decode()}
            with self.assertRaises(ValueError):validate_release(bad,modulus)
            with self.assertRaises(ValueError):validate_release(bundle,"")
