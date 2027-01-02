"""Exercise the burst orchestration with the real serial state machines."""
import base64
import hashlib
import io
import json
import unittest
from unittest.mock import Mock

from clouddev.aws_entry import has_update_work, runner_update_burst, updater_burst
from clouddev.runner import step as runner_step
from clouddev.state import active, cancel
from clouddev.updater import step as updater_step
from test_management import Memory, NOW
from test_update_queue import API, CONTROLLER, RUNNER, enqueue, ready_state
from test_updates_and_files import module


class Driver:
    def __init__(self, items):
        state = enqueue(ready_state(), items)[0] if items else ready_state()
        self.store = Memory(state)
        self.ws = Mock()
        self.ws.env = {}
        self.ws.owned_instances.return_value = None
        self.names = {"api": "isolated-api", "runner": "isolated-runner"}
        self.client = Mock()
        self.client.get_alias.return_value = {"FunctionVersion": "3", "RevisionId": "aliasrev"}
        self.code = b"PK\x03\x04candidate"
        self.sha = base64.b64encode(hashlib.sha256(self.code).digest()).decode()
        self.client.get_function_configuration.return_value = {
            "CodeSha256": self.sha, "RevisionId": "code-rev", "LastUpdateStatus": "Successful"}
        self.client.get_paginator.return_value.paginate.return_value = [{"Versions": []}]
        self.client.publish_version.return_value = {"Version": "4"}
        self.client.invoke.side_effect = lambda **kw: {"Payload": io.BytesIO(json.dumps({
            "clouddev2_health": 1, "component": kw["FunctionName"].split("-")[-1]}).encode())}
        packages = {item["digest"]: {**item, "schema": 2, "code": base64.b64encode(self.code).decode()}
                    for item in items}
        self.releases = Mock()
        self.releases.load.side_effect = lambda digest: packages[digest]
        self.ws.releases = self.releases
        self.calls = []
        self.transitions = []
        self.pause = Mock()

    def read(self):
        return self.store.read(None)

    def write(self, previous, updated):
        written = self.store.write(previous, updated)
        job = active(written)
        self.transitions.append(job["step"] if job else "terminal")
        return written

    def reconcile(self, previous):
        updated = runner_step(previous, self.ws, NOW)
        return self.write(previous, updated) if updated != previous else previous

    def advance(self, state):
        return updater_step(state, self.client, self.releases, self.names, NOW)

    def invoke(self, synchronous):
        self.calls.append(synchronous)
        if synchronous:
            current = self.read()
            updated = self.advance(current)
            if updated != current:
                self.write(current, updated)
        return True

    def burst(self, remaining=lambda: 30_000, batch=False, invoke=None):
        return runner_update_burst(self.reconcile(self.read()), self.read, self.reconcile,
                                   invoke or self.invoke, remaining, batch_updater=batch, pause=self.pause)


class FastUpdatesTests(unittest.TestCase):
    def test_legacy_stack_api_and_controller_complete_in_one_burst(self):
        d = Driver([CONTROLLER, API])
        result = d.burst()
        self.assertFalse(has_update_work(result))
        self.assertIsNone(active(result))
        self.assertEqual(result["backend_versions"]["api"], "4")
        self.assertEqual(result["controller_release"], CONTROLLER["digest"])
        self.assertEqual(d.calls, [True]*5)
        d.pause.assert_not_called()
        d.client.update_alias.assert_called_once()
        d.releases.activate.assert_called_once_with(CONTROLLER["digest"])
        self.assertLess(d.transitions.index("switch-alias"), d.transitions.index("terminal"))
        self.assertTrue(all(j["status"] == "succeeded" for j in result["jobs"]))

    def test_legacy_runner_health_check_must_be_dispatched_asynchronously(self):
        d = Driver([RUNNER, CONTROLLER])
        result = d.burst()
        self.assertEqual(active(result)["step"], "health-check")
        self.assertEqual(d.calls, [True, True, True, False])
        d.client.invoke.assert_not_called()
        d.client.update_alias.assert_not_called()
        # Emulate the immutable updater's asynchronous health check and then
        # another tick. Once the runner's alias changes, the old code exits.
        previous = d.read()
        d.write(previous, d.advance(previous))
        result = d.burst()
        self.assertEqual(result["backend_versions"]["runner"], "4")
        self.assertEqual(len(result["update_queue"]), 1)
        d.releases.activate.assert_not_called()

    def test_new_stack_updater_batches_all_ready_phases(self):
        d = Driver([API, CONTROLLER])
        state = d.burst(batch=True)
        self.assertEqual(d.calls, [False])
        result = updater_burst(state, d.read, d.write, d.advance, lambda: 30_000, pause=d.pause)
        self.assertIsNone(active(result))
        self.assertEqual(result["backend_versions"]["api"], "4")
        self.assertEqual(len(result["update_queue"]), 1)
        d.pause.assert_not_called()
        d.client.update_alias.assert_called_once()

    def test_no_progress_is_bounded(self):
        d = Driver([API])
        stalled = Mock(return_value=True)
        result = d.burst(invoke=stalled)
        self.assertEqual(stalled.call_count, 8)
        self.assertEqual(d.pause.call_count, 7)
        self.assertEqual(active(result)["status"], "queued")

    def test_low_time_budget_and_idle_do_not_start_sync_work(self):
        d = Driver([API])
        d.burst(remaining=lambda: 8_000)
        self.assertEqual(d.calls, [False])
        d.client.update_alias.assert_not_called()
        d = Driver([])
        d.burst()
        self.assertEqual(d.calls, [])

    def test_cancel_between_persisted_stages_prevents_activation(self):
        d = Driver([API])
        initial = d.burst(batch=True)
        def read_cancelled():
            current = d.read()
            if active(current) and active(current)["step"] == "prepare":
                d.write(current, cancel(current, active(current)["id"]))
            return d.read()
        result = updater_burst(initial, read_cancelled, d.write, d.advance, lambda: 30_000, pause=d.pause)
        self.assertIsNone(active(result))
        self.assertEqual(result["jobs"][0]["status"], "cancelled")
        d.client.update_alias.assert_not_called()

    def test_candidate_health_throttle_can_retry(self):
        d = Driver([RUNNER])
        state = d.burst()
        class Throttled(Exception):
            response = {"Error": {"Code": "TooManyRequestsException"}}
        normal = d.client.invoke.side_effect
        d.client.invoke.side_effect = [Throttled(), normal(FunctionName="isolated-runner")]
        result = updater_burst(state, d.read, d.write, d.advance, lambda: 30_000, pause=d.pause)
        self.assertEqual(result["backend_versions"]["runner"], "4")
        d.pause.assert_called_once_with(1)

    def test_template_scope_and_safety_tick(self):
        builder = module("fast_builder", "tools/build.py")
        resources = builder.template()["Resources"]
        self.assertEqual(resources["Tick"]["Properties"]["ScheduleExpression"], "rate(1 minute)")
        runner = resources["RunnerFunction"]["Properties"]
        self.assertEqual(runner["ReservedConcurrentExecutions"], 1)
        self.assertEqual(runner["Environment"]["Variables"]["FAST_UPDATER_BATCH"], "true")
        statements = resources["ApiRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        wake = [s for s in statements if "lambda:InvokeFunction" in s["Action"]]
        self.assertEqual(len(wake), 1)
        self.assertEqual(wake[0]["Resource"], builder.arn("lambda", "function:clouddev2-${InstallationId}-runner:live"))
        self.assertEqual(resources["RunnerWakeAsyncConfig"]["Properties"]["MaximumRetryAttempts"], 0)


if __name__ == "__main__":
    unittest.main()
