"""No external credentials or AWS calls: validate the reviewed setup protocol."""
import copy
import json
import unittest
from unittest.mock import Mock, patch
from datetime import timedelta

from clouddev.tailscale import TAG, append_policy, parse_policy, prepare, apply_network, mint_key, federated_key, PAIR_ERRORS
from clouddev.api import route
from clouddev.state import active
from clouddev.runner import Workspace, step
from test_management import Memory, state, event, NOW, ID

TOKEN="tskey-api-testSecret123456789012"
KEY="tskey-auth-testOneUse1234567890"
EMAIL="owner@example.com"
POLICY='''{
  // keep this comment
  "tagOwners": {"tag:other": ["other@example.com"],},
  "acls": [{"action":"accept","src":["other@example.com"],"dst":["tag:other:443"]}],
  "grants": [/* retained */ {"src":["other@example.com"],"dst":["tag:other"],"ip":["tcp:443"]}],
  "ssh": [],
  "tests": [{"src":"other@example.com","accept":["tag:other:443"]}],
}'''


class FakeTailnet:
    def __init__(self):
        self.policy=POLICY
        self.etag='"one"'
        self.dns=False
        self.https=False
        self.devices=[]
        self.writes=[]
    def get(self,suffix,stage,**kwargs):
        if suffix=="acl":return self.policy,self.etag
        if suffix=="dns/preferences":return {"magicDNS":self.dns}
        if suffix=="settings":return {"httpsEnabled":self.https}
        if suffix=="devices":return {"devices":copy.deepcopy(self.devices)}
        raise AssertionError(suffix)
    def post(self,suffix,stage,body,**kwargs):
        self.writes.append((suffix,copy.deepcopy(body),kwargs))
        if suffix=="acl":
            assert kwargs["etag"]==self.etag
            self.policy=body;self.etag='"two"';return {}
        if suffix=="dns/preferences":self.dns=True;return {}
        if suffix=="keys":
            if body.get("keyType")=="federated":return {"id":"client-0123456789"}
            return {"key":KEY}
        raise AssertionError(suffix)
    def request(self,method,path,stage,body=None,**kwargs):
        if method=="PATCH" and path=="/tailnet/-/settings":
            self.writes.append((path,body,kwargs));self.https=True;return {}
        if method=="GET" and path.startswith("/device/"):return copy.deepcopy(self.devices[0])
        if method=="POST" and path.endswith("/tags"):
            self.writes.append((path,body,kwargs));self.devices[0]["tags"]=body["tags"];return {}
        raise AssertionError((method,path))


