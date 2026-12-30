"""Offline tests for the persistent runtime meter."""
import datetime as dt
import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location("runtime_guard", pathlib.Path(__file__).resolve().parents[1] / "cloud-init" / "runtime_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

class RuntimeTests(unittest.TestCase):
    def test_running_and_reboots_count(self):
        now = dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc)
        a = guard.accrue(None, now, 120, "a")
        b = guard.accrue(a, now, 180, "a")
        c = guard.accrue(b, now, 90, "b")
        self.assertEqual([a["seconds"], b["seconds"], c["seconds"]], [120,180,330])
    def test_month_rollover(self):
        before = dt.datetime(2026, 12, 31, 23, 59, tzinfo=dt.timezone.utc)
        after = dt.datetime(2027, 1, 1, 0, 1, tzinfo=dt.timezone.utc)
        a = guard.accrue(None, before, 216000, "a")
        b = guard.accrue(a, after, 216120, "a")
        self.assertEqual(b["seconds"], 120)
        self.assertEqual(b["month"], "2027-01")
    def test_rollback_and_corruption_fail(self):
        now = dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc)
        a = guard.accrue(None, now, 120, "a")
        with self.assertRaises(ValueError):
            guard.accrue(a, now, 1, "a")
        with self.assertRaises(ValueError):
            guard.accrue(a, now.replace(month=11), 150, "a")
        with self.assertRaises(KeyError):
            guard.accrue({}, now, 1, "a")
