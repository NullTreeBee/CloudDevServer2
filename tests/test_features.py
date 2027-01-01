"""Feature policy, private service/route reconciliation, and cost controls."""
import base64
import copy
import importlib.util
import json
import os
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch
import urllib.request
import urllib.error

from test_management import ROOT,NOW,ID,state,Memory,event
from clouddev.api import route
from clouddev.features import DEFAULT,desired,effective,validate,routes,hub_allowed
from clouddev.state import new_request,approve,active,checksum
from clouddev.runner import Workspace,step
from clouddev.infrastructure import step as infra_step,DEFAULT as INFRA_DEFAULT


def approved(s,action,value):
    s,j=new_request(s,action,ID,"admin",value,NOW)
    return approve(s,ID,j["plan_digest"],"admin",True,NOW)


def workspace(power="running"):
    w=Mock()
    w.env={"FEATURE_DOCUMENT":"features","HUB_DOCUMENT":"hub","STANDARD_CREDITS":"true"}
    w.owned_instances.return_value={"InstanceId":"i-test","InstanceType":"m7i-flex.large","State":{"Name":power}}
    w.install_hub.return_value=("a"*16,"hub-command")
    w.health.return_value=("ready","healthy")
    return w


class Policy(unittest.TestCase):
    def test_finite_exact_typed_policy(self):
        for invalid in ({},DEFAULT|{"command":"sh"},DEFAULT|{"files":1},DEFAULT|{"max_parallel_agents":True},DEFAULT|{"max_parallel_agents":9}):
            with self.assertRaises(ValueError):validate(invalid)
        self.assertEqual(desired({}),DEFAULT)
        self.assertEqual(validate(DEFAULT),DEFAULT)

    def test_dependencies_preserve_preferences_and_known_routes(self):
        policy=DEFAULT|{"hub":False,"opencode":False,"files":True}
        self.assertTrue(policy["previews"])
        result=effective(policy)
        self.assertFalse(result["projects"]);self.assertFalse(result["github_login"]);self.assertFalse(result["previews"])
        self.assertFalse(result["managed_ai"]);self.assertTrue(result["codex"])
        self.assertEqual(routes(policy),{8445:8080,8446:None,8447:8090,8448:None,8449:None,8450:None,8451:None})
        self.assertFalse(hub_allowed(policy,"keep-awake"))
        self.assertFalse(hub_allowed(DEFAULT|{"projects":False},"agent-create"))
        self.assertFalse(hub_allowed(DEFAULT|{"github_login":False},"github-login"))

    def test_api_requires_approval_and_refuses_unknown_settings(self):
        store=Memory()
        policy=DEFAULT|{"vscode":False}
        response=route(event("/api/jobs",{"id":ID,"action":"configure-features","config":policy}),store,state(),"test",NOW,"eu-west-2")
        self.assertEqual(response["statusCode"],202)
        job=active(store.s)
        self.assertEqual(job["status"],"awaiting-approval")
        self.assertEqual(job["plan"]["current"],DEFAULT)
        self.assertEqual(store.s["features"],DEFAULT)
        store=Memory()
        response=route(event("/api/jobs",{"id":ID,"action":"configure-features","config":policy|{"ssh":False}}),store,state(),"test",NOW,"eu-west-2")
        self.assertNotEqual(response["statusCode"],202)

    def test_optional_mutations_are_refused_while_disabled(self):
        s=state();s.update(instance_id="i-test",power="running",features=DEFAULT|{"codex":False,"managed_ai":False,"hub":False})
        for action,proposal in [("install-codex",None),("install-hub",None),("configure-providers",None),("discover-models",None),("update-tool",{"tool":"codex"})]:
            with self.assertRaises(ValueError):new_request(s,action,ID,"admin",proposal,NOW)
        s["features"]=DEFAULT;s["features_applied"]=DEFAULT|{"codex":False};s["feature_policy_ready"]=True
        with self.assertRaises(ValueError):new_request(s,"install-codex",ID,"admin",None,NOW)

    def test_stopped_settings_save_then_apply_on_start(self):
        s=state();s.update(instance_id="i-test",power="stopped",features_applied=dict(DEFAULT),feature_policy_ready=True)
        w=workspace("stopped");policy=DEFAULT|{"vscode":False}
        s=approved(s,"configure-features",policy)
        s=step(s,w,NOW);s=step(s,w,NOW)
        self.assertEqual(s["features"],policy);self.assertEqual(s["features_applied"],DEFAULT)
        w.apply_features.assert_not_called()
        s,j=new_request(s,"start","start-request-123456","admin",None,NOW)
        s=step(s,w,NOW);s=step(s,w,NOW);w.ec2.start_instances.assert_called_once()
        w.owned_instances.return_value["State"]["Name"]="running"
        w.apply_features.side_effect=[(None,"feature-command"),(True,"feature-command")]
        w.install_codex.return_value=("1.2.3","codex")
        s=step(s,w,NOW);self.assertEqual(active(s)["step"],"applying-feature-settings")
        s=step(s,w,NOW);self.assertIsNone(active(s));self.assertEqual(s["features_applied"],policy)

    def test_running_apply_intent_first_and_failure_not_verified(self):
        s=state();s.update(instance_id="i-test",power="running",feature_policy_ready=True,features_applied=dict(DEFAULT))
        w=workspace();policy=DEFAULT|{"opencode":False,"codex":False}
        s=approved(s,"configure-features",policy)
        s=step(s,w,NOW);s=step(s,w,NOW);w.apply_features.assert_not_called()
        self.assertEqual(s["features"],policy)
        w.apply_features.side_effect=[(None,"feature-command"),(False,"feature-command")]
        s=step(s,w,NOW);s=step(s,w,NOW)
        self.assertEqual(s["jobs"][0]["status"],"failed")
        self.assertNotIn("features_applied",s);w.install_codex.assert_not_called()

    def test_existing_hub_upgraded_before_feature_apply(self):
        s=state();s.update(instance_id="i-test",power="running")
        w=workspace();policy=DEFAULT|{"codex":False,"hub":False}
        s=approved(s,"configure-features",policy)
        s=step(s,w,NOW);s=step(s,w,NOW)
        w.install_hub.side_effect=[(None,"hub"),("b"*16,"hub")]
        w.apply_features.return_value=(True,"feature")
        s=step(s,w,NOW);w.apply_features.assert_not_called()
        s=step(s,w,NOW);self.assertEqual(s["features_applied"],policy)
        self.assertTrue(s["feature_policy_ready"]);w.install_codex.assert_not_called()

    def test_install_flags_skip_optional_codex_and_apply_after_hub(self):
        s=state();s["features"]=DEFAULT|{"codex":False,"vscode":False}
        w=workspace();w.owned_instances.return_value=None;w.resize_volume.return_value=True;w.launch.return_value="i-test";w.attach.return_value=True
        s=approved(s,"install",None)
        s=step(s,w,NOW);s=step(s,w,NOW)
        w.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        w.apply_features.side_effect=[(None,"features"),(True,"features")]
        s=step(s,w,NOW);s=step(s,w,NOW)
        self.assertIsNone(active(s));self.assertEqual(s["features_applied"],s["features"])
        w.install_codex.assert_not_called()

    def test_ssm_success_requires_exact_policy_digest(self):
        ssm=Mock();w=Workspace(None,ssm,{"INSTALLATION":"x","VOLUME":"v","FEATURE_DOCUMENT":"fixed"},None)
        ssm.send_command.return_value={"Command":{"CommandId":"command"}}
        self.assertEqual(w.apply_features("i-test",DEFAULT),(None,"command"))
        call=ssm.send_command.call_args.kwargs
        self.assertEqual(call["DocumentName"],"fixed")
        self.assertEqual(json.loads(base64.b64decode(call["Parameters"]["Settings"][0])),DEFAULT)
        ssm.get_command_invocation.return_value={"Status":"Success","StandardOutputContent":"features wrong"}
        self.assertEqual(w.apply_features("i-test",DEFAULT,"command"),(False,"command"))
        ssm.get_command_invocation.return_value["StandardOutputContent"]="features "+checksum(DEFAULT)
        self.assertEqual(w.apply_features("i-test",DEFAULT,"command"),(True,"command"))


