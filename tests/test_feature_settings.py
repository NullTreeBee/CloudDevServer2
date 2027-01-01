"""Regression tests for the additional PR settings, using the canonical feature policy."""
import unittest
from unittest.mock import Mock,patch
from datetime import timedelta
from clouddev.config import WorkspaceConfig
from clouddev.features import DEFAULT,desired,validate
from clouddev.runner import step
from clouddev.state import new_request
from test_management import NOW,ID,state
from test_features import workspace

class AdditionalCostSettings(unittest.TestCase):
    def test_legacy_defaults_and_extra_field_validation(self):
        legacy={k:v for k,v in DEFAULT.items() if k not in ("docker","sizing_advice")}
        self.assertEqual(validate(legacy),DEFAULT)
        for bad in ({"diagnostic_interval_minutes":3},{"gp3_monthly_mills_per_gib":-1},{"agent_concurrency":9}):
            with self.assertRaises(ValueError):WorkspaceConfig.from_dict(bad)
        for bad in ({"docker":"false"},{"sizing_advice":1}):
            with self.assertRaises(ValueError):validate(DEFAULT|bad)
        self.assertEqual(WorkspaceConfig(diagnostic_interval_minutes=0).diagnostic_interval_minutes,0)

    def test_older_settings_form_cannot_silently_enable_docker(self):
        s=state();s["features"]=DEFAULT|{"docker":False,"sizing_advice":False}
        old={k:v for k,v in DEFAULT.items() if k not in ("docker","sizing_advice")}
        s,j=new_request(s,"configure-features",ID,"admin",old,NOW)
        self.assertFalse(j["proposed"]["docker"]);self.assertFalse(j["proposed"]["sizing_advice"])
        _,replay=new_request(s,"configure-features",ID,"admin",old,NOW)
        self.assertEqual(replay,j)

    def test_manual_diagnostics_and_disabled_prices_preserve_runtime_stop(self):
        s=state();s.update(instance_id="i-test",power="running",features=DEFAULT|{"cost_insights":False})
        s["config"]["diagnostic_interval_minutes"]=0
        ws=workspace();ws.env.update(PRICE_LOOKUP="true",DIAGNOSTICS_DOCUMENT="diagnose")
        s=step(s,ws,NOW)
        ws.hourly_price.assert_not_called();ws.instance_prices.assert_not_called();ws.diagnostics.assert_not_called()
        s.update(runtime_month=NOW.strftime("%Y-%m"),runtime_seconds=60*3600)
        step(s,ws,NOW+timedelta(minutes=1))
        ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])

    def test_price_overrides_avoid_automatic_pricing_when_no_sizing(self):
        s=state();s.update(instance_id="i-test",power="running",features=DEFAULT|{"sizing_advice":False})
        s["config"].update(hourly_compute_cents=8,gp3_monthly_mills_per_gib=93,diagnostic_interval_minutes=0)
        ws=workspace();ws.env.update(PRICE_LOOKUP="true",DIAGNOSTICS_DOCUMENT="diagnose")
        step(s,ws,NOW)
        ws.hourly_price.assert_not_called();ws.instance_prices.assert_not_called();ws.gp3_price.assert_not_called()
        ws.diagnostics.assert_not_called()

    def test_idle_or_notification_policy_keeps_safety_diagnostics(self):
        s=state();s.update(instance_id="i-test",power="running")
        s["config"].update(idle_minutes=15,diagnostic_interval_minutes=0)
        ws=workspace();ws.env["DIAGNOSTICS_DOCUMENT"]="diagnose";ws.diagnostics.return_value=(None,"cmd")
        step(s,ws,NOW);ws.diagnostics.assert_called_once()
        s["features"]=DEFAULT|{"docker":False};ws.diagnostics.reset_mock()
        step(s,ws,NOW);ws.diagnostics.assert_not_called()

    def test_fixed_docker_service_only(self):
        from pathlib import Path
        root=Path(__file__).resolve().parents[1]
        ns={"__name__":"test"}
        exec((root/"clouddev/features.py").read_text(),ns)
        exec((root/"cloud-init/feature_runtime.py").read_text(),ns)
        exec((root/"cloud-init/feature_task.py").read_text(),ns)
        cmd=Mock()
        with patch.dict(ns,{"feature_command":cmd}),patch("subprocess.run",return_value=Mock(returncode=3)):
            ns["feature_docker"](False)
        cmd.assert_called_once_with(*ns["DOCKER_SERVICE"],"disable","--now","docker.service")
        self.assertIn("--user",ns["DOCKER_SERVICE"])
        self.assertIn("dev",ns["DOCKER_SERVICE"])
