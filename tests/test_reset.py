import copy
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from clouddev.state import active, new_request, approve, request_stop
from clouddev.runner import step, Workspace
from test_management import state, NOW, ID, Memory, event
from clouddev.api import route
from tools import reinstall


class ResetTests(unittest.TestCase):
    def setup(self, action):
        s = state()
        s.update(instance_id="i-old", power="stopped", release_runtime={"runner":{"reset_protocol":1,"lambda_version":"5"}})
        s["config"]["monthly_runtime_hours"] = 20
        s["config"]["budget_scope"] = "off"
        s["features"] = {"opencode":True,"vscode":True,"files":True,"hub":True,"projects":True,"codex":True,"previews":True,"github_login":True,"managed_ai":True,"cost_insights":True,"usage_display":True,"max_parallel_agents":8,"docker":True,"sizing_advice":True}
        s,j=new_request(s,action,ID,"admin",None,NOW)
        with self.assertRaisesRegex(ValueError,"Explicit confirmation"):
            approve(s,ID,j["plan_digest"],"admin",False,NOW)
        w=Mock()
        w.volume=s["volume_id"]
        w.installation="abc12345"
        w.env={"RESET_PROVIDER_CREDENTIALS":"true"}
        w.owned_instances.return_value={"InstanceId":"i-old","State":{"Name":"stopped"}}
        w.volume_info.return_value={"State":"available"}
        w.snapshot.return_value={"State":"completed","SnapshotId":"snap-safe"}
        s=approve(s,ID,j["plan_digest"],"admin",True,NOW)
        return s,w

    def destroy(self,s,w):
        s=step(s,w,NOW)
        w.snapshot.assert_not_called()
        s=step(s,w,NOW)
        self.assertIn("snap-safe",s["snapshots"])
        w.ec2.terminate_instances.assert_not_called()
        s=step(s,w,NOW)
        w.ec2.terminate_instances.assert_called_once_with(InstanceIds=["i-old"])
        w.owned_instances.return_value=None
        return step(s,w,NOW)

    def launch(self,s,w):
        w.resize_volume.return_value=True
        w.launch.return_value="i-new"
        s=step(s,w,NOW)
        self.assertEqual(s["instance_id"],"i-new")
        w.owned_instances.return_value={"InstanceId":"i-new","State":{"Name":"running"}}
        w.attach.return_value=True
        w.health.return_value=("ready",None)
        return step(s,w,NOW)

    def test_reinstall_preserves_config_disk_and_job(self):
        s,w=self.setup("reinstall-workspace")
        original=copy.deepcopy(s["config"])
        s=self.destroy(s,w)
        self.assertEqual(active(s)["reset_phase"],"install")
        self.assertEqual(s["volume_id"],w.volume)
        self.assertEqual(s["config"],original)
        s=self.launch(s,w)
        self.assertIsNone(active(s))
        self.assertEqual(s["jobs"][0]["status"],"succeeded")
        w.fresh_volume.assert_not_called()
        w.ssm.delete_parameter.assert_not_called()

    def test_factory_new_disk_preserves_protections_and_clears_keys(self):
        s,w=self.setup("factory-reset")
        s=self.destroy(s,w)
        self.assertEqual(active(s)["reset_phase"],"prepare")
        old=w.volume
        w.fresh_volume.return_value={"State":"creating","VolumeId":"vol-new"}
        s=step(s,w,NOW)
        self.assertEqual(s["volume_id"],old)
        w.fresh_volume.return_value={"State":"available","VolumeId":"vol-new"}
        s=step(s,w,NOW)
        self.assertEqual(s["volume_id"],"vol-new")
        self.assertEqual(s["retained_volumes"],[old])
        self.assertEqual(s["config"]["budget_scope"],"off")
        self.assertEqual(s["config"]["monthly_runtime_hours"],20)
        self.assertEqual(s["features"]["max_parallel_agents"],1)
        w.volume="vol-new"
        s=step(s,w,NOW)
        w.ssm.delete_parameter.assert_called_once_with(Name="/clouddev2/abc12345/providers/provider-credentials")
        s=self.launch(s,w)
        self.assertEqual(s["jobs"][0]["status"],"succeeded")
        w.configure_providers.assert_not_called()

    def test_failed_backup_never_terminates(self):
        s,w=self.setup("reinstall-workspace")
        s=step(s,w,NOW)
        w.snapshot.return_value={"SnapshotId":"snap-error","State":"error"}
        s=step(s,w,NOW)
        self.assertEqual(s["jobs"][0]["status"],"failed")
        w.ec2.terminate_instances.assert_not_called()
        w.launch.assert_not_called()

    def test_stale_volume_invalidates_plan(self):
        s,w=self.setup("factory-reset")
        s["volume_id"]="vol-unexpected"
        s=step(s,w,NOW)
        self.assertEqual(s["jobs"][0]["step"],"stale-plan")
        w.snapshot.assert_not_called()

    def test_emergency_stop_before_new_launch(self):
        s,w=self.setup("reinstall-workspace")
        s=self.destroy(s,w)
        s=request_stop(s,"admin",NOW-timedelta(minutes=4))
        s=step(s,w,NOW)
        self.assertIsNone(active(s))
        w.launch.assert_not_called()

    def test_api_requires_current_worker_and_no_client_reset_config(self):
        s=state()
        s.update(instance_id="i-old",power="stopped")
        call=lambda body:route(event("/api/jobs",body),Memory(s),state(),"test",NOW,"eu-west-2")
        self.assertEqual(call({"id":ID,"action":"factory-reset"})["statusCode"],400)
        s["release_runtime"]={"runner":{"reset_protocol":1}}
        self.assertEqual(call({"id":ID,"action":"factory-reset","config":{}})["statusCode"],400)
        self.assertEqual(call({"id":ID,"action":"factory-reset"})["statusCode"],202)

    def test_fresh_volume_validates_ownership_and_uses_client_token(self):
        ec2=Mock()
        w=Workspace(ec2,Mock(),{"INSTALLATION":"abc12345","VOLUME":"vol-old"},{})
        ec2.describe_volumes.side_effect=[{"Volumes":[{"Encrypted":True,"Tags":[w.tag],"AvailabilityZone":"eu-west-2a"}]},{"Volumes":[]}]
        ec2.create_volume.return_value={"VolumeId":"vol-new","Encrypted":True,"Tags":[w.tag],"AvailabilityZone":"eu-west-2a","Size":40}
        self.assertEqual(w.fresh_volume(ID,40)["VolumeId"],"vol-new")
        self.assertEqual(ec2.create_volume.call_args.kwargs["ClientToken"],ID)


