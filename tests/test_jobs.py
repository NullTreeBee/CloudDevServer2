import unittest
from datetime import datetime, timedelta, timezone
from clouddev.jobs import Job, digest


class JobTests(unittest.TestCase):
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    plan = b"immutable saved plan"
    release = digest(b"verified release")

    def job(self, action="configure"):
        return Job.create(action, "installation-1", "operator", 7, self.release)

    def planned(self, action="configure", destructive=False):
        return self.job(action).start_planning().publish_plan(
            self.plan, self.now + timedelta(minutes=10), self.now, destructive=destructive)

    def approved(self):
        return self.planned().approve("admin", digest(self.plan), 7, self.now)

    def test_apply_exact_plan_and_release(self):
        job = self.approved().start_apply(self.plan, 7, self.now, self.release)
        self.assertEqual(job.state, "applying")
        self.assertEqual(job.finish(True).state, "succeeded")
        self.assertEqual(job.finish(False).state, "failed")
        self.assertEqual(job.revision, 4)

    def test_no_apply_without_approval(self):
        with self.assertRaises(ValueError):
            self.planned().start_apply(self.plan, 7, self.now, self.release)

    def test_reject_tampered_expired_or_stale_plan(self):
        for plan, revision, now, release in (
            (b"different", 7, self.now, self.release),
            (self.plan, 8, self.now, self.release),
            (self.plan, 7, self.now + timedelta(minutes=10), self.release),
            (self.plan, 7, self.now, digest(b"another release")),
        ):
            with self.subTest(plan=plan, revision=revision, now=now), self.assertRaises(ValueError):
                self.approved().start_apply(plan, revision, now, release)

    def test_destructive_operation_requires_acknowledgement(self):
        for job in (self.planned("destroy-workspace"), self.planned(destructive=True)):
            with self.assertRaises(ValueError):
                job.approve("admin", digest(self.plan), 7, self.now)
            self.assertEqual(job.approve("admin", digest(self.plan), 7, self.now,
                                         acknowledge_destructive=True).state, "approved")

    def test_cancel_only_before_apply_and_plan_failure(self):
        self.assertEqual(self.approved().cancel().state, "cancelled")
        self.assertEqual(self.job().start_planning().fail_planning().state, "failed")
        with self.assertRaises(ValueError):
            self.approved().start_apply(self.plan, 7, self.now, self.release).cancel()

    def test_cannot_request_arbitrary_command_or_uninstall(self):
        for action in ("shell", "destroy-controller", "unknown"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.job(action)
