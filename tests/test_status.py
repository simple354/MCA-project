"""
Tests for backend/status.py - collector/scheduler process status
(Phase 4 live monitoring support).

Pure unit tests - no real Windows Event Log reads, no real database
connection. Each test uses an isolated temporary status file (never the
project's real backend/status.json), so this suite cannot be confused
by, or interfere with, an actually-running scheduler process.
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import status as status_module


class CollectorStatusDerivationTests(unittest.TestCase):
    """
    get_collector_status() must re-derive real state rather than trust
    a stale file verbatim - these are exactly the cases Phase 4 calls
    out explicitly (see status_module.get_collector_status()'s docstring).
    """

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        os.unlink(self._tmp.name)  # start from "file does not exist"
        self._original_status_file = status_module.STATUS_FILE
        status_module.STATUS_FILE = self._tmp.name

    def tearDown(self):
        status_module.STATUS_FILE = self._original_status_file
        if os.path.exists(self._tmp.name):
            os.unlink(self._tmp.name)

    def test_no_file_yet_is_unknown(self):
        self.assertEqual(status_module.get_collector_status()["state"], "unknown")

    def test_explicit_stopped_state_is_reported_as_stopped(self):
        status_module.write_status(
            pid=12345, state="stopped",
            stopped_at=datetime.now().isoformat(),
        )
        self.assertEqual(status_module.get_collector_status()["state"], "stopped")

    def test_running_with_dead_pid_is_reported_as_error(self):
        # PID 999999999 should never correspond to a real process - this
        # is the "forced crash, no clean shutdown" scenario the
        # requirements explicitly call out: a leftover "running" status
        # from a dead process must never be taken at face value.
        status_module.write_status(
            pid=999999999, state="running",
            last_attempt_at=datetime.now().isoformat(), last_cycle_status="ok",
        )
        self.assertEqual(status_module.get_collector_status()["state"], "error")

    def test_running_with_live_pid_and_recent_attempt_is_reported_as_running(self):
        # Use this very test process's own pid - guaranteed to be alive,
        # no mocking of the Windows tasklist call needed.
        status_module.write_status(
            pid=os.getpid(), state="running",
            started_at=datetime.now().isoformat(),
            last_attempt_at=datetime.now().isoformat(),
            last_success_at=datetime.now().isoformat(),
            last_cycle_status="ok",
        )
        self.assertEqual(status_module.get_collector_status()["state"], "running")

    def test_running_with_live_pid_but_old_attempt_is_reported_as_stale(self):
        long_ago = datetime.now() - timedelta(seconds=status_module._STALE_AFTER_SECONDS + 60)
        status_module.write_status(
            pid=os.getpid(), state="running",
            started_at=long_ago.isoformat(),
            last_attempt_at=long_ago.isoformat(), last_success_at=long_ago.isoformat(),
            last_cycle_status="ok",
        )
        self.assertEqual(status_module.get_collector_status()["state"], "stale")

    def test_old_test_status_is_not_incorrectly_shown_as_current_online_status(self):
        """
        Regression check for the exact scenario the requirements warned
        about: backend/status.json left over from an earlier forced
        crash/restart test must never be mistaken for a currently-running
        collector just because the file exists and claims state=running.
        """
        status_module.write_status(
            pid=999999999, state="running",
            started_at=(datetime.now() - timedelta(hours=2)).isoformat(),
            last_attempt_at=(datetime.now() - timedelta(hours=2)).isoformat(),
            last_cycle_status="ok",
        )
        result = status_module.get_collector_status()
        self.assertNotEqual(result["state"], "running")
        self.assertEqual(result["state"], "error")

    def test_running_process_reports_last_success_and_last_attempt_separately(self):
        """
        A process whose most recent attempt failed, but which succeeded
        earlier, must still report that earlier success distinctly from
        the failed attempt - this is the whole reason the two timestamps
        are not collapsed into one.
        """
        earlier = (datetime.now() - timedelta(seconds=5)).isoformat()
        now = datetime.now().isoformat()
        status_module.write_status(
            pid=os.getpid(), state="running",
            started_at=earlier,
            last_success_at=earlier, last_attempt_at=now,
            last_cycle_status="error", last_error="simulated failure",
        )
        result = status_module.get_collector_status()
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["last_success_at"], earlier)
        self.assertEqual(result["last_attempt_at"], now)
        self.assertEqual(result["last_error"], "simulated failure")

    def test_events_collected_last_cycle_and_interval_are_surfaced(self):
        status_module.write_status(
            pid=os.getpid(), state="running",
            started_at=datetime.now().isoformat(),
            last_attempt_at=datetime.now().isoformat(),
            last_success_at=datetime.now().isoformat(),
            last_cycle_status="ok", events_collected_last_cycle=3,
        )
        result = status_module.get_collector_status()
        self.assertEqual(result["events_collected_last_cycle"], 3)
        self.assertEqual(result["interval_seconds"], status_module.Config.PIPELINE_INTERVAL_SECONDS)


class PidLivenessTests(unittest.TestCase):
    def test_none_pid_is_never_alive(self):
        self.assertFalse(status_module.is_pid_alive(None))

    def test_this_process_pid_is_alive(self):
        self.assertTrue(status_module.is_pid_alive(os.getpid()))

    def test_implausible_pid_is_not_alive(self):
        self.assertFalse(status_module.is_pid_alive(999999999))


class StatusFileIoTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        os.unlink(self._tmp.name)
        self._original_status_file = status_module.STATUS_FILE
        status_module.STATUS_FILE = self._tmp.name

    def tearDown(self):
        status_module.STATUS_FILE = self._original_status_file
        if os.path.exists(self._tmp.name):
            os.unlink(self._tmp.name)

    def test_read_missing_file_returns_none(self):
        self.assertIsNone(status_module.read_status_file())

    def test_write_then_read_round_trips(self):
        status_module.write_status(pid=42, state="running")
        self.assertEqual(status_module.read_status_file()["pid"], 42)

    def test_write_merges_rather_than_replaces(self):
        status_module.write_status(pid=42, state="running")
        status_module.write_status(last_cycle_status="ok")
        data = status_module.read_status_file()
        self.assertEqual(data["pid"], 42)
        self.assertEqual(data["last_cycle_status"], "ok")

    def test_corrupt_file_is_treated_as_missing_without_crashing(self):
        with open(status_module.STATUS_FILE, "w", encoding="utf-8") as f:
            f.write("{not valid json")
        self.assertIsNone(status_module.read_status_file())


if __name__ == "__main__":
    unittest.main()