class FullReinstallTests(unittest.TestCase):
    def test_controller_branding_keeps_legacy_release_compatibility(self):
        reinstall.verify_controller_shell(b"<title>Dev Workshop</title>")
        reinstall.verify_controller_shell(b"<title>Cloud Dev Server</title>")
        with self.assertRaisesRegex(ValueError, "shell not verified"):
            reinstall.verify_controller_shell(b"<title>Other service</title>")

    def test_wrong_account_cannot_resume(self):
        with patch.object(reinstall,"aws",return_value={"Account":"other"}) as command:
            with self.assertRaisesRegex(ValueError,"Wrong AWS account"):
                reinstall.run({"region":"eu-west-2","account":"123"},Path("unused"),b"")
            command.assert_called_once()

    def test_journal_written_privately_and_atomically(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"journal"
            reinstall.save(p,{"phase":"frozen"})
            self.assertEqual(json.loads(p.read_text())["phase"],"frozen")
            self.assertEqual(p.stat().st_mode&0o777,0o600)

    def test_owned_objects_reject_foreign_subnet(self):
        with patch.object(reinstall,"aws",return_value={"Reservations":[{"Instances":[{"SubnetId":"other"}]}]}) as command:
            with self.assertRaisesRegex(ValueError,"Unexpected workspace"):
                reinstall.owned("eu-west-2","abc12345","subnet-owned")
            command.assert_called_once()

    def test_mutations_never_begin_when_review_changed(self):
        plan={"phase":"approved","region":"eu-west-2","account":"123","resources":{},
              "installation":"abc12345","instance":None,"volume":"vol-a","job":"job",
              "stack":"stack-id","inventory":{"instance":None}}
        with patch.object(reinstall,"aws",return_value={"Account":"123"}) as command, patch.object(reinstall,"inventory",return_value={"instance":"changed"}):
            with self.assertRaisesRegex(ValueError,"changed since review"):
                reinstall.run(plan,Path("unused"),b"")
            command.assert_called_once()


    def test_reinstall_sequence_waits_for_backup_and_new_stack(self):
        # Simulate an AWS installation end-to-end, without making cloud calls.
        resources={key:key for key in reinstall.REQUIRED}
        inventory={"instance":"i-old"}
        plan={"phase":"staged","region":"eu-west-2","account":"123","resources":resources,
              "installation":"abc12345","instance":"i-old","volume":"vol-a","job":"job",
              "stack":"old-stack-id","name":"clouddev2","inventory":inventory,
              "parameters":{"AdminEmail":"admin@example.invalid","AllowBedrock":"true"},
              "purge_management":True}
        requests=[]
        def aws(region,*args,**kwargs):
            requests.append(args)
            return {
                ("sts","get-caller-identity"):{"Account":"123"},
                ("events","describe-rule"):{"State":"ENABLED"},
                ("lambda","get-function-concurrency"):{"ReservedConcurrentExecutions":1},
                ("ec2","describe-snapshots"):{"Snapshots":[]},
                ("ec2","create-snapshot"):{"SnapshotId":"snap-safe"},
                ("cloudformation","create-stack"):{"StackId":"new-stack-id"},
                ("ssm","describe-parameters"):{"Parameters":[{"Name":"/clouddev2/abc12345/providers/key"},{"Name":"/clouddev2/otherid/providers/key"}]},
            }.get(args[:2],{})
        instance={"InstanceId":"i-old","State":{"Name":"stopped"}}
        volume={"VolumeId":"vol-a","Encrypted":True,"Attachments":[{"InstanceId":"i-old","State":"attached"}]}
        stack={"StackStatus":"CREATE_COMPLETE","Outputs":[{"OutputKey":"ControllerURL","OutputValue":"https://new.execute-api.eu-west-2.amazonaws.com/"}]}
        with tempfile.TemporaryDirectory() as d, patch.object(reinstall,"aws",side_effect=aws),              patch.object(reinstall,"inventory",return_value=inventory), patch.object(reinstall.time,"sleep"),              patch.object(reinstall,"owned",return_value=([instance],[volume])),              patch.object(reinstall,"describe",side_effect=[stack,None,stack]),              patch.object(reinstall,"download",return_value=b"<title>Dev Workshop</title>") as health,              patch.object(reinstall,"purge_management") as purge, patch("builtins.print"):
            path=Path(d)/"journal"
            reinstall.run(plan,path,b"unused")
            self.assertEqual(json.loads(path.read_text())["phase"],"complete")
            health.assert_called_once()
            purge.assert_called_once_with("eu-west-2","123","abc12345",resources)
        parts=[a[:3] for a in requests]
        snap=parts.index(("ec2","wait","snapshot-completed"))
        detach=next(i for i,a in enumerate(parts) if a[:2]==("ec2","detach-volume"))
        terminate=next(i for i,a in enumerate(parts) if a[:2]==("ec2","terminate-instances"))
        delete=next(i for i,a in enumerate(parts) if a[:2]==("cloudformation","delete-stack"))
        create=next(i for i,a in enumerate(parts) if a[:2]==("cloudformation","create-stack"))
        self.assertTrue(snap<detach<terminate<delete<create)
        self.assertIn(("ssm","delete-parameter","--name","/clouddev2/abc12345/providers/key"),requests)
        self.assertNotIn(("ssm","delete-parameter","--name","/clouddev2/otherid/providers/key"),requests)
