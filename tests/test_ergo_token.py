"""Mocked checks: no live AWS credentials or inference."""
import importlib.util
import pathlib
import stat
import tempfile
import unittest
from datetime import timedelta

path = pathlib.Path(__file__).resolve().parents[1] / "cloud-init" / "ergo_token.py"
spec = importlib.util.spec_from_file_location("ergo_token", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class TokenTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.destination = pathlib.Path(tmp.name) / "run" / "token.env"

    def test_writes_only_bearer_with_restricted_mode(self):
        provider = object()
        def fake(**kwargs):
            self.assertEqual(kwargs["region"], "eu-west-2")
            self.assertIs(kwargs["aws_credentials_provider"], provider)
            self.assertEqual(kwargs["expiry"], timedelta(hours=2))
            return "bedrock-api-key-test_123&Version=1"
        module.write_token("eu-west-2", self.destination, provider, fake)
        self.assertEqual(self.destination.read_text(), "AWS_BEARER_TOKEN_BEDROCK=bedrock-api-key-test_123&Version=1\n")
        self.assertEqual(stat.S_IMODE(self.destination.stat().st_mode), 0o600)

    def test_invalid_token_fails_closed(self):
        module.write_token("eu-west-2", self.destination, object(), lambda **k: "bedrock-api-key-old")
        with self.assertRaises(RuntimeError):
            module.write_token("eu-west-2", self.destination, object(), lambda **k: "bad\nINJECTION=1")
        self.assertFalse(self.destination.exists())

    def test_refresh_failure_removes_old_token(self):
        module.write_token("eu-west-2", self.destination, object(), lambda **k: "bedrock-api-key-old")
        def fail(**kwargs):
            raise RuntimeError("network")
        with self.assertRaises(RuntimeError):
            module.write_token("eu-west-2", self.destination, object(), fail)
        self.assertFalse(self.destination.exists())

    def test_invalid_region_rejected_before_provider_call(self):
        with self.assertRaises(ValueError):
            module.write_token("bad-region;anything", self.destination, object(), lambda **k: self.fail("provider called"))

if __name__ == "__main__":
    unittest.main()
