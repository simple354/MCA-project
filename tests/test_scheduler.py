"""
Tests for Phase 3/4 continuous collection in backend/scheduler.py.

All tests here are mocked/pure unit tests - no real Windows Event Log
reads and no real database connection. The scheduler's own stage-calling
logic (run_cycle -> log_collector.main/preprocessor.main/...) is already
exercised against real Windows/Neon by the "Live" test classes in
tests/test_checkpoint.py and the other existing test files; this file
is specifically about the scheduler's own loop, overlap, and
failure-recovery behavior, which do not need real Windows/Neon access
to verify.

Status-derivation logic itself (running/stopped/error/stale/unknown) now
lives in backend/status.py and is tested in tests/test_status.py;
scheduler.py only calls into it (via `status_module`), so tests here
patch backend/status.py directly - `import status` here and
`scheduler.status_module` are the same module object (both resolve
through sys.modules["status"]), so patching one is visible through
the other.
"""

import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import scheduler
import status as status_module


class _StopLoop(Exception):
    """Used to break out of scheduler.main()'s while-loop after N iterations."""


def _sleep_after(n_calls, exception=_StopLoop):
    """Returns a fake time.sleep() that raises after being called n_calls times."""
    state = {"count": 0}

    def fake_sleep(_seconds):
        state["count"] += 1
        if state["count"] >= n_calls:
            raise exception()

    return fake_sleep


class _IsolatedStatusFileTestCase(unittest.TestCase):
    """Shared setup: redirect status_module.STATUS_FILE to a scratch file."""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        os.unlink(self._tmp.name)
        self._original_status_file = status_module.STATUS_FILE
        status_module.STATUS_FILE = self._tmp.name

    def tearDown(self):
        status_module.STATUS_FILE = self._original_status_file
        if os.path.exists(self._tmp.name):
            os.unlink(self._tmp.name)


class ContinuousOperationTests(_IsolatedStatusFileTestCase):
    """
    A. Continuous operation - verifies the loop runs multiple cycles and
    respects Config.PIPELINE_INTERVAL_SECONDS, without any real waiting.
    """

    def test_main_runs_multiple_cycles_not_just_one(self):
        with patch.object(scheduler, "run_cycle", return_value=(5, 2)) as mock_run_cycle, \
             patch.object(scheduler.time, "sleep", side_effect=_sleep_after(3)):
            with self.assertRaises(_StopLoop):
                scheduler.main()
        self.assertGreaterEqual(mock_run_cycle.call_count, 3)

    def test_sleep_is_called_with_the_configured_interval(self):
        captured = []

        def fake_sleep(seconds):
            captured.append(seconds)
            raise _StopLoop()

        with patch.object(scheduler, "run_cycle", return_value=(5, 2)), \
             patch.object(scheduler.time, "sleep", side_effect=fake_sleep):
            with self.assertRaises(_StopLoop):
                scheduler.main()
        self.assertEqual(captured, [scheduler.Config.PIPELINE_INTERVAL_SECONDS])


class CycleFailureRecoveryTests(_IsolatedStatusFileTestCase):
    """
    C. Failure recovery - an unexpected error in one cycle must not stop
    the loop, must be logged, and must not retry faster than the
    configured interval.
    """

    def test_unexpected_cycle_error_is_logged_and_loop_continues(self):
        call_results = [RuntimeError("simulated failure"), (5, 2)]

        def fake_run_cycle(last_known_count):
            result = call_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        with patch.object(scheduler, "run_cycle", side_effect=fake_run_cycle), \
             patch.object(scheduler.time, "sleep", side_effect=_sleep_after(2)):
            with self.assertRaises(_StopLoop):
                scheduler.main()

        status = status_module.read_status_file()
        # The second (successful) cycle's status must be the final one
        # recorded - proving the loop survived the first cycle's error.
        self.assertEqual(status["last_cycle_status"], "ok")
        self.assertEqual(status["events_collected_last_cycle"], 2)

    def test_single_cycle_error_is_recorded_without_crashing(self):
        with patch.object(scheduler, "run_cycle", side_effect=RuntimeError("db down")), \
             patch.object(scheduler.time, "sleep", side_effect=_sleep_after(1)):
            with self.assertRaises(_StopLoop):
                scheduler.main()

        status = status_module.read_status_file()
        self.assertEqual(status["last_cycle_status"], "error")
        self.assertIn("db down", status["last_error"])

    def test_cycle_error_updates_last_attempt_but_not_last_success(self):
        """
        last_success_at must only ever be advanced by a cycle that
        actually completed - a failed attempt must leave the previous
        success timestamp untouched, so the dashboard can show "still
        running, but its last attempt failed" rather than silently
        treating a failure as success.
        """
        call_results = [(5, 1), RuntimeError("transient failure")]

        def fake_run_cycle(last_known_count):
            result = call_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        with patch.object(scheduler, "run_cycle", side_effect=fake_run_cycle), \
             patch.object(scheduler.time, "sleep", side_effect=_sleep_after(2)):
            with self.assertRaises(_StopLoop):
                scheduler.main()

        status = status_module.read_status_file()
        self.assertEqual(status["last_cycle_status"], "error")
        first_success_at = status["last_success_at"]
        self.assertIsNotNone(first_success_at)
        self.assertNotEqual(status["last_attempt_at"], first_success_at)


