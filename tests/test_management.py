import copy
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from clouddev.api import route, actor_from_event
from clouddev.config import WorkspaceConfig
from clouddev.state import initial_state, new_request, approve, active, meter, request_stop, schedule_backup
from clouddev.runner import Workspace, step, user_data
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

    def test_ssm_senders_reject_oversized_settings_before_dispatch(self):
        ssm=Mock()
        ws=Workspace(Mock(),ssm,{"INSTALLATION":"abc12345","VOLUME":"vol-0123456789abcdef",
                                 "FEATURE_DOCUMENT":"feature","PROVIDERS_DOCUMENT":"provider"}, {})
        with self.assertRaisesRegex(ValueError,"Feature settings size invalid"):
            ws.apply_features("i-test",{"oversized":"x"*4096})
        with self.assertRaisesRegex(ValueError,"Provider settings size invalid"):
            ws.configure_providers("i-test",ID,{"oversized":"x"*32768})
        ssm.send_command.assert_not_called()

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
        for name in ("WorkspaceDisk","State","Releases","Pool","AdminUser"):
            self.assertEqual(r[name]["DeletionPolicy"],"RetainExceptOnCreate")
            self.assertEqual(r[name]["UpdateReplacePolicy"],"Retain")
        self.assertTrue(r["Pool"]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"])
        self.assertEqual(r["Pool"]["Properties"]["MfaConfiguration"],"ON")
        self.assertEqual(r["RunnerFunction"]["Properties"]["ReservedConcurrentExecutions"],1)
        for resource in r.values():
            p=resource["Properties"]
            if resource["Type"]=="AWS::ApiGatewayV2::Route" and "/api/" in p["RouteKey"]:
                self.assertEqual(p["AuthorizationType"],"JWT")
        self.assertLess(len(json.dumps(self.template).encode()),1024*1024)

    def test_ssm_document_parameter_validation_and_size(self):
        import re
        resources=self.template["Resources"]
        for name,res in resources.items():
            if res["Type"]!="AWS::SSM::Document":continue
            doc=res["Properties"]["Content"]
            self.assertLess(len(json.dumps(doc,separators=(",",":")).encode()),65536,name)
            for param,definition in doc.get("parameters",{}).items():
                pattern=definition["allowedPattern"]
                self.assertTrue(pattern.startswith("^") and pattern.endswith("$"),(name,param))
                re.compile(pattern)
                # Go RE2 rejects counting forms with a minimum or maximum >1000;
                # release CI also compiles the patterns using Go's regexp itself.
                for quantifier in re.findall(r"\{([0-9]+(?:,[0-9]*)?)\}",pattern):
                    self.assertTrue(all(int(n)<=1000 for n in quantifier.split(",") if n),(name,param))
                self.assertEqual(definition["interpolationType"],"ENV_VAR")
        for name,minimum,maximum in (("FeatureDocument",1,4096),("ProvidersDocument",4,32768)):
            settings=resources[name]["Properties"]["Content"]["parameters"]["Settings"]
            self.assertEqual((settings["minChars"],settings["maxChars"]),(minimum,maximum))
            pattern=settings["allowedPattern"]
            self.assertIsNotNone(re.fullmatch(pattern,"A"*maximum))
            self.assertIsNone(re.fullmatch(pattern,"A;echo bad"))
            self.assertIsNone(re.fullmatch(pattern,"A"*(minimum-1)))

    def test_build_gzip_header_is_platform_neutral(self):
        import gzip
        value={"example":"installer contents"}
        packed=base64.b64decode(self.builder.pack_json(value))
        self.assertEqual(packed[:10],bytes.fromhex("1f8b08000000000002ff"))
        self.assertEqual(json.loads(gzip.decompress(packed)),value)
        self.assertEqual(self.builder.pack_json(value),self.builder.pack_json(value))

    def assert_installer_matches_source(self, data):
        """Compare source and full template, independent of zlib's encoding.

        Gzip's fixed header does not guarantee identical deflate bytes across
        zlib versions. Read only the builder's known compressed slots; reuse
        their original encodings *only* for byte-identical uncompressed source.
        Rebuilding the entire template then checks all wrappers, IAM, resource
        properties and Lambda version fingerprints exactly as before.
        """
        import gzip
        import re
        resources=json.loads(data)["Resources"]
        payloads={}
        def remember(encoded):
            raw=base64.b64decode(encoded,validate=True)
            self.assertEqual(raw[:8],bytes.fromhex("1f8b080000000000"))
            self.assertIn(raw[8],(0,2,4))
            self.assertEqual(raw[9],255)
            unpacked=gzip.decompress(raw)
            previous=payloads.setdefault(unpacked,encoded)
            self.assertEqual(previous,encoded,"One installer encodes the same payload differently")
        for name in ("ApiFunction","RunnerFunction","StaticFunction","RecoveryFunction","UpdaterFunction"):
            source=resources[name]["Properties"]["Code"]["ZipFile"]
            for key in ("sources","extras"):
                match=re.search(r"(?m)^_"+key+r"=json\.loads\(gzip\.decompress\(base64\.b64decode\('([A-Za-z0-9+/=]+)'\)\)\)$",source)
                self.assertIsNotNone(match,f"Missing {name} {key} payload")
                remember(match[1])
        command=resources["HubDocument"]["Properties"]["Content"]["mainSteps"][0]["inputs"]["runCommand"][0]
        match=re.fullmatch(r"set -eu; printf %s '([A-Za-z0-9+/=]+)' \| base64 -d \| python3 -I -",command)
        self.assertIsNotNone(match,"Unexpected hub installer wrapper")
        source=base64.b64decode(match[1],validate=True).decode()
        match=re.match(r"HUB_BUNDLE='([A-Za-z0-9+/=]+)'\n",source)
        self.assertIsNotNone(match,"Missing compressed hub assets")
        remember(match[1])
        def reuse(value):
            raw=json.dumps(value).encode()
            self.assertTrue(raw in payloads,"Checked-in installer has stale embedded source; regenerate with tools/build.py")
            return payloads[raw]
        with patch.object(self.builder,"pack_json",side_effect=reuse):
            expected=json.dumps(self.builder.template(),sort_keys=True,separators=(",",":")).encode()
        # A concise failure instead of printing hundreds of KiB of encoded code.
        self.assertTrue(data==expected,"Checked-in installer properties or wrappers differ from current source; regenerate with tools/build.py")

    def test_committed_installer_matches_source(self):
        self.assert_installer_matches_source((ROOT/"installer"/"clouddev2-bootstrap.json").read_bytes())

    def test_installer_compression_variations_preserve_source_validation(self):
        import gzip
        import io
        def alternate_pack(value):
            output=io.BytesIO()
            with gzip.GzipFile(fileobj=output,mode="wb",mtime=0,compresslevel=6) as stream:
                stream.write(json.dumps(value).encode())
            return base64.b64encode(output.getvalue()).decode()
        def encoded(template):
            return json.dumps(template,sort_keys=True,separators=(",",":")).encode()
        with patch.object(self.builder,"pack_json",side_effect=alternate_pack):
            alternate=self.builder.template()
        self.assertNotEqual(encoded(alternate),encoded(self.template))
        self.assert_installer_matches_source(encoded(alternate))
        alternate["Resources"]["RunnerFunction"]["Properties"]["Timeout"]=60
        with self.assertRaisesRegex(AssertionError,"properties or wrappers"):
            self.assert_installer_matches_source(encoded(alternate))

    def test_installer_consistency_rejects_stale_embedded_assets(self):
        original=self.builder.pack_json
        def stale_pack(value):
            if "STATIC_ASSETS" in value:
                value=copy.deepcopy(value)
                value["STATIC_ASSETS"]["/app.js"][1]+="\n// stale asset"
            return original(value)
        with patch.object(self.builder,"pack_json",side_effect=stale_pack):
            stale=self.builder.template()
        with self.assertRaisesRegex(AssertionError,"stale embedded source"):
            self.assert_installer_matches_source(json.dumps(stale,sort_keys=True,separators=(",",":")).encode())

    def test_bundles_execute_and_load_entrypoints(self):
        # Each bundle is self-contained alongside the AWS runtime's boto3. Compile
        # and load its modules without invoking the AWS entrypoint.
        for name in ("ApiFunction","RunnerFunction","StaticFunction","RecoveryFunction","UpdaterFunction"):
            source=self.template["Resources"][name]["Properties"]["Code"]["ZipFile"]
            proc=subprocess.run(["python3","-c",source+"\nassert callable(handler)"],capture_output=True,text=True)
            self.assertEqual(proc.returncode,0,proc.stderr)


class ReleaseTests(unittest.TestCase):
    def test_canonical_digest_and_strict_package_schema(self):
        release={"schema":1,"version":"2.0.1","api_version":1,"assets":{k:"test" for k in FILES}}
        digest,package=validate_release(release)
        self.assertEqual(len(digest),64);self.assertEqual(package,release)
        self.assertEqual(validate_release(dict(reversed(list(release.items()))))[0],digest)
        changed={**release,"assets":{k:"changed" for k in FILES}}
        self.assertNotEqual(validate_release(changed)[0],digest)
        with self.assertRaises(ValueError):validate_release({"payload":"old","signature":"old"})
        with self.assertRaises(ValueError):validate_release({**release,"unexpected":True})
