import unittest
from clouddev.config import WorkspaceConfig


class ConfigurationTests(unittest.TestCase):
    def test_default_is_cost_guarded_and_round_trips(self):
        config = WorkspaceConfig()
        self.assertEqual(config.max_session_hours, 2)
        self.assertEqual(config.monthly_runtime_hours, 60)
        self.assertEqual(config.agent_concurrency, 1)
        self.assertFalse(config.enable_ergo)
        self.assertEqual(WorkspaceConfig.from_dict(config.to_dict()), config)

    def test_reject_unknown_or_secret_fields(self):
        for name in ("aws_secret_access_key", "tailscale_auth_key", "unexpected"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                WorkspaceConfig.from_dict({name: "not-in-config"})

    def test_invalid_values(self):
        for patch in (
            {"instance_type": "p5.48xlarge"}, {"instance_type": []},
            {"monthly_runtime_hours": 61}, {"max_session_hours": 25},
            {"max_session_hours": 2, "monthly_runtime_hours": 1},
            {"root_gb": 19}, {"workspace_gb": 20.5}, {"root_gb": True},
            {"monthly_budget_usd": 5, "ergo_monthly_budget_usd": 8},
            {"enable_ergo": "true"}, {"region": "x;rm"}, {"agent_concurrency": 0},
            {"monthly_budget_usd": 0},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                WorkspaceConfig.from_dict(patch)
