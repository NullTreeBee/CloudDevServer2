import base64
import copy
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from test_management import NOW, ID, ROOT, Memory, event, state
from clouddev.api import route
from clouddev.providers import initial, proposal, managed_config, validate
from clouddev.state import new_request, approve, active
from clouddev.infrastructure import DEFAULT, step
from clouddev.releases import rsa_modulus, validate_release, ReleaseStore

spec=importlib.util.spec_from_file_location("gateway",ROOT/"cloud-init/ai_gateway.py")
gateway=importlib.util.module_from_spec(spec);spec.loader.exec_module(gateway)

def config():
    value=initial()
    value["providers"]["gemini"]={"models":["gemini-test"],"context":128000,"output":4096}
    value["default"]="gemini/gemini-test"
    return value

class Providers(unittest.TestCase):
    def test_connect_requires_a_key_and_fixed_provider(self):
        with self.assertRaises(ValueError):proposal(initial(),config(),None,False)
        self.assertEqual(proposal(initial(),config(),"gemini",True)["rotate"],"gemini")
        bad=config();bad["providers"]["evil"]=bad["providers"]["gemini"]
        with self.assertRaises(ValueError):validate(bad)
        bad=config();bad["default"]="gemini/nonexistent"
        with self.assertRaises(ValueError):validate(bad)
        bad=config();bad["rpm"]=0
        with self.assertRaises(ValueError):validate(bad)
    def test_managed_config_contains_only_local_gateway(self):
        obj=managed_config(config());settings=obj["providers"]["clouddev-gemini"]["settings"]
        self.assertEqual(settings["baseURL"],"http://127.0.0.1:8091/gemini/v1")
        self.assertEqual(settings["apiKey"],"clouddev-local")
        self.assertEqual(obj["model"],"clouddev-gemini/gemini-test")
    def test_credential_is_secure_parameter_not_state_or_response(self):
        s=state();s.update(instance_id="i-test",power="running");store=Memory(s);ssm=Mock()
        key="secret-provider-key-12345"
        result=route(event("/api/providers",{"id":ID,"config":config(),"rotate":"gemini","key":key}),store,s,"test",NOW,"eu-west-2",ssm,"abc12345")
        self.assertEqual(result["statusCode"],202)
        self.assertNotIn(key,json.dumps(store.s));self.assertNotIn(key,result["body"])
        ssm.put_parameter.assert_called_once_with(Name=f"/clouddev2/abc12345/providers/stage/{ID}",Value=key,Type="SecureString",Overwrite=False)
        self.assertEqual(active(store.s)["status"],"awaiting-approval")
    def test_gateway_model_and_output_scope(self):
        settings=config()["providers"]["gemini"]
        body,tokens=gateway.request_body(b'{"model":"gemini-test","messages":[]}',settings,"gemini")
        self.assertEqual(json.loads(body)["max_tokens"],4096)
        self.assertGreater(tokens,4096)
        for raw in (b'{"model":"other","messages":[]}',b'{"model":"gemini-test","messages":[],"n":2}',b'{"model":"gemini-test","messages":[],"max_tokens":99999}'):
            with self.assertRaises(ValueError):gateway.request_body(raw,settings,"gemini")
        self.assertEqual(gateway.endpoint("gemini","eu-west-2")[0],"generativelanguage.googleapis.com")
        with self.assertRaises(KeyError):gateway.endpoint("evil","eu-west-2")
    def test_gateway_rate_limits_and_upstream_cooldown(self):
        with tempfile.TemporaryDirectory() as temp:
            clock=[0];meter=gateway.Meter(Path(temp)/"usage.json",lambda:clock[0])
            limits={"concurrency":1,"rpm":2,"tpm":10000}
            meter.begin("gemini",4000,limits)
            with self.assertRaises(gateway.Limited):meter.begin("openai",4000,limits)
            meter.end("gemini",429,4000,retry_after=30)
            with self.assertRaises(gateway.Limited):meter.begin("gemini",4000,limits)
            meter.begin("openai",4000,limits);meter.end("openai",200,4000,{"prompt_tokens":42,"completion_tokens":5})
            with self.assertRaises(gateway.Limited):meter.begin("openai",1,limits)
            clock[0]=61;meter.begin("gemini",4000,limits);meter.end("gemini",200,4000)
            self.assertEqual(json.loads((Path(temp)/"usage.json").read_text())["providers"]["openai"]["reported_input_tokens"],42)

class Catalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory();cls.key=Path(cls.directory.name)/"key.pem"
        subprocess.run(["openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:3072","-out",str(cls.key)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        der=subprocess.check_output(["openssl","pkey","-in",str(cls.key),"-pubout","-outform","DER"])
        cls.modulus=rsa_modulus(der)
    @classmethod
    def tearDownClass(cls):cls.directory.cleanup()
    def sign(self,payload):
        data=json.dumps(payload,sort_keys=True,separators=(",",":")).encode()
        signature=subprocess.check_output(["openssl","dgst","-sha256","-sign",str(self.key)],input=data)
        return {"payload":base64.b64encode(data).decode(),"signature":base64.b64encode(signature).decode()}
    def test_verified_catalog_and_mismatch(self):
        package=self.sign({"schema":4,"api_version":1,"version":"2.1.0","settings":DEFAULT})
        digest,_=validate_release(package,self.modulus)
        item={"digest":digest,"component":"infrastructure","version":"2.1.0","summary":"Retention"}
        catalog=self.sign({"schema":5,"api_version":1,"version":"2.1.0","entries":[item]})
        client=Mock()
        source=Mock();source.latest.return_value=("2.1.0",{})
        source.bundle.side_effect=lambda assets,name:catalog if name=="catalog.json" else package
        store=ReleaseStore(client,"private",self.modulus,source)
        self.assertEqual(store.listed(digest)["infrastructure"],DEFAULT)
        client.put_object.assert_called_once()
        self.assertEqual(client.put_object.call_args.kwargs["Key"],"releases/"+digest+".json")
        catalog["payload"]=base64.b64encode(b"tampered").decode()
        with self.assertRaises(ValueError):store.catalog()
    def test_infrastructure_change_and_rollback(self):
        desired={"log_retention_days":30,"api_rate":15,"api_burst":25}
        s,j=new_request(state(),"update-infrastructure",ID,"admin",{"digest":"a"*64,"version":"2.1.0","settings":desired},NOW)
        s=approve(s,ID,j["plan_digest"],"admin",True,NOW)
        controls=Mock();controls.expected.side_effect=lambda v:v
        controls.read.side_effect=[DEFAULT,desired]
        releases=Mock();releases.load.return_value={"schema":4,"version":"2.1.0","settings":desired}
        for _ in range(3):s=step(s,controls,releases,NOW)
        self.assertEqual(s["infra"],desired)
        self.assertEqual(s["jobs"][0]["status"],"succeeded")
        controls.apply.assert_called_once_with(desired)
        s,j=new_request(s,"rollback-infrastructure","rollback-request-123456","admin",{"settings":DEFAULT},NOW)
        s=approve(s,j["id"],j["plan_digest"],"admin",True,NOW)
        controls.read.side_effect=[desired,DEFAULT]
        for _ in range(3):s=step(s,controls,releases,NOW)
        self.assertEqual(s["infra"],DEFAULT)
    def test_failed_infrastructure_apply_restores(self):
        desired={"log_retention_days":30,"api_rate":15,"api_burst":25}
        s,j=new_request(state(),"update-infrastructure",ID,"admin",{"digest":"a"*64,"version":"2.1.0","settings":desired},NOW)
        s=approve(s,ID,j["plan_digest"],"admin",True,NOW)
        controls=Mock();controls.expected.side_effect=lambda v:v
        controls.read.side_effect=[DEFAULT,DEFAULT]
        controls.apply.side_effect=[RuntimeError(),None]
        releases=Mock();releases.load.return_value={"schema":4,"version":"2.1.0","settings":desired}
        for _ in range(4):s=step(s,controls,releases,NOW)
        self.assertEqual(s["infra"],DEFAULT);self.assertEqual(s["jobs"][0]["status"],"failed")
        self.assertEqual(controls.apply.call_args.args,(DEFAULT,))
    def test_installer_has_minimal_parameters_and_no_runtime_signing(self):
        source=json.loads((ROOT/"installer/clouddev2-bootstrap.json").read_text())
        self.assertEqual(set(source["Parameters"]),{"AdminEmail","AllowBedrock"})
        resources=source["Resources"]
        self.assertNotIn("ReleaseKey",resources)
        self.assertNotIn("PublisherPolicy",resources)
        self.assertNotIn("AWS::KMS::Key",{r["Type"] for r in resources.values()})
        for name,obj in resources.items():
            if obj["Type"]=="AWS::IAM::Role":
                self.assertNotIn('"kms:Sign"',json.dumps(obj))
        self.assertIn("providers/stage",json.dumps(resources["ApiRole"]))
