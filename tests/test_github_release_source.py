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

from clouddev.releases import GitHubReleaseSource, GitHubRedirect, ReleaseStore, DEFAULT_REPOSITORY_ID, canonical, validate_release
from clouddev.aws_entry import should_wake_updater
from clouddev.api import route
from clouddev.state import new_request, approve
from test_management import NOW, ID, event, state, Memory

ROOT=Path(__file__).resolve().parents[1]


class Source(unittest.TestCase):
    repo="NullTreeBee/CloudDevServer2"

    def details(self):
        return {"full_name":self.repo,"id":DEFAULT_REPOSITORY_ID}

    def fixture(self):
        package=({"schema":3,"api_version":1,"version":"2.1.0","component":"codex","tool_version":"1.2.3","sha256":"a"*64})
        digest,_=validate_release(package)
        catalogue=({"schema":5,"api_version":1,"version":"2.1.0","entries":[{"digest":digest,"component":"codex","version":"2.1.0","summary":"Update"}]})
        blobs={1:canonical(catalogue),2:canonical(package)}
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
            if req.full_url.endswith(self.repo):return io.BytesIO(json.dumps(self.details()).encode())
            return io.BytesIO(json.dumps(meta).encode() if req.full_url.endswith("/latest") else blobs[int(req.full_url.split("/")[-1])])
        opener.open.side_effect=open_
        source=GitHubReleaseSource(self.repo,lambda:"test-token",opener)
        s3=Mock();store=ReleaseStore(s3,"stage",source)
        self.assertEqual(store.catalog()[0]["digest"],digest)
        s3.put_object.assert_not_called()
        self.assertEqual(store.listed(digest)["tool"],"codex")
        s3.put_object.assert_called_once()
        self.assertEqual(s3.put_object.call_args.kwargs["Key"],"releases/"+digest+".json")

    def test_mutable_release_and_tampered_asset_are_rejected(self):
        digest,blobs,meta=self.fixture()
        source=GitHubReleaseSource(self.repo)
        source.request=Mock(side_effect=lambda path,*a,**k:json.dumps(self.details()).encode() if not path else json.dumps(meta).encode() if path.endswith("/latest") else blobs[int(path.split("/")[-1])])
        store=ReleaseStore(Mock(),"stage",source)
        meta["immutable"]=False
        with self.assertRaisesRegex(ValueError,"immutable"):store.catalog()
        meta["immutable"]=True
        blobs[2]+=b"tamper"
        with self.assertRaisesRegex(ValueError,"content changed"):store.listed(digest)
        store.client.put_object.assert_not_called()

    def test_catalog_tag_mismatch_and_wrong_repository_fail_closed(self):
        _,blobs,meta=self.fixture()
        source=GitHubReleaseSource(self.repo)
        meta["tag_name"]="v2.2.0"
        source.request=Mock(side_effect=lambda path,*a,**k:json.dumps(self.details()).encode() if not path else json.dumps(meta).encode() if path.endswith("/latest") else blobs[int(path.split("/")[-1])])
        with self.assertRaisesRegex(ValueError,"tag"):ReleaseStore(Mock(),"stage",source).catalog()
        source.repository_id=DEFAULT_REPOSITORY_ID+1
        with self.assertRaisesRegex(ValueError,"release repository"):ReleaseStore(Mock(),"stage",source).catalog()

    def test_cached_bytes_verified_again_and_no_upload_endpoint(self):
        digest,blobs,meta=self.fixture()
        s3=Mock()
        s3.get_object.return_value={"Body":io.BytesIO(blobs[2])}
        store=ReleaseStore(s3,"stage")
        self.assertEqual(store.load(digest)["component"],"codex")
        s3.get_object.return_value={"Body":io.BytesIO(blobs[2]+b" ")}
        with self.assertRaisesRegex(ValueError,"content changed"):store.load(digest)
        # Even an authenticated recent administrator cannot stage arbitrary bytes.
        release=Mock()
        result=route(event("/api/release",{"id":ID,"bundle":{"arbitrary":"code"}}),Memory(),state(),"test",NOW,"eu-west-2",releases=release)
        self.assertEqual(result["statusCode"],404)
        self.assertEqual(release.mock_calls,[])
        self.assertFalse(hasattr(store,"stage"))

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

    def test_backend_catalog_requests_are_reviewable_before_workspace_install(self):
        for component in ("api","runner"):
            with self.subTest(component=component):
                releases=Mock()
                releases.listed.return_value={"component":component,"digest":"a"*64,"version":"2.0.5"}
                store=Memory()
                denied=route(event("/api/catalog-release",{"id":ID,"digest":"a"*64},age=901),store,state(),"test",NOW,"eu-west-2",releases=releases)
                self.assertEqual(denied["statusCode"],403)
                self.assertEqual(json.loads(denied["body"])["error"],"Fresh sign-in required")
                releases.listed.assert_not_called()
                result=route(event("/api/catalog-release",{"id":ID,"digest":"a"*64}),store,state(),"test",NOW,"eu-west-2",releases=releases)
                self.assertEqual(result["statusCode"],202)
                job=json.loads(result["body"])["job"]
                self.assertEqual(job["action"],"update-backend")
                self.assertEqual(job["status"],"awaiting-approval")
                self.assertEqual(job["proposed"]["component"],component)

    def test_status_uses_executing_api_identity_without_mutating_saved_state(self):
        store=Memory()
        store.s["backend_versions"]={"api":"2"}
        store.s["release_runtime"]={"runner":{"lambda_version":"4","version":"2.0.4"}}
        runtime={"lambda_version":"3","version":"2.0.5"}
        result=route(event("/api/status"),store,state(),"test",NOW,"eu-west-2",runtime=runtime)
        data=json.loads(result["body"])
        self.assertEqual(data["release_runtime"]["api"],runtime)
        self.assertEqual(data["release_runtime"]["runner"]["lambda_version"],"4")
        self.assertNotIn("api",store.s["release_runtime"])

    def test_publish_assets_and_trust_pin_without_aws(self):
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location("publisher",ROOT/"tools"/"publish-release.py")
        import sys
        sys.path.insert(0,str(ROOT/"tools"))
        publisher=importlib.util.module_from_spec(spec);spec.loader.exec_module(publisher)
        with tempfile.TemporaryDirectory() as d:
            output=Path(d)
            manifest={"version":"2.1.0","releases":[{"component":"controller","summary":"UI"},{"component":"api","summary":"API"},{"component":"runner","summary":"Worker"}]}
            entries=publisher.build_release(manifest,output,self.repo)
            self.assertEqual(len(entries),3)
            template=json.loads((output/"clouddev2-bootstrap.json").read_text())
            resources=template["Resources"]
            self.assertEqual(set(template["Parameters"]),{"AdminEmail","AllowBedrock"})
            self.assertNotIn("ReleaseKey",resources)
            self.assertNotIn("PublisherPolicy",resources)
            api_env=resources["ApiFunction"]["Properties"]["Environment"]["Variables"]
            self.assertEqual(api_env["RELEASE_REPO"],self.repo)
            self.assertEqual(api_env["RELEASE_REPO_ID"],str(DEFAULT_REPOSITORY_ID))
            self.assertNotIn("RELEASE_MODULUS",api_env)
            for name in ("RunnerFunction","UpdaterFunction","StaticFunction"):
                self.assertNotIn("RELEASE_REPO",resources[name]["Properties"]["Environment"]["Variables"])
            routes=[r["Properties"]["RouteKey"] for r in resources.values() if r["Type"]=="AWS::ApiGatewayV2::Route"]
            self.assertNotIn("POST /api/release",routes)
            self.assertNotIn("POST /api/recovery/release",routes)
            for entry in entries:
                bundle=json.loads((output/(entry["digest"]+".json")).read_text())
                self.assertEqual(validate_release(bundle)[0],entry["digest"])
                self.assertEqual(hashlib.sha256((output/(entry["digest"]+".json")).read_bytes()).hexdigest(),entry["digest"])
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