class Runtime(unittest.TestCase):
    def setUp(self):
        self.ns={"__name__":"feature_test"}
        for path in ("clouddev/features.py","cloud-init/feature_runtime.py","cloud-init/feature_task.py"):
            exec(compile((ROOT/path).read_text(),path,"exec"),self.ns)
    def test_no_arbitrary_services_and_preserved_recovery(self):
        ns=self.ns
        units=ns["feature_units"](DEFAULT|{"opencode":False,"vscode":False,"hub":False,"files":False})
        self.assertEqual(units,{"dev-opencode.service":False,"dev-code-server.service":False,"dev-files.service":False})
        self.assertNotIn("tailscaled",units)
        self.assertNotIn("ssh",units)
    def test_busy_hub_refuses_disruptive_changes(self):
        ns=self.ns
        with patch.dict(ns,{"feature_busy":lambda:True,"feature_command":Mock(),"feature_atomic":Mock(),"read_policy":lambda:dict(DEFAULT)}),patch("os.geteuid",return_value=0),patch.object(Path,"is_file",return_value=True):
            with self.assertRaisesRegex(ValueError,"busy"):ns["apply_features"](DEFAULT|{"hub":False})
            ns["feature_atomic"].assert_not_called()
    def test_failure_restores_previous_policy(self):
        ns=self.ns;policy=DEFAULT|{"vscode":False}
        atomic=Mock();services=Mock(side_effect=[RuntimeError("test"),None]);route_mock=Mock()
        with patch.dict(ns,{"feature_busy":lambda:False,"feature_command":Mock(),"feature_atomic":atomic,"feature_services":services,"feature_routes":route_mock,"feature_listeners":Mock(),"read_policy":lambda:dict(DEFAULT)}),patch("os.geteuid",return_value=0),patch.object(Path,"is_file",return_value=True):
            with self.assertRaises(RuntimeError):ns["apply_features"](policy)
        self.assertEqual([c.args[0] for c in atomic.call_args_list],[policy,DEFAULT,DEFAULT])
        route_mock.assert_called_once_with(DEFAULT)
    def test_remove_only_fixed_private_routes_and_verify(self):
        ns=self.ns;dns="example.tail123.ts.net";policy=DEFAULT|{"opencode":False,"previews":False}
        initial={"Web":{f"{dns}:{port}":{"Handlers":{"/":{"Proxy":f"http://127.0.0.1:{target}"}}} for port,target in routes(DEFAULT).items()}}
        initial["Web"][dns+":443"]={"Handlers":{"/":{"Proxy":"http://127.0.0.1:9999"}}}
        final=copy.deepcopy(initial)
        for port in (8446,8448,8449,8450,8451):del final["Web"][dns+":"+str(port)]
        status={"BackendState":"Running","Self":{"DNSName":dns+".","Tags":["tag:clouddev2-server"]}}
        cmd=Mock()
        with patch.dict(ns,{"feature_command":cmd}),patch("subprocess.run",return_value=Mock(stdout=json.dumps(status),returncode=0)),patch("subprocess.check_output",side_effect=[json.dumps(initial),json.dumps(final)]):
            ns["feature_routes"](policy)
        self.assertEqual({call.args[3] for call in cmd.call_args_list},{"--https="+str(p) for p in (8446,8448,8449,8450,8451)})
        self.assertTrue(all(call.args[-1]=="off" for call in cmd.call_args_list))
        with patch.dict(ns,{"feature_command":Mock()}),patch("subprocess.run",return_value=Mock(stdout=json.dumps(status),returncode=0)),patch("subprocess.check_output",side_effect=[json.dumps(initial),json.dumps(initial)]):
            with self.assertRaises(ValueError):ns["feature_routes"](policy)

    def test_disabled_hub_api_and_files_methods(self):
        spec=importlib.util.spec_from_file_location("feature_hub_test",ROOT/"hub/server.py")
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        server=ThreadingHTTPServer(("127.0.0.1",0),module.Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        headers={"Authorization":"Basic "+base64.b64encode(b"dev:test-pass").decode(),"X-CloudDev-File-Action":module.files.TOKEN,"Content-Type":"application/json"}
        def request(path,method="GET",body=None):
            if body is not None:body=json.dumps(body).encode()
            req=urllib.request.Request(f"http://127.0.0.1:{server.server_port}"+path,method=method,data=body,headers=headers)
            with urllib.request.urlopen(req,timeout=3) as res:return res.status
        try:
            with patch.dict(os.environ,{"OPENCODE_PASSWORD":"test-pass"}),patch.object(module,"FLAGS",effective(DEFAULT|{"files":False,"projects":False})):
                for path,method,body in [("/","GET",None),("/file?path=x","PUT",{}),("/directory?path=x","POST",{}),("/file?path=x","DELETE",None),("/hub/projects","GET",None),("/hub/action","POST",{"action":"agent-create","project":"x"})]:
                    with self.assertRaises(urllib.error.HTTPError) as error:request(path,method,body)
                    self.assertEqual(error.exception.code,403)
                self.assertEqual(request("/hub/status"),200)
            with patch.dict(os.environ,{"OPENCODE_PASSWORD":"test-pass"}),patch.object(module,"FLAGS",effective(DEFAULT|{"hub":False})):
                with self.assertRaises(urllib.error.HTTPError) as error:request("/hub/status")
                self.assertEqual(error.exception.code,403)
        finally:server.shutdown();server.server_close();thread.join(3)


class Costs(unittest.TestCase):
    def test_disabled_price_insights_never_fetch_prices(self):
        s=state();s["features"]=DEFAULT|{"cost_insights":False}
        w=workspace("stopped");w.owned_instances.return_value=None;w.env["PRICE_LOOKUP"]="true"
        step(s,w,NOW);w.hourly_price.assert_not_called();w.instance_prices.assert_not_called();w.gp3_price.assert_not_called()
    def test_gp3_price_uses_unique_positive_storage_price(self):
        pricing=Mock()
        pricing.get_products.return_value={"PriceList":[json.dumps({"product":{"productFamily":"Storage"},"terms":{"OnDemand":{"term":{"priceDimensions":{"item":{"unit":"GB-Mo","beginRange":"0","endRange":"Inf","pricePerUnit":{"USD":"0.0928"}}}}}}})]}
        w=Workspace(None,None,{"INSTALLATION":"x","VOLUME":"v"},None,pricing=pricing)
        self.assertEqual(w.gp3_price("eu-west-2"),0.0928)
        pricing.get_products.return_value["NextToken"]="more"
        self.assertIsNone(w.gp3_price("eu-west-2"))
    def test_retained_storage_requires_exact_owned_encrypted_gp3_disks(self):
        ec2=Mock();w=Workspace(ec2,None,{"INSTALLATION":"x","VOLUME":"v"},None)
        row={"VolumeId":"vol-old","Tags":[w.tag],"Encrypted":True,"VolumeType":"gp3","Size":40}
        ec2.describe_volumes.return_value={"Volumes":[row]}
        self.assertEqual(w.retained_storage(["vol-old"]),40)
        row["Encrypted"]=False
        self.assertIsNone(w.retained_storage(["vol-old"]))
        ec2.describe_volumes.assert_called_with(VolumeIds=["vol-old"])
    def test_template_low_cost_and_bounded_fixed_ssm_documents(self):
        resources=json.loads((ROOT/"installer/clouddev2-bootstrap.json").read_text())["Resources"]
        for name in ("RunnerFunction","UpdaterFunction"):
            self.assertEqual(resources[name]["Properties"]["LoggingConfig"]["SystemLogLevel"],"WARN")
        self.assertEqual(resources["Tick"]["Properties"]["ScheduleExpression"],"rate(1 minute)")
        self.assertNotIn("UpdateTick",resources)
        self.assertIn("UpdaterAsyncConfig",resources)
        self.assertEqual(resources["State"]["Properties"]["BillingMode"],"PAY_PER_REQUEST")
        self.assertTrue(resources["State"]["Properties"]["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"])
        self.assertNotIn("AWS::EC2::NatGateway",{v["Type"] for v in resources.values()})
        self.assertIn("FeatureDocument",json.dumps(resources["RunnerRole"]))
        self.assertNotIn("FeatureDocument",json.dumps(resources["InstanceRole"]))
        for resource in resources.values():
            if resource["Type"]=="AWS::SSM::Document":
                self.assertLess(len(json.dumps(resource["Properties"]["Content"]).encode()),65536)

    def test_t3_start_requires_verified_standard_cpu_credit(self):
        s=state();s["instance_id"]="i-test";s["power"]="stopped";s["config"]["instance_type"]="t3a.medium"
        w=workspace("stopped");w.owned_instances.return_value["InstanceType"]="t3a.medium";w.standard_credits.return_value=False
        s,j=new_request(s,"start",ID,"admin",None,NOW)
        s=step(s,w,NOW);s=step(s,w,NOW)
        self.assertEqual(s["jobs"][0]["status"],"failed");w.ec2.start_instances.assert_not_called()
    def test_approved_live_infrastructure_controls_no_release_or_new_iam(self):
        policy={"log_retention_days":7,"api_rate":5,"api_burst":10}
        s=state();s,j=new_request(s,"configure-infrastructure",ID,"admin",{"settings":policy},NOW)
        with self.assertRaises(ValueError):approve(s,ID,j["plan_digest"],"admin",False,NOW)
        s=approve(s,ID,j["plan_digest"],"admin",True,NOW)
        controls=Mock();controls.expected.side_effect=lambda x:x;controls.read.side_effect=[INFRA_DEFAULT,policy]
        releases=Mock()
        for _ in range(3):s=infra_step(s,controls,releases,NOW)
        releases.load.assert_not_called();controls.apply.assert_called_once_with(policy)
        self.assertEqual(s["infra"],policy);self.assertEqual(s["jobs"][0]["status"],"succeeded")

if __name__=="__main__":unittest.main()
