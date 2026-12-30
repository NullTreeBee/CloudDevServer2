"""No external network or AWS calls: package fixtures and fixed-job tests."""
from datetime import timedelta
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_management import NOW, ID, ROOT, state
from clouddev.state import new_request, approve, active
from clouddev.runner import Workspace, step

spec=importlib.util.spec_from_file_location("codex_setup",ROOT/"cloud-init/codex_setup.py")
codex=importlib.util.module_from_spec(spec);spec.loader.exec_module(codex)

class PackageTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.root=Path(self.directory.name)
        self.home=self.root/"home";self.home.mkdir()
        self.umask=os.umask(0o077)
    def tearDown(self):
        os.umask(self.umask);self.directory.cleanup()

    def archive(self,version,malicious=False):
        path=self.root/("release-"+version+".tar.gz")
        with tarfile.open(path,"w:gz") as out:
            files={name:"#!/bin/sh\nprintf 'codex-cli "+version+"\\n'\n" for name in codex.REQUIRED}
            files["codex-package.json"]="{}"
            if malicious:files["../outside"]="unsafe"
            for name,text in files.items():
                content=text.encode();info=tarfile.TarInfo(name);info.size=len(content);info.mode=0o755
                out.addfile(info,io.BytesIO(content))
        return path,hashlib.sha256(path.read_bytes()).hexdigest()

    def fake_install(self,version,digest,archive,preserve=False):
        real=codex.subprocess.run
        def run(command,*args,**kwargs):
            if command[0]=="curl":
                shutil.copyfile(archive,command[command.index("-o")+1])
                return Mock(returncode=0)
            return real(command,*args,**kwargs)
        with patch.object(codex.os,"geteuid",return_value=2000),patch.object(codex.subprocess,"run",side_effect=run):
            codex.install(version,digest,self.home,preserve_existing=preserve)

    def test_package_install_and_verified_upgrade(self):
        old,old_sha=self.archive("1.2.3")
        self.fake_install("1.2.3",old_sha,old)
        visible=self.home/".local/bin/codex"
        old_path=visible.resolve()
        self.assertTrue(old_path.exists())
        codex.check_version(visible,"1.2.3")
        new,new_sha=self.archive("1.2.4");self.fake_install("1.2.4",new_sha,new)
        codex.check_version(visible,"1.2.4");self.assertTrue(old_path.exists())
        # Install phase after a compute rebuild must preserve the verified newer version.
        self.fake_install("1.2.3",old_sha,old,preserve=True)
        codex.check_version(visible,"1.2.4")
        self.fake_install("1.2.3",old_sha,old)
        codex.check_version(visible,"1.2.3")
    def test_bad_checksum_leaves_previous_selection(self):
        old,old_sha=self.archive("1.2.3")
        self.fake_install("1.2.3",old_sha,old)
        new,_=self.archive("1.2.4")
        with self.assertRaises(ValueError):self.fake_install("1.2.4","0"*64,new)
        codex.check_version(self.home/".local/bin/codex","1.2.3")
    def test_refuse_archive_escape(self):
        archive,digest=self.archive("1.2.3",malicious=True)
        with self.assertRaises(tarfile.FilterError):self.fake_install("1.2.3",digest,archive)
        self.assertFalse((self.home/".local/bin/codex").exists())
    def test_never_run_installer_as_root(self):
        with patch.object(codex.os,"geteuid",return_value=0):
            with self.assertRaises(ValueError):codex.install(home=self.home)

