"""Test release distribution, trust and on-demand update dispatch without AWS/GitHub."""
import base64
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import Mock
import urllib.request

from clouddev.releases import GitHubReleaseSource, GitHubRedirect, ReleaseStore, rsa_modulus, validate_release
from clouddev.aws_entry import should_wake_updater
from clouddev.api import route
from clouddev.state import new_request, approve
from test_management import NOW, ID, event, state, Memory

ROOT=Path(__file__).resolve().parents[1]
MODULUS=""


class Source(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir=tempfile.TemporaryDirectory()
        cls.key=Path(cls.dir.name)/"publisher.pem"
        subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:3072","-out",str(cls.key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.modulus=rsa_modulus(subprocess.check_output(["openssl","pkey","-in",str(cls.key),"-pubout","-outform","DER"]))
        cls.repo="NullTreeBee/CloudDevServer2"

    @classmethod
    def tearDownClass(cls):cls.dir.cleanup()

    def sign(self,package):
        data=json.dumps(package,sort_keys=True,separators=(",",":")).encode()
        sig=subprocess.check_output(["openssl","dgst","-sha256","-sign",str(self.key)],input=data)
        return {"payload":base64.b64encode(data).decode(),"signature":base64.b64encode(sig).decode()}

    def fixture(self):
        package=self.sign({"schema":3,"api_version":1,"version":"2.1.0","component":"codex","tool_version":"1.2.3","sha256":"a"*64})
        digest,_=validate_release(package,self.modulus)
        catalogue=self.sign({"schema":5,"api_version":1,"version":"2.1.0","entries":[{"digest":digest,"component":"codex","version":"2.1.0","summary":"Update"}]})
        blobs={1:json.dumps(catalogue).encode(),2:json.dumps(package).encode()}
        meta={"immutable":True,"draft":False,"prerelease":False,"tag_name":"v2.1.0","assets":[
            {"name":name,"id":aid,"size":len(blobs[aid]),"digest":"sha256:"+hashlib.sha256(blobs[aid]).hexdigest()}
                for name,aid in [("catalog.json",1),(digest+".json",2)]]}
        return digest,blobs,meta

    def test_download_then_stage_selected_verified_bundle(self):
        digest,blobs,meta=self.fixture()
        opener=Mock()
        def open_(req,timeout):
            self.assertTrue(req.full_url.startswith("https://api.github.com/repos/"+self.repo))
            self.assertEqual(req.get_header("Authorization"),"Bearer test-token")
            return io.BytesIO(json.dumps(meta).encode() if req.full_url.endswith("/latest") else blobs[int(req.full_url.split("/")[-1])])
        opener.open.side_effect=open_
        source=GitHubReleaseSource(self.repo,lambda:"test-token",opener)
        s3=Mock();store=ReleaseStore(s3,"stage",self.modulus,source)
        self.assertEqual(store.catalog()[0]["digest"],digest)
        s3.put_object.assert_not_called()
        self.assertEqual(store.listed(digest)["tool"],"codex")
        s3.put_object.assert_called_once()
        self.assertEqual(s3.put_object.call_args.kwargs["Key"],"releases/"+digest+".json")

    def test_mutable_release_and_tampered_asset_are_rejected(self):
        digest,blobs,meta=self.fixture()
        source=GitHubReleaseSource(self.repo)
        source.request=Mock(side_effect=lambda path,*a,**k:json.dumps(meta).encode() if path.endswith("/latest") else blobs[int(path.split("/")[-1])])
        store=ReleaseStore(Mock(),"stage",self.modulus,source)
        meta["immutable"]=False
        with self.assertRaisesRegex(ValueError,"immutable"):store.catalog()
        meta["immutable"]=True
        blobs[2]+=b"tamper"
        with self.assertRaisesRegex(ValueError,"content changed"):store.listed(digest)
        store.client.put_object.assert_not_called()

    def test_catalog_tag_mismatch_and_missing_key_fail_closed(self):
        _,blobs,meta=self.fixture()
        source=GitHubReleaseSource(self.repo)
        meta["tag_name"]="v2.2.0"
        source.request=Mock(side_effect=lambda path,*a,**k:json.dumps(meta).encode() if path.endswith("/latest") else blobs[int(path.split("/")[-1])])
        with self.assertRaisesRegex(ValueError,"tag"):ReleaseStore(Mock(),"stage",self.modulus,source).catalog()
        source.request.reset_mock()
        with self.assertRaisesRegex(ValueError,"Publisher key"):ReleaseStore(Mock(),"stage","disabled",source).catalog()
        source.request.assert_not_called()

    def test_redirect_does_not_forward_github_token(self):
        req=urllib.request.Request("https://api.github.com/repos/"+self.repo+"/releases/assets/1",headers={"Authorization":"Bearer secret","Accept":"application/octet-stream"})
        handler=GitHubRedirect()
        redirect=handler.redirect_request(req,None,302,"Found",{},"https://release-assets.githubusercontent.com/signed")
        self.assertIsNone(redirect.get_header("Authorization"))
        with self.assertRaisesRegex(ValueError,"redirect"):
            handler.redirect_request(req,None,302,"Found",{},"https://not-github.example/secret")

    def test_only_scoped_token_stored_encrypted_and_never_returned(self):
        release=Mock();secure=Mock();token="github_pat_"+"x"*70
        result=route(event("/api/release-source",{"token":token}),Memory(),state(),"test",NOW,"eu-west-2",secure,"abc12345",release)
        self.assertEqual(result["statusCode"],200)
        self.assertNotIn(token,result["body"])
        release.source.check_access.assert_called_once_with(token)
        secure.put_parameter.assert_called_once_with(Name="/clouddev2/abc12345/releases/github-token",Value=token,Type="SecureString",Tier="Standard",Overwrite=True)
        result=route(event("/api/release-source",{"token":token},age=901),Memory(),state(),"test",NOW,"eu-west-2",secure,"abc12345",release)
        self.assertEqual(result["statusCode"],403)
        result=route(event("/api/release-source",{"token":"ghp_broadclassic"}),Memory(),state(),"test",NOW,"eu-west-2",secure,"abc12345",release)
        self.assertEqual(result["statusCode"],400)

    def test_publish_assets_and_trust_pin_without_aws(self):
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location("publisher",ROOT/"tools"/"publish-release.py")
        import sys
        sys.path.insert(0,str(ROOT/"tools"))
        publisher=importlib.util.module_from_spec(spec);spec.loader.exec_module(publisher)
        with tempfile.TemporaryDirectory() as d:
            output=Path(d)
            manifest={"version":"2.1.0","releases":[{"component":"controller","summary":"UI"},{"component":"api","summary":"API"},{"component":"runner","summary":"Worker"}]}
            entries=publisher.build_release(manifest,self.key,output,self.repo)
            self.assertEqual(len(entries),3)
            template=json.loads((output/"clouddev2-bootstrap.json").read_text())
            resources=template["Resources"]
            self.assertEqual(set(template["Parameters"]),{"AdminEmail","AllowBedrock"})
            self.assertNotIn("ReleaseKey",resources)
            self.assertNotIn("PublisherPolicy",resources)
            self.assertEqual(resources["ApiFunction"]["Properties"]["Environment"]["Variables"]["RELEASE_MODULUS"],self.modulus)
            self.assertEqual(resources["RunnerFunction"]["Properties"]["Environment"]["Variables"]["RELEASE_MODULUS"],self.modulus)
            for entry in entries:
                bundle=json.loads((output/(entry["digest"]+".json")).read_text())
                self.assertEqual(validate_release(bundle,self.modulus)[0],entry["digest"])
            self.assertNotIn("PRIVATE KEY",(output/"clouddev2-bootstrap.json").read_text())

class Dispatch(unittest.TestCase):
    def test_no_second_periodic_worker_and_hard_stop_tick_unchanged(self):
        resources=json.loads((ROOT/"installer"/"clouddev2-bootstrap.json").read_text())["Resources"]
        self.assertEqual(resources["Tick"]["Properties"]["ScheduleExpression"],"rate(1 minute)")
        self.assertNotIn("UpdateTick",resources)
        self.assertIn("UpdaterAsyncConfig",resources)
        self.assertEqual(resources["UpdaterAsyncConfig"]["Properties"]["MaximumRetryAttempts"],0)
        role=json.dumps(resources["RunnerRole"])
        self.assertIn("function:clouddev2-${InstallationId}-updater",role)
        self.assertIn("github-token",json.dumps(resources["ApiRole"]))
        for name in ("InstanceRole","RunnerRole","StaticRole","UpdaterRole"):
            self.assertNotIn("github-token",json.dumps(resources[name]))

    def test_dispatch_only_if_update_job_needs_progress(self):
        s=state()
        self.assertFalse(should_wake_updater(s,NOW))
        s,j=new_request(s,"update-backend",ID,"admin",{"digest":"f"*64,"component":"api","version":"2.1.0"},NOW)
        self.assertFalse(should_wake_updater(s,NOW))
        self.assertTrue(should_wake_updater(s,NOW+timedelta(minutes=31)))
        s=approve(s,j["id"],j["plan_digest"],"admin",True,NOW)
        self.assertTrue(should_wake_updater(s,NOW))
        s["stop_requested"]={"at":NOW.isoformat()}
        self.assertFalse(should_wake_updater(s,NOW))

if __name__=="__main__":unittest.main()
