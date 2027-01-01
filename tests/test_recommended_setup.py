"""Recommended initial setup is cost-conscious, explicit and resource-neutral."""
import copy
import json
import unittest
from unittest.mock import Mock

from clouddev.api import route
from clouddev.aws_entry import default_state
from clouddev.config import WorkspaceConfig
from clouddev.features import DEFAULT, RECOMMENDED
from clouddev.runner import step
from clouddev.state import active, recommended_setup
from test_management import ID, NOW, Memory, event, state


class RecommendedSetupTests(unittest.TestCase):
    def prepared(self):
        s = state()
        s["power"] = "absent"
        s["release_runtime"] = {"runner": {"lambda_version": "3", "setup_profile_protocol": 1}}
        s["backend_versions"] = {"runner": "3"}
        return s

    def call(self, store, path, body=None, **kwargs):
        return route(event(path, body, **kwargs), store, state(), "test", NOW, "eu-west-2")

    def test_new_install_defaults(self):
        s = default_state({"AWS_REGION": "eu-north-1", "INITIAL_DISK_GB": "64", "VOLUME": "vol-test"})
        c = s["config"]
        self.assertEqual(c["region"], "eu-north-1")
        self.assertEqual(c["bedrock_region"], "eu-north-1")
        self.assertEqual(c["instance_type"], "t3a.large")
        self.assertEqual(c["workspace_gb"], 64)
        self.assertEqual(c["root_gb"], 24)
        self.assertEqual(c["idle_minutes"], 30)
        self.assertEqual((c["max_session_hours"], c["monthly_runtime_hours"]), (2, 60))
        self.assertEqual((c["budget_scope"], c["monthly_budget_usd"], c["ergo_monthly_budget_usd"]), ("workspace", 25, 8))
        self.assertEqual(c["backup_interval_hours"], 0)
        self.assertFalse(c["enable_ergo"])
        self.assertEqual(s["features"], RECOMMENDED)
        self.assertTrue(s["features"]["codex"])
        self.assertTrue(s["features"]["docker"])
        self.assertFalse(s["features"]["previews"])
        self.assertEqual(s["features"]["max_parallel_agents"], 1)
        self.assertFalse(s["ai"]["providers"])
        self.assertEqual(s["ai"]["concurrency"], 1)
        self.assertEqual(WorkspaceConfig().instance_type, "m7i-flex.large")
        self.assertEqual(DEFAULT["max_parallel_agents"], 8)

    def test_preserve_provisioned_disks_and_provider_configuration(self):
        s = self.prepared()
        s["config"].update(root_gb=36, workspace_gb=80, enable_ergo=True)
        s["ai"].update(providers={"bedrock": {"example": True}}, concurrency=3)
        before = copy.deepcopy(s)
        p = recommended_setup(s)
        self.assertEqual(s, before)
        self.assertEqual(p["config"]["workspace_gb"], 80)
        self.assertEqual(p["config"]["root_gb"], 36)
        self.assertTrue(p["config"]["enable_ergo"])
        self.assertEqual(p["ai_concurrency"], 3)

    def test_profile_requires_compatible_worker_and_uninstalled_workspace(self):
        for change in ({"release_runtime": {}}, {"backend_versions": {"runner": "2"}},
                       {"instance_id": "i-test", "power": "stopped"}):
            s = self.prepared()
            s.update(change)
            store = Memory(s)
            result = self.call(store, "/api/status")
            self.assertIsNone(json.loads(result["body"])["recommended_setup"])
            self.assertEqual(self.call(store, "/api/jobs", {"action": "configure-recommended", "id": ID})["statusCode"], 400)
            self.assertEqual(store.s["jobs"], [])

    def test_review_approve_and_apply_without_aws_resource_changes(self):
        store = Memory(self.prepared())
        before = copy.deepcopy(store.s)
        profile = recommended_setup(before)
        self.assertEqual(json.loads(self.call(store, "/api/status")["body"])["recommended_setup"], profile)
        body = {"action": "configure-recommended", "id": ID}
        self.assertEqual(self.call(store, "/api/jobs", {**body, "config": {"workspace_gb": 1}})["statusCode"], 400)
        self.assertEqual(self.call(store, "/api/jobs", body, age=901)["statusCode"], 403)
        self.assertEqual(self.call(store, "/api/jobs", body)["statusCode"], 202)
        job = active(store.s)
        self.assertEqual(job["status"], "awaiting-approval")
        self.assertEqual(store.s["config"], before["config"])
        self.assertEqual(store.s["features"], before["features"])
        workspace = Mock()
        workspace.owned_instances.return_value = None
        self.assertEqual(step(store.s, workspace, NOW)["config"], before["config"])
        self.assertEqual(self.call(store, "/api/approve", {"id": ID, "digest": "wrong"})["statusCode"], 400)
        self.assertEqual(self.call(store, "/api/approve", {"id": ID, "digest": job["plan_digest"]})["statusCode"], 202)
        queued = step(store.s, workspace, NOW)
        self.assertEqual(active(queued)["status"], "running")
        result = step(queued, workspace, NOW)
        self.assertIsNone(active(result))
        self.assertEqual(result["jobs"][0]["status"], "succeeded")
        self.assertEqual(result["config"], profile["config"])
        self.assertEqual(result["features"], profile["features"])
        self.assertEqual(result["ai"]["concurrency"], 1)
        self.assertEqual(result["volume_id"], before["volume_id"])
        self.assertEqual(result["config_revision"], before["config_revision"] + 1)
        self.assertFalse(result.get("budget_approved"))
        self.assertEqual([call[0] for call in workspace.mock_calls], ["owned_instances"] * 3)
