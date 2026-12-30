"""Offline regression tests; no AWS or systemd calls."""
import base64
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from clouddev.config import WorkspaceConfig, service_features
from clouddev.runner import Workspace, step
from clouddev.state import new_request, approve, active
from test_management import NOW, ID, state, event, Memory
from clouddev.api import route

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("service_features",ROOT/"cloud-init"/"service_features.py")
services=importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)

def workspace(power="running"):
    ws=Mock()
    ws.env={"FEATURES_DOCUMENT":"fixed","PRICE_LOOKUP":"true","DIAGNOSTICS_DOCUMENT":"diagnose","HUB_DOCUMENT":"hub","ERGO_ALLOWED":"true"}
    ws.owned_instances.return_value={"InstanceId":"i-test","InstanceType":"m7i-flex.large","State":{"Name":power}}
    ws.resize_volume.return_value=True
    ws.ssm_online.return_value=True
    ws.hourly_price.return_value=.09
    return ws

def with_config(**changes):
    s=state()
    s["config"]=WorkspaceConfig.from_dict(changes).to_dict()
    s["instance_id"]="i-test"
    s["power"]="stopped"
    return s

class Features(unittest.TestCase):
    def test_legacy_state_defaults_and_validation(self):
        self.assertEqual(service_features({}), {"enable_vscode":True,"enable_docker":True,"enable_development_hub":True,"agent_concurrency":1})
        for bad in [{"enable_vscode":1},{"enable_docker":"false"},{"diagnostic_interval_minutes":3},
                    {"enable_development_hub":False,"notify_agent_completion":True},
                    {"diagnostic_interval_minutes":0,"idle_minutes":15},{"enable_docker":False,"idle_minutes":15},
                    {"gp3_monthly_mills_per_gib":-1},{"agent_concurrency":9}]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):WorkspaceConfig.from_dict(bad)
        self.assertEqual(WorkspaceConfig(diagnostic_interval_minutes=0).diagnostic_interval_minutes,0)

    def test_stopped_configuration_does_not_mutate_running_services(self):
        s=with_config()
        desired=WorkspaceConfig(enable_vscode=False,enable_docker=False).to_dict()
        s,j=new_request(s,"configure",ID,"admin",desired,NOW)
        s=approve(s,ID,j["plan_digest"],"admin",False,NOW)
        ws=workspace("stopped")
        s=step(s,ws,NOW);s=step(s,ws,NOW+timedelta(minutes=1))
        self.assertFalse(s["config"]["enable_vscode"])
        ws.apply_features.assert_not_called()
        self.assertIsNone(active(s))

    def test_start_reconciles_and_reports_only_confirmed_services(self):
        s=with_config(enable_vscode=False,enable_docker=False,enable_development_hub=False)
        s["hub_version"]="old"
        s,_=new_request(s,"start",ID,"admin",None,NOW)
        ws=workspace("stopped")
        s=step(s,ws,NOW)
        s=step(s,ws,NOW+timedelta(minutes=1))
        ws.ec2.start_instances.assert_called_once_with(InstanceIds=["i-test"])
        ws.owned_instances.return_value["State"]["Name"]="running"
        ws.apply_features.side_effect=[(None,"cmd"),(True,"cmd")]
        s=step(s,ws,NOW+timedelta(minutes=2))
        self.assertNotIn("applied_service_features",s)
        self.assertTrue(s["feature_reconciliation_pending"])
        self.assertEqual(active(s)["step"],"reconciling-optional-services")
        ws.install_hub.assert_not_called()
        s=step(s,ws,NOW+timedelta(minutes=3))
        self.assertEqual(s["applied_service_features"],service_features(s["config"]))
        self.assertNotIn("feature_reconciliation_pending",s)
        self.assertNotIn("hub_version",s)
        self.assertIsNone(active(s))

    def test_failed_command_does_not_claim_applied_and_keeps_reconciliation(self):
        s=with_config(enable_vscode=False)
        s,_=new_request(s,"start",ID,"admin",None,NOW)
        ws=workspace()
        ws.apply_features.return_value=(False,"cmd")
        s=step(s,ws,NOW);s=step(s,ws,NOW+timedelta(minutes=1))
        self.assertEqual(s["jobs"][0]["status"],"failed")
        self.assertNotIn("applied_service_features",s)
        self.assertTrue(s["feature_reconciliation_pending"])

    def test_reenable_hub_installs_before_feature_reconciliation(self):
        s=with_config()
        s["applied_service_features"]=service_features({"enable_development_hub":False})
        s,_=new_request(s,"start",ID,"admin",None,NOW)
        ws=workspace();ws.install_hub.side_effect=[(None,"hub"),("new","hub")]
        ws.apply_features.return_value=(True,"features")
        s=step(s,ws,NOW);s=step(s,ws,NOW+timedelta(minutes=1))
        ws.apply_features.assert_not_called()
        s=step(s,ws,NOW+timedelta(minutes=2))
        self.assertEqual(s["hub_version"],"new")
        self.assertTrue(s["applied_service_features"]["enable_development_hub"])

    def test_disabled_automatic_activity_does_not_call_optional_apis(self):
        s=with_config(enable_price_lookup=False,enable_sizing_advice=False,diagnostic_interval_minutes=0)
        ws=workspace();s=step(s,ws,NOW)
        ws.hourly_price.assert_not_called()
        ws.diagnostics.assert_not_called()
        # Hard runtime limit remains enforced.
        s.update(runtime_month=NOW.strftime("%Y-%m"),runtime_seconds=60*3600)
        s=step(s,ws,NOW+timedelta(minutes=1))
        ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])

    def test_price_override_avoids_pricing_when_no_sizing(self):
        s=with_config(hourly_compute_cents=8,enable_sizing_advice=False,diagnostic_interval_minutes=0)
        ws=workspace();step(s,ws,NOW)
        ws.hourly_price.assert_not_called()

    def test_hub_install_rejected_when_disabled(self):
        s=with_config(enable_development_hub=False);s["power"]="running"
        with self.assertRaises(ValueError):new_request(s,"install-hub",ID,"admin",None,NOW)

    def test_fixed_document_validates_settings_and_target_scope(self):
        value=service_features({"enable_vscode":False})
        encoded=base64.b64encode(json.dumps(value).encode()).decode()
        self.assertEqual(services.decode(encoded),value)
        for invalid in [{**value,"command":"bash"},{**value,"enable_docker":"false"},{**value,"agent_concurrency":99}]:
            with self.assertRaises(ValueError):
                services.decode(base64.b64encode(json.dumps(invalid).encode()).decode())
        resources=json.loads((ROOT/"installer"/"clouddev2-bootstrap.json").read_text())["Resources"]
        doc=resources["FeaturesDocument"]["Properties"]["Content"]
        self.assertEqual(set(doc["parameters"]),{"Settings"})
        self.assertIn("FeaturesDocument",json.dumps(resources["RunnerRole"]))
        self.assertNotIn("FeaturesDocument",json.dumps(resources["InstanceRole"]))
        self.assertNotIn("AWS-RunShellScript",json.dumps(resources["RunnerRole"]))

    def test_agent_limit_is_bound_in_hub(self):
        import sys
        sys.path.insert(0,str(ROOT/"hub"))
        from agents import AgentManager
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            mgr=AgentManager(Mock(),d,max_active=1)
            self.assertEqual(mgr.max_active,1)
            with self.assertRaises(ValueError):AgentManager(Mock(),d,max_active=0)

if __name__=="__main__":unittest.main()