class Jobs(unittest.TestCase):
    def test_codex_setup_requires_running_workspace_and_approval(self):
        s=state()
        with self.assertRaises(ValueError):new_request(s,"install-codex",ID,"admin",None,NOW)
        s.update(instance_id="i-test",power="running")
        s,j=new_request(s,"install-codex",ID,"admin",None,NOW)
        self.assertEqual(active(s)["status"],"awaiting-approval")
        s=approve(s,ID,j["plan_digest"],"admin",False,NOW)
        ws=Mock();ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        ws.install_codex.return_value=("0.180.0","command")
        s=step(s,ws,NOW);ws.install_codex.assert_not_called()
        s=step(s,ws,NOW)
        self.assertEqual(s["tool_versions"]["codex"],"0.180.0")
        self.assertEqual(s["jobs"][0]["status"],"succeeded")
    def test_codex_failure_does_not_break_workspace_install(self):
        s=state();s,j=new_request(s,"install",ID,"admin",None,NOW)
        s=approve(s,ID,j["plan_digest"],"admin",False,NOW)
        ws=Mock();ws.env={"CODEX_DOCUMENT":"codex"};ws.owned_instances.return_value=None
        s=step(s,ws,NOW)
        s["instance_id"]="i-test"
        ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        ws.attach.return_value=True;ws.health.return_value=("ready","health")
        ws.install_codex.return_value=(False,"command")
        s=step(s,ws,NOW)
        self.assertEqual(s["jobs"][0]["status"],"succeeded")
        self.assertIn("retry",s["codex_setup_error"])
    def test_fixed_ssm_document_and_sanitized_status(self):
        ssm=Mock();ssm.send_command.return_value={"Command":{"CommandId":"command"}}
        ws=Workspace(Mock(),ssm,{"INSTALLATION":"abc12345","VOLUME":"vol-1","CODEX_DOCUMENT":"codex-document"},{})
        self.assertEqual(ws.install_codex("i-test"),(None,"command"))
        ssm.send_command.assert_called_once_with(InstanceIds=["i-test"],DocumentName="codex-document",TimeoutSeconds=600,Comment="CloudDevServer2 verified Codex setup")
        ssm.get_command_invocation.return_value={"Status":"Success","StandardOutputContent":"codex 0.180.0\n"}
        self.assertEqual(ws.install_codex("i-test","command"),("0.180.0","command"))
        ssm.get_command_invocation.return_value={"Status":"Success","StandardOutputContent":"secret-token"}
        self.assertEqual(ws.install_codex("i-test","command"),(False,"command"))
    def test_telemetry_rejects_arbitrary_fields(self):
        ssm=Mock();ws=Workspace(Mock(),ssm,{"INSTALLATION":"abc12345","VOLUME":"vol-1"},{})
        data={k:"active" for k in ("dev-opencode","dev-code-server","dev-files","tailscaled","dev-imds-guard","bootstrap")}
        data.update({"workspace_disk_used_percent":20,"root_disk_used_percent":30,"memory_used_percent":45,"cpu_count":2,"load_1m":0.4,"memory_total_mib":8192,"codex_version":"0.180.0","token":"secret","unexpected":42})
        ssm.get_command_invocation.return_value={"Status":"Success","StandardOutputContent":json.dumps(data)}
        result,_=ws.diagnostics("i-test","command")
        self.assertEqual(result["memory_used_percent"],45);self.assertEqual(result["codex_version"],"0.180.0")
        self.assertNotIn("token",result);self.assertNotIn("unexpected",result)
    def test_no_arbitrary_commands_or_public_ports_added(self):
        config=json.loads((ROOT/"installer/clouddev2-bootstrap.json").read_text())
        resources=config["Resources"];doc=resources["CodexDocument"]["Properties"]["Content"]
        self.assertNotIn("parameters",doc)
        self.assertIn("runuser -u dev",json.dumps(doc))
        self.assertNotIn("SecurityGroupIngress",resources["SecurityGroup"]["Properties"])
        self.assertIn("CodexDocument",json.dumps(resources["RunnerRole"]))

class StopScheduling(unittest.TestCase):
    def workspace(self):
        ws=Mock();ws.env={}
        ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        return ws
    def initial(self):
        s=state();s.update(instance_id="i-test",power="running")
        return s
    def test_stop_schedule_persists_and_stops_on_tick(self):
        s=self.initial();ws=self.workspace()
        s,j=new_request(s,"schedule-stop",ID,"admin",{"minutes":15},NOW)
        s=step(s,ws,NOW);s=step(s,ws,NOW)
        self.assertEqual(s["stop_at"],(NOW+timedelta(minutes=15)).isoformat())
        s=step(s,ws,NOW+timedelta(minutes=14))
        ws.ec2.stop_instances.assert_not_called()
        s=step(s,ws,NOW+timedelta(minutes=15))
        ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])
        self.assertNotIn("stop_at",s)
    def test_cancel_and_validate_schedule(self):
        s=self.initial();ws=self.workspace()
        for value in (0,121,"30"):
            with self.assertRaises(ValueError):new_request(s,"schedule-stop",ID,"admin",{"minutes":value},NOW)
        s,j=new_request(s,"schedule-stop",ID,"admin",{"minutes":15},NOW)
        s=step(step(s,ws,NOW),ws,NOW)
        s,j=new_request(s,"cancel-scheduled-stop","cancel-schedule-123456","admin",None,NOW)
        s=step(step(s,ws,NOW),ws,NOW)
        self.assertNotIn("stop_at",s)
        s=step(s,ws,NOW+timedelta(minutes=16))
        ws.ec2.stop_instances.assert_not_called()
    def test_hard_runtime_limits_win_over_schedule(self):
        s=self.initial();ws=self.workspace()
        s["config"]["max_session_hours"]=1
        s,j=new_request(s,"schedule-stop",ID,"admin",{"minutes":120},NOW)
        s=step(step(s,ws,NOW),ws,NOW)
        s=step(s,ws,NOW+timedelta(hours=1))
        ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])
