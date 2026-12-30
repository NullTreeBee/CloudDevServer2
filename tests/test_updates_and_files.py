"""Fail-closed release and private files regression tests; no live AWS."""
import base64
import copy
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch

from clouddev.config import WorkspaceConfig
from clouddev.releases import validate_release, ReleaseStore
from clouddev.state import initial_state, new_request, active, approve, cancel
from clouddev.api import actor_from_event
from clouddev.updater import step
from clouddev.runner import step as workspace_step, Workspace

ROOT=Path(__file__).resolve().parents[1]
NOW=datetime(2026,12,30,tzinfo=timezone.utc)
ID="backend-update-test-12345"

def module(name,path):
    spec=importlib.util.spec_from_file_location(name,ROOT/path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

class BackendTests(unittest.TestCase):
    def setUp(self):
        self.state=initial_state(WorkspaceConfig().to_dict())
        self.code=b"PK\x03\x04candidate"
        self.sha=base64.b64encode(hashlib.sha256(self.code).digest()).decode()
        self.proposal={"component":"api","version":"2.1.0","digest":"a"*64}
        self.store=Mock();self.store.load.return_value={**self.proposal,"schema":2,"code":base64.b64encode(self.code).decode()}
        self.client=Mock()
        self.client.get_alias.return_value={"FunctionVersion":"1","RevisionId":"aliasrev"}
        self.client.get_function_configuration.return_value={"CodeSha256":self.sha,"RevisionId":"rev","LastUpdateStatus":"Successful"}
        self.client.get_paginator.return_value.paginate.return_value=[{"Versions":[]}]
        self.client.publish_version.return_value={"Version":"2"}
        self.client.invoke.return_value={"Payload":io.BytesIO(b'{"clouddev2_health":1,"component":"api"}')}
        self.names={"api":"isolated-api","runner":"isolated-runner"}
    def request(self,action="update-backend",proposal=None):
        s,j=new_request(self.state,action,ID,"admin",proposal or self.proposal,NOW)
        return approve(s,ID,j["plan_digest"],"admin",True,NOW)
    def tick(self,s):
        return step(s,self.client,self.store,self.names,NOW)
    def test_alias_switch_requires_persisted_approval_and_health(self):
        s=self.request()
        for expected in ("prepare","publish","health-check","switch-alias"):
            s=self.tick(s);self.assertEqual(active(s)["step"],expected)
            self.client.update_alias.assert_not_called()
        s=self.tick(s)
        self.assertIsNone(active(s))
        self.assertEqual(s["backend_history"],{"api":["1"]})
        self.client.update_alias.assert_called_once_with(FunctionName="isolated-api",Name="live",FunctionVersion="2",RevisionId="aliasrev")
    def test_prepare_upload_does_not_publish_until_hash_matches(self):
        s=self.tick(self.tick(self.request()))
        self.client.get_function_configuration.return_value={"CodeSha256":"wrong","RevisionId":"rev","LastUpdateStatus":"Successful"}
        s=self.tick(s)
        self.client.update_function_code.assert_called_once_with(FunctionName="isolated-api",ZipFile=self.code,Publish=False,RevisionId="rev")
        self.client.publish_version.assert_not_called()
        self.client.update_alias.assert_not_called()
    def test_failed_health_keeps_live_version(self):
        s=self.tick(self.tick(self.tick(self.request())))
        self.client.invoke.return_value={"Payload":io.BytesIO(b'{}'),"FunctionError":"Unhandled"}
        s=self.tick(s)
        self.assertEqual(s["jobs"][0]["status"],"failed")
        self.client.update_alias.assert_not_called()
    def test_lost_alias_response_reconciles(self):
        s=self.request()
        for _ in range(4):s=self.tick(s)
        self.client.get_alias.return_value={"FunctionVersion":"2","RevisionId":"new"}
        s=self.tick(s)
        self.assertEqual(s["backend_versions"]["api"],"2")
        self.assertEqual(s["backend_history"]["api"],["1"])
        self.client.update_alias.assert_not_called()
    def test_unexpected_alias_is_not_overwritten(self):
        s=self.request()
        for _ in range(4):s=self.tick(s)
        self.client.get_alias.return_value={"FunctionVersion":"9","RevisionId":"new"}
        s=self.tick(s)
        self.assertEqual(s["jobs"][0]["status"],"failed")
        self.client.update_alias.assert_not_called()
    def test_rollback_reuses_prior_version_not_latest_code(self):
        self.state["backend_history"]={"api":["1"]};self.state["backend_versions"]={"api":"2"}
        self.client.get_alias.return_value={"FunctionVersion":"2","RevisionId":"aliasrev"}
        s=self.request("rollback-backend",{"component":"api","version":"1"})
        for _ in range(4):s=self.tick(s)
        self.assertEqual(s["backend_versions"]["api"],"1")
        self.client.update_function_code.assert_not_called()
        self.client.publish_version.assert_not_called()
    def test_cancel_prepared_candidate_never_activates(self):
        s=self.tick(self.tick(self.request()))
        s=cancel(s,ID);s=self.tick(s);self.assertIsNone(active(s))
        self.client.update_alias.assert_not_called()
    def test_runner_never_claims_backend_job(self):
        s=self.request();workspace=Mock();workspace.owned_instances.return_value=None
        s=workspace_step(s,workspace,NOW)
        self.assertEqual(active(s)["status"],"queued")
    def test_candidate_expiry_does_not_stop_alias(self):
        s=self.tick(self.tick(self.request()))
        s=step(s,self.client,self.store,self.names,NOW+timedelta(hours=2))
        self.assertEqual(s["jobs"][0]["status"],"failed")
        self.client.update_alias.assert_not_called()
    def test_updater_cannot_mutate_its_own_code_or_iam(self):
        resources=module("builder2","tools/build.py").template()["Resources"]
        doc=resources["UpdaterRole"]["Properties"]["Policies"][0]["PolicyDocument"]
        code=[x for x in doc["Statement"] if "lambda:UpdateFunctionCode" in x["Action"]][0]
        arns=json.dumps(code["Resource"])
        self.assertIn("-api",arns);self.assertIn("-runner",arns)
        self.assertNotIn("-updater",arns);self.assertNotIn("-recovery",arns)
        self.assertNotIn("iam:",json.dumps(doc))
        self.assertEqual(resources["ApiIntegration"]["Properties"]["IntegrationUri"],{"Ref":"ApiAlias"})

class RetentionTests(unittest.TestCase):
    def test_permanent_delete_requires_explicit_confirmation(self):
        state=initial_state(WorkspaceConfig().to_dict())
        state["snapshots"]=["snap-a"];state["volume_id"]="vol-a";state["retained_volumes"]=["vol-b","vol-a"]
        updated,job=new_request(state,"delete-backup",ID,"admin",{"snapshot_id":"snap-a"},NOW)
        with self.assertRaises(ValueError):approve(updated,ID,job["plan_digest"],"admin",False,NOW)
        with self.assertRaises(ValueError):new_request(state,"delete-retained-volume",ID,"admin",{"volume_id":"vol-a"},NOW)
        updated=approve(updated,ID,job["plan_digest"],"admin",True,NOW)
        ws=Mock();ws.owned_instances.return_value=None;ws.delete_retained.return_value=False
        updated=workspace_step(updated,ws,NOW);updated=workspace_step(updated,ws,NOW)
        self.assertIn("snap-a",updated["snapshots"])
        ws.delete_retained.return_value=True
        updated=workspace_step(updated,ws,NOW)
        self.assertNotIn("snap-a",updated["snapshots"])
    def test_resource_tag_and_active_disk_safety(self):
        ec2=Mock()
        ws=Workspace(ec2,Mock(),{"INSTALLATION":"example123","VOLUME":"vol-a"}, {})
        with self.assertRaises(ValueError):ws.delete_retained("volume","vol-a")
        ec2.describe_volumes.return_value={"Volumes":[{"State":"available","Encrypted":True,"Tags":[]}]}
        with self.assertRaises(ValueError):ws.delete_retained("volume","vol-b")
        ec2.delete_volume.assert_not_called()
        ec2.describe_volumes.return_value={"Volumes":[{"State":"available","Encrypted":True,"Tags":[ws.tag]}]}
        self.assertFalse(ws.delete_retained("volume","vol-b"))
        ec2.delete_volume.assert_called_once_with(VolumeId="vol-b")


class SignedReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.key=Path(cls.temp.name)/"key"
        subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:3072","-out",str(cls.key)],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.modulus=subprocess.check_output(["openssl","rsa","-in",str(cls.key),"-noout","-modulus"],text=True).strip().split("=")[1].lower()
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()
    def sign(self,data):
        value=json.dumps(data).encode()
        signature=subprocess.check_output(["openssl","dgst","-sha256","-sign",str(self.key)],input=value)
        return {"payload":base64.b64encode(value).decode(),"signature":base64.b64encode(signature).decode()}
    def test_component_allowlist_and_code_signature(self):
        payload={"schema":2,"version":"2.1.0","api_version":1,"component":"runner","code":"UEsDBHRlc3Q="}
        digest,package=validate_release(self.sign(payload),self.modulus)
        self.assertEqual(package,payload);self.assertEqual(len(digest),64)
        for component in ("updater","recovery","iam"):
            with self.assertRaises(ValueError):validate_release(self.sign({**payload,"component":component}),self.modulus)
    def test_tool_version_and_hash_are_strict(self):
        payload={"schema":3,"version":"2.1.0","api_version":1,"component":"opencode","tool_version":"2.6.7","sha256":"a"*64}
        digest,package=validate_release(self.sign(payload),self.modulus)
        self.assertEqual(package,payload)
        for key,value in (("component","ssh"),("tool_version","1;rm -rf /"),("sha256","bad")):
            with self.assertRaises(ValueError):validate_release(self.sign({**payload,key:value}),self.modulus)
    def test_backend_cannot_be_activated_as_static_shell(self):
        client=Mock();releases=ReleaseStore(client,"bucket",self.modulus)
        releases.load=Mock(return_value={"schema":2})
        with self.assertRaises(ValueError):releases.activate("a"*64)
        client.put_object.assert_not_called()
    def test_generated_backend_package_imports(self):
        output=Path(self.temp.name)/"signed.json"
        subprocess.run(["python3",str(ROOT/"tools/sign-release.py"),"--key",str(self.key),"--version","2.1.0","--component","runner","--output",str(output)],check=True)
        _,package=validate_release(json.loads(output.read_text()),self.modulus)
        import zipfile
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(package["code"]))) as z:
            compile(z.read("index.py"),"index.py","exec")

