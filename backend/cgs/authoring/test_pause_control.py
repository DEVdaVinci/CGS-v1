from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from uuid import uuid4

from .pause_control import PAUSE_FLAG, PAUSED_BY_AUTHOR, request_pause, settle_pause_request


def run_in(state, *, requested=False, error_code=""):
    report = {"retained": ["existing checkpoint metadata"]}
    if requested:
        report[PAUSE_FLAG] = True
    return SimpleNamespace(state=state, error_code=error_code, report=report, generation=uuid4(),
                           lease_until=datetime(2030, 1, 1, tzinfo=timezone.utc))


class PauseControlTests(unittest.TestCase):
    def test_queued_pause_fences_old_generation_and_is_idempotent(self):
        run = run_in("queued")
        original = run.generation
        self.assertEqual(request_pause(run), {"state", "error_code", "lease_until", "generation", "report"})
        self.assertEqual((run.state, run.error_code, run.lease_until), ("paused", PAUSED_BY_AUTHOR, None))
        self.assertNotEqual(run.generation, original)
        self.assertEqual(run.report, {"retained": ["existing checkpoint metadata"]})
        paused_generation = run.generation
        self.assertEqual(request_pause(run), set())
        self.assertEqual(run.generation, paused_generation)

    def test_running_pause_retains_admission_until_queued_boundary(self):
        run = run_in("running")
        original = run.generation, run.lease_until
        self.assertEqual(request_pause(run), {"report"})
        self.assertIs(run.report[PAUSE_FLAG], True)
        self.assertEqual((run.generation, run.lease_until), original)
        self.assertEqual((run.state, run.error_code), ("running", ""))
        self.assertEqual(request_pause(run), set())
        self.assertFalse(settle_pause_request(run))
        self.assertIs(run.report[PAUSE_FLAG], True)
        run.state = "queued"
        self.assertTrue(settle_pause_request(run))
        self.assertEqual((run.state, run.error_code, run.lease_until), ("paused", PAUSED_BY_AUTHOR, None))
        self.assertEqual(run.generation, original[0])
        self.assertNotIn(PAUSE_FLAG, run.report)
        self.assertFalse(settle_pause_request(run))

    def test_actual_outcomes_are_never_overwritten_by_pending_pause(self):
        for state, code in (("complete", ""), ("paused", "plan_limit"), ("failed", "analysis_failed"),
                            ("cancelled", ""), ("superseded", "AUTHORING_CHANGED")):
            with self.subTest(state=state):
                run = run_in(state, requested=True, error_code=code)
                original = run.generation, run.lease_until
                self.assertTrue(settle_pause_request(run))
                self.assertEqual((run.state, run.error_code), (state, code))
                self.assertEqual((run.generation, run.lease_until), original)
                self.assertNotIn(PAUSE_FLAG, run.report)
                self.assertEqual(request_pause(run), set())

    def test_unrequested_run_boundary_keeps_ordinary_state(self):
        run = run_in("queued", error_code="prior_failure")
        original = run.generation, run.lease_until
        self.assertFalse(settle_pause_request(run))
        self.assertEqual((run.state, run.error_code), ("queued", "prior_failure"))
        self.assertEqual((run.generation, run.lease_until), original)