class PolicyTests(unittest.TestCase):
    def test_add_only_preserves_comments_and_existing_sections(self):
        raw,changes=append_policy(POLICY,EMAIL)
        before,_=parse_policy(POLICY);after,_=parse_policy(raw)
        self.assertIn("// keep this comment",raw);self.assertIn("/* retained */",raw)
        self.assertEqual(after["acls"],before["acls"]);self.assertEqual(after["tests"],before["tests"])
        self.assertEqual(after["grants"][0],before["grants"][0])
        self.assertEqual(after["tagOwners"]["tag:other"],["other@example.com"])
        self.assertEqual(after["tagOwners"][TAG],[EMAIL])
        self.assertEqual(after["ssh"][0]["users"],["dev"])
        self.assertEqual(after["grants"][-1]["ip"],["tcp:22","tcp:8445-8451"])
        self.assertEqual(len(changes),3)
        self.assertEqual(append_policy(raw,EMAIL),(raw,[]))
    def test_empty_and_comments_after_last_entry(self):
        for raw in ('{}','{"grants":[{"src":["*"]} // comment\n]}','{"tagOwners":{},"ssh":[],}'):
            updated,_=append_policy(raw,EMAIL)
            self.assertIn(TAG,parse_policy(updated)[0]["tagOwners"])
        with self.assertRaises(ValueError):parse_policy('{"a":1,"a":2}')
    def test_refuse_unreviewed_retag(self):
        t=FakeTailnet();s=state();s.update(instance_id="i-test",power="running")
        t.devices=[{"hostname":"clouddev2-abc12345","user":EMAIL,"nodeId":"node-123","addresses":["100.66.1.2"],"tags":[]}]
        with self.assertRaisesRegex(ValueError,"retag"):prepare(t,s,"abc12345",EMAIL,False,False,None)
        plan=prepare(t,s,"abc12345",EMAIL,False,True,None)
        self.assertEqual(plan["device"]["id"],"node-123")
        apply_network(t,plan,"abc12345")
        self.assertEqual(t.devices[0]["tags"],[TAG])
        t.devices.append(copy.deepcopy(t.devices[0]))
        with self.assertRaisesRegex(ValueError,"Multiple"):prepare(t,s,"abc12345",EMAIL,False,True,None)
    def test_key_capability_is_narrow(self):
        t=FakeTailnet();self.assertEqual(mint_key(t,"abc12345"),KEY)
        req=t.writes[-1][1]
        self.assertEqual(req["expirySeconds"],3600)
        self.assertEqual(req["capabilities"]["devices"]["create"],{"reusable":False,"ephemeral":False,"preauthorized":True,"tags":[TAG]})


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.client=FakeTailnet();self.secure=Mock()
        self.s=state();self.s.update(instance_id="i-test",power="running")
        self.store=Memory(self.s)
    def call(self,body,now=NOW,identity=None):
        with patch("clouddev.tailscale.Tailnet",return_value=self.client):
            result=route(event("/api/pair",body),self.store,state(),"test",now,"eu-west-2",self.secure,"abc12345",tailscale_identity=identity)
        self.assertNotIn(TOKEN,result["body"]);self.assertNotIn(TOKEN,json.dumps(self.store.s))
        self.assertNotIn(KEY,result["body"]);self.assertNotIn(KEY,json.dumps(self.store.s))
        return result["statusCode"],json.loads(result["body"])
    def preview(self,**overrides):
        body={"mode":"preview","token":TOKEN,"source":EMAIL,"federation":False,"retag":False,**overrides}
        status,response=self.call(body)
        self.assertEqual(status,200,response)
        self.assertFalse(self.client.writes)
        return {**body,"mode":"apply","id":response["id"],"confirm":True}
    def test_review_and_apply_one_time_key(self):
        body=self.preview()
        code,response=self.call(body)
        self.assertEqual(code,202,response)
        self.assertTrue(self.store.s["tailscale_network_prepared"])
        self.assertEqual(active(self.store.s)["action"],"pair-tailscale")
        self.secure.put_parameter.assert_called_once()
        self.assertEqual(self.secure.put_parameter.call_args.kwargs["Value"],KEY)
        self.assertEqual(self.call(body)[0],400)
    def test_existing_device_and_key_free_retry(self):
        self.client.devices=[{"hostname":"clouddev2-abc12345","nodeId":"node-123","tags":[TAG],"addresses":["100.66.1.2"]}]
        code,response=self.call(self.preview())
        self.assertEqual(code,202,response);self.secure.put_parameter.assert_not_called()
        self.store=Memory(self.s)
        self.assertEqual(self.call({"mode":"retry","id":ID})[0],202)
        self.secure.put_parameter.assert_not_called()
    def test_changed_policy_or_options_reject_without_writes(self):
        body=self.preview()
        self.client.etag='"changed"'
        self.assertEqual(self.call(body)[0],400)
        self.assertFalse(self.client.writes)
        self.client.etag='"one"'
        self.assertEqual(self.call({**body,"source":"other@example.com"})[0],400)
        self.assertFalse(self.client.writes)
    def test_expired_review_and_no_approval(self):
        body=self.preview()
        self.assertEqual(self.call({**body,"confirm":False})[0],400)
        self.assertEqual(self.call(body,NOW+timedelta(minutes=11))[0],400)
        self.assertFalse(self.client.writes)
    def test_prepare_without_workspace(self):
        self.store=Memory(state())
        code,response=self.call(self.preview());self.assertEqual(code,200,response)
        self.assertTrue(self.store.s["tailscale_network_prepared"])
        self.secure.put_parameter.assert_not_called()
    def test_workload_trust_requires_stack_and_explicit_opt_in(self):
        body={"mode":"preview","token":TOKEN,"source":EMAIL,"federation":True,"retag":False}
        self.assertEqual(self.call(body)[0],400)
        self.assertFalse(self.client.writes)
        s=state();s["release_runtime"]={"runner":{"tailscale_federation_protocol":1}};self.store=Memory(s)
        identity=lambda:{"issuer":"https://abc.tokens.sts.global.api.aws","subject":"arn:aws:iam::123456789012:role/clouddev-runner"}
        code,r=self.call(body,identity=identity);self.assertEqual(code,200,r)
        code,r=self.call({**body,"mode":"apply","id":r["id"],"confirm":True},identity=identity);self.assertEqual(code,200,r)
        trust=self.store.s["tailscale_federation"]
        self.assertEqual(trust["client_id"],"client-0123456789")
        self.assertEqual(trust["audience"],"api.tailscale.com/clouddev2-abc12345")
        req=self.client.writes[-1][1];self.assertEqual(req["scopes"],["auth_keys"]);self.assertEqual(req["tags"],[TAG])
        self.assertEqual(self.call({"mode":"disable-federation","confirm":True})[0],200)
        self.assertNotIn("tailscale_federation",self.store.s)
    def test_federated_exchange_uses_short_lived_identity(self):
        sts=Mock();sts.get_web_identity_token.return_value={"WebIdentityToken":"jwt"}
        exchange=Mock();exchange.request.return_value={"access_token":"access"}
        client=FakeTailnet()
        with patch("clouddev.tailscale.Tailnet",side_effect=[exchange,client]):
            self.assertEqual(federated_key(sts,{"audience":"api.tailscale.com/clouddev2-abc12345","client_id":"client"},"abc12345"),KEY)
        sts.get_web_identity_token.assert_called_once_with(Audience=["api.tailscale.com/clouddev2-abc12345"],DurationSeconds=300,SigningAlgorithm="RS256")
        exchange.request.assert_called_once_with("POST","/oauth/token-exchange","workload token exchange",{"client_id":"client","jwt":"jwt"},form=True)
    def test_worker_automatically_queues_only_once(self):
        s=copy.deepcopy(self.s);s["tailscale_federation"]={"client_id":"client","audience":"api.tailscale.com/clouddev2-abc12345"}
        w=Mock();w.env={};w.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        w.installation="abc12345"
        planned=step(s,w,NOW)
        self.assertEqual(active(planned)["proposed"],{"mode":"federated"})
        self.assertEqual(planned["tailscale_auto_attempt"],"i-test")
        running=step(planned,w,NOW+timedelta(minutes=1))
        self.assertEqual(active(running)["status"],"running")
        with patch("clouddev.tailscale.federated_key",return_value=KEY):
            staged=step(running,w,NOW+timedelta(minutes=2))
        self.assertEqual(active(staged)["step"],"enrollment-key-prepared")
        self.assertNotIn(KEY,json.dumps(staged))
        w.ssm.put_parameter.assert_called_once()
        w.pair.return_value=("failed:wrong-tag","command")
        failed=step(staged,w,NOW+timedelta(minutes=3))
        self.assertIn("missing tag",failed["jobs"][0]["error"])
        w.ssm.delete_parameter.assert_called_once()

    def test_diagnostic_only_accepts_allowlisted_code(self):
        ssm=Mock();w=Workspace(Mock(),ssm,{"INSTALLATION":"abc12345","VOLUME":"vol-test"},{})
        ssm.get_command_invocation.return_value={"Status":"Failed","StandardErrorContent":"CLOUDDEV2_PAIR_ERROR:wrong-tag\n"}
        self.assertEqual(w.pair("i-test",ID,"cmd"),("failed:wrong-tag","cmd"))
        ssm.get_command_invocation.return_value={"Status":"Failed","StandardErrorContent":"CLOUDDEV2_PAIR_ERROR:secret\n"}
        self.assertEqual(w.pair("i-test",ID,"cmd"),("failed","cmd"))