class FilesTests(unittest.TestCase):
    def setUp(self):
        self.files=module("privatefiles","cloud-init/files.py")
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        (self.root/"inside").mkdir()
        (self.root/"inside"/"file.txt").write_text("hello")
        (self.root/"symlink").symlink_to("/etc")
    def tearDown(self):self.temp.cleanup()
    def test_traversal_symlinks_and_hardlinks_refused(self):
        for path in ("../etc","/etc","inside/../..","symlink"):
            with self.assertRaises((ValueError,OSError)):self.files.open_dir(path,str(self.root))
        os.link(self.root/"inside"/"file.txt",self.root/"hardlink")
        with self.assertRaises(ValueError):self.files.read_file("hardlink",str(self.root))
    def test_no_overwrite_and_partial_upload_cleanup(self):
        fd=self.files.open_dir("inside",str(self.root))
        try:
            with self.assertRaises(FileExistsError):self.files.safe_write(fd,"file.txt",io.BytesIO(b"x"),1)
            with self.assertRaises(ValueError):self.files.safe_write(fd,"partial",io.BytesIO(b"x"),10)
            self.assertFalse((self.root/"inside"/"partial").exists())
            self.files.safe_write(fd,"uploaded",io.BytesIO(b"abc"),3)
            self.assertEqual((self.root/"inside"/"uploaded").read_bytes(),b"abc")
        finally:os.close(fd)
    def test_http_basic_auth_and_csrf(self):
        auth="Basic "+base64.b64encode(b"dev:test-secret").decode()
        # Override root via wrappers as default parameters are defined at load time.
        original_dir=self.files.open_dir;original_parent=self.files.parent
        with patch.dict(os.environ,{"OPENCODE_PASSWORD":"test-secret"}),patch.object(self.files,"open_dir",side_effect=lambda path,*a:original_dir(path,str(self.root))),patch.object(self.files,"parent",side_effect=lambda path,*a:original_parent(path,str(self.root))):
            server=self.files.ThreadingHTTPServer(("127.0.0.1",0),self.files.Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                def request(method,path,headers=None,body=None):
                    conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=4)
                    try:
                        conn.request(method,path,body=body,headers=headers or {})
                        response=conn.getresponse();return response.status,response.read()
                    finally:conn.close()
                self.assertEqual(request("GET","/")[0],401)
                code,body=request("GET","/",{"Authorization":auth})
                self.assertEqual(code,200);self.assertIn(b"Workspace files",body);self.assertNotIn(b"symlink",body)
                self.assertEqual(request("PUT","/file?path=created",{"Authorization":auth},b"test")[0],403)
                headers={"Authorization":auth,"X-CloudDev-File-Action":self.files.TOKEN}
                self.assertEqual(request("PUT","/file?path=created",headers,b"test")[0],200)
                self.assertEqual(request("GET","/file?path=created",{"Authorization":auth}),(200,b"test"))
                self.assertEqual(request("DELETE","/file?path=created",headers)[0],200)
            finally:server.shutdown();server.server_close();thread.join()

class ClaimsTests(unittest.TestCase):
    def test_group_names_are_not_split_on_whitespace(self):
        def call(groups):
            return actor_from_event({"requestContext":{"authorizer":{"jwt":{"claims":{"token_use":"access","client_id":"id","sub":"actor","cognito:groups":groups}}}}},"id")
        for groups in ("[not administrators]","not administrators","[foo administrators]"):
            with self.assertRaises(PermissionError):call(groups)
        for groups in ("[administrators]","[\"administrators\"]",["administrators"]):
            self.assertEqual(call(groups),"actor")

if __name__=="__main__":unittest.main()