class GracefulShutdownTests(_IsolatedStatusFileTestCase):
    """D. Shutdown - Ctrl+C must stop the loop and record state=stopped."""

    def test_keyboard_interrupt_stops_cleanly_and_records_stopped_status(self):
        with patch.object(scheduler, "run_cycle", return_value=(5, 0)), \
             patch.object(scheduler.time, "sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(SystemExit) as ctx:
                scheduler.main()
            self.assertEqual(ctx.exception.code, 0)

        status = status_module.read_status_file()
        self.assertEqual(status["state"], "stopped")
        self.assertIsNotNone(status["stopped_at"])


class OverlapPreventionTests(_IsolatedStatusFileTestCase):
    """
    E. Duplicate/overlap safety - a second instance must refuse to start
    while a genuinely live one already holds the status file, but a
    stale ("running" but dead pid) status must never permanently block
    a fresh start.
    """

    def test_refuses_to_start_when_another_live_instance_is_running(self):
        # This test process's own pid is guaranteed to be alive.
        status_module.write_status(
            pid=os.getpid(), state="running",
            started_at=datetime.now().isoformat(),
            last_attempt_at=datetime.now().isoformat(), last_cycle_status="ok",
        )
        with patch.object(scheduler, "run_cycle") as mock_run_cycle:
            with self.assertRaises(SystemExit) as ctx:
                scheduler.main()
            self.assertEqual(ctx.exception.code, 1)
        mock_run_cycle.assert_not_called()

    def test_stale_running_status_from_a_dead_pid_does_not_block_restart(self):
        status_module.write_status(
            pid=999999999, state="running",
            started_at=datetime.now().isoformat(),
            last_attempt_at=datetime.now().isoformat(), last_cycle_status="ok",
        )
        with patch.object(scheduler, "run_cycle", return_value=(5, 0)) as mock_run_cycle, \
             patch.object(scheduler.time, "sleep", side_effect=_sleep_after(1)):
            with self.assertRaises(_StopLoop):
                scheduler.main()
        mock_run_cycle.assert_called()


class RunCycleEventDeltaTests(unittest.TestCase):
    """
    B/F. run_cycle() must report a reliable before/after row-count delta
    (events_this_cycle), never the collector's own self-reported
    "inserted" count - see database/db.py:insert_events()'s known
    same-second-duplicate-batch quirk, which this deliberately avoids.
    """

    def test_first_cycle_with_no_prior_count_reports_none_for_events_this_cycle(self):
        with patch.object(scheduler, "_run_stage"), \
             patch.object(scheduler, "_current_event_count", return_value=10):
            count, events_this_cycle = scheduler.run_cycle(None)
        self.assertEqual(count, 10)
        self.assertIsNone(events_this_cycle)

    def test_subsequent_cycle_reports_the_actual_increase(self):
        with patch.object(scheduler, "_run_stage"), \
             patch.object(scheduler, "_current_event_count", return_value=13):
            count, events_this_cycle = scheduler.run_cycle(10)
        self.assertEqual(count, 13)
        self.assertEqual(events_this_cycle, 3)

    def test_cycle_with_no_new_events_reports_zero_not_none(self):
        with patch.object(scheduler, "_run_stage"), \
             patch.object(scheduler, "_current_event_count", return_value=10):
            count, events_this_cycle = scheduler.run_cycle(10)
        self.assertEqual(count, 10)
        self.assertEqual(events_this_cycle, 0)

    def test_unreachable_database_reports_none_and_keeps_previous_count(self):
        with patch.object(scheduler, "_run_stage"), \
             patch.object(scheduler, "_current_event_count", return_value=None):
            count, events_this_cycle = scheduler.run_cycle(10)
        self.assertEqual(count, 10)
        self.assertIsNone(events_this_cycle)


if __name__ == "__main__":
    unittest.main()
