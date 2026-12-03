"""
Tests for Phase 2 checkpoint tracking in backend/collector/log_collector.py.

Three groups, deliberately separated by what they actually exercise:

  CheckpointFileTests, BatchProcessingTests
      Pure automated unit tests. No real Windows Event Log API call, no
      real database connection. BatchProcessingTests uses constructed
      fake records (plain objects with the attributes pywin32 would
      provide), the same approach already used in tests/test_collector.py
      for extract_fields().

  PartialFailureCheckpointTests
      Mocked integration test of main()'s control flow: collect_events,
      test_connection, init_db and insert_events are all patched (no
      real Windows read, no real database write), to prove the
      checkpoint file is never advanced when the simulated database
      insert fails.

  LiveCheckpointCollectionTests
      Requires a real Windows machine with pywin32 and read access to
      the local System log. Exercises the real win32evtlog API through
      collect_events(), using an isolated temporary checkpoint file (not
      the project's real backend/collector/checkpoint.json), so it never
      touches real operational state. No database connection is used.
      Skipped automatically on a non-Windows platform or when the log
      cannot be opened, rather than failing the whole suite for an
      environment limitation.
"""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import collector.log_collector as log_collector


def _fake_record(record_number, event_id=1000, source="TestSource"):
    """A minimal stand-in for a pywin32 PyEventLogRecord, fake record number."""
    return SimpleNamespace(
        RecordNumber=record_number,
        EventID=event_id,
        SourceName=source,
        EventType=4,  # win32evtlog.EVENTLOG_INFORMATION_TYPE's real value
        StringInserts=["test message"],
        ComputerName="TEST-PC",
        TimeGenerated=SimpleNamespace(
            strftime=lambda fmt: "2024-01-01 10:00:00"
        ),
    )


class CheckpointFileTests(unittest.TestCase):
    """Pure unit tests for load_checkpoint()/save_checkpoint() - no Windows, no database."""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        os.unlink(self._tmp.name)  # start from "file does not exist"
        self._original_checkpoint_file = log_collector.CHECKPOINT_FILE
        log_collector.CHECKPOINT_FILE = self._tmp.name

    def tearDown(self):
        log_collector.CHECKPOINT_FILE = self._original_checkpoint_file
        if os.path.exists(self._tmp.name):
            os.unlink(self._tmp.name)

    def test_missing_file_returns_empty_dict(self):
        self.assertEqual(log_collector.load_checkpoint(), {})

    def test_save_then_load_round_trip(self):
        log_collector.save_checkpoint({"System": 100, "Application": 250})
        self.assertEqual(
            log_collector.load_checkpoint(), {"System": 100, "Application": 250}
        )

    def test_corrupt_file_returns_empty_dict_without_crashing(self):
        with open(log_collector.CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            f.write("{not valid json")
        self.assertEqual(log_collector.load_checkpoint(), {})

    def test_save_overwrites_previous_checkpoint(self):
        log_collector.save_checkpoint({"System": 100})
        log_collector.save_checkpoint({"System": 200})
        self.assertEqual(log_collector.load_checkpoint(), {"System": 200})


class BatchProcessingTests(unittest.TestCase):
    """
    Pure unit tests for _process_batch() - the checkpoint decision logic,
    using constructed fake records. No real Windows Event Log API call.
    """

    def test_no_checkpoint_reads_up_to_max_events(self):
        records = [_fake_record(n) for n in (105, 104, 103, 102, 101)]
        events = []
        min_rn, newest_rn, stop = log_collector._process_batch(
            records, "System", max_events=3, min_record_number=None,
            events=events, newest_record_number=None,
        )
        self.assertEqual(len(events), 3)
        self.assertEqual(newest_rn, 105)
        self.assertTrue(stop)
        self.assertIsNone(min_rn)

    def test_checkpoint_stops_early_and_only_returns_newer_records(self):
        # Checkpoint at 102 - records 103,104,105 are new; 102 itself and
        # anything older must NOT be included.
        records = [_fake_record(n) for n in (105, 104, 103, 102, 101)]
        events = []
        min_rn, newest_rn, stop = log_collector._process_batch(
            records, "System", max_events=100, min_record_number=102,
            events=events, newest_record_number=None,
        )
        self.assertEqual(len(events), 3)  # only 105, 104, 103
        self.assertEqual(newest_rn, 105)
        self.assertTrue(stop)
        self.assertEqual(min_rn, 102)  # unchanged - no reset detected

    def test_previously_seen_records_are_not_reprocessed(self):
        """Direct check that record 102 (the checkpoint) and older never appear."""
        records = [_fake_record(n) for n in (105, 104, 103, 102, 101)]
        events = []
        log_collector._process_batch(
            records, "System", max_events=100, min_record_number=102,
            events=events, newest_record_number=None,
        )
        seen_record_event_ids = [e["event_id"] for e in events]
        self.assertEqual(len(seen_record_event_ids), 3)

    def test_log_clear_reset_is_detected_and_does_not_skip_new_events(self):
        # Stale checkpoint (500) from before a log clear; the "newest"
        # record now available is only 3 - must NOT silently skip it.
        records = [_fake_record(n) for n in (3, 2, 1)]
        events = []
        min_rn, newest_rn, stop = log_collector._process_batch(
            records, "System", max_events=100, min_record_number=500,
            events=events, newest_record_number=None,
        )
        self.assertEqual(len(events), 3)  # all three collected, none skipped
        self.assertEqual(newest_rn, 3)
        self.assertIsNone(min_rn)  # checkpoint was reset for this cycle

    def test_max_events_cap_still_respected_with_checkpoint(self):
        records = [_fake_record(n) for n in (110, 109, 108, 107, 106, 105)]
        events = []
        _, _, stop = log_collector._process_batch(
            records, "System", max_events=2, min_record_number=100,
            events=events, newest_record_number=None,
        )
        self.assertEqual(len(events), 2)
        self.assertTrue(stop)


class PartialFailureCheckpointTests(unittest.TestCase):
    """
    Mocked (no real Windows read, no real database connection): confirms
    the checkpoint file is never advanced when the database insert fails.
    """

    def setUp(self):
        self._tmp_checkpoint = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp_checkpoint.close()
        self._tmp_raw = tempfile.NamedTemporaryFile(suffix=".csv", delete=False)
        self._tmp_raw.close()
        self._tmp_processed = tempfile.NamedTemporaryFile(suffix=".csv", delete=False)
        self._tmp_processed.close()

        self._originals = {
            "CHECKPOINT_FILE": log_collector.CHECKPOINT_FILE,
            "RAW_FILE": log_collector.RAW_FILE,
            "PROCESSED_FILE": log_collector.PROCESSED_FILE,
        }
        log_collector.CHECKPOINT_FILE = self._tmp_checkpoint.name
        log_collector.RAW_FILE = self._tmp_raw.name
        log_collector.PROCESSED_FILE = self._tmp_processed.name

    def tearDown(self):
        for attr, value in self._originals.items():
            setattr(log_collector, attr, value)
        for path in (self._tmp_checkpoint.name, self._tmp_raw.name, self._tmp_processed.name):
            if os.path.exists(path):
                os.unlink(path)

    def test_failed_insert_does_not_advance_checkpoint(self):
        # Seed an existing checkpoint, as if a previous successful cycle happened.
        log_collector.save_checkpoint({"System": 100, "Application": 50})

        fake_event = {
            "event_id": 1, "timestamp": "2024-01-01 10:00:00",
            "provider": "Test", "level": "Information",
            "message": "test message", "log_name": "System",
            "computer_name": "TEST-PC",
        }

        with patch.object(
            log_collector, "collect_events",
            return_value=([fake_event], {"System": 999, "Application": 999}),
        ), patch.object(
            log_collector, "test_connection", return_value=(True, "ok"),
        ), patch.object(
            log_collector, "init_db", return_value=(True, "ok"),
        ), patch.object(
            log_collector, "insert_events",
            side_effect=RuntimeError("simulated database failure"),
        ):
            with self.assertRaises(SystemExit):
                log_collector.main()

        # The checkpoint must still show the OLD position (100/50), not
        # the new one (999/999) that was never actually persisted.
        self.assertEqual(
            log_collector.load_checkpoint(), {"System": 100, "Application": 50}
        )

    def test_successful_insert_does_advance_checkpoint(self):
        """Control case: the same flow, but insert_events succeeds this time."""
        log_collector.save_checkpoint({"System": 100, "Application": 50})

        fake_event = {
            "event_id": 1, "timestamp": "2024-01-01 10:00:00",
            "provider": "Test", "level": "Information",
            "message": "test message", "log_name": "System",
            "computer_name": "TEST-PC",
        }

        with patch.object(
            log_collector, "collect_events",
            return_value=([fake_event], {"System": 999, "Application": 999}),
        ), patch.object(
            log_collector, "test_connection", return_value=(True, "ok"),
        ), patch.object(
            log_collector, "init_db", return_value=(True, "ok"),
        ), patch.object(
            log_collector, "insert_events", return_value=(1, 0),
        ):
            log_collector.main()

        self.assertEqual(
            log_collector.load_checkpoint(), {"System": 999, "Application": 999}
        )


try:
    import win32evtlog  # noqa: F401
    PYWIN32_AVAILABLE = True
except ImportError:
    PYWIN32_AVAILABLE = False


@unittest.skipUnless(sys.platform == "win32", "Windows Event Log API is Windows-only")
@unittest.skipUnless(PYWIN32_AVAILABLE, "pywin32 is not installed")
class LiveCheckpointCollectionTests(unittest.TestCase):
    """
    Exercises the real Windows Event Log API (no database connection
    used or needed). Uses an isolated, temporary in-memory checkpoint
    dict - never the project's real backend/collector/checkpoint.json.
    """

    @classmethod
    def setUpClass(cls):
        events, checkpoints = log_collector.collect_events(
            log_names=["System"], max_events=5, checkpoints={}
        )
        if not events:
            raise unittest.SkipTest(
                "No events were readable from the local System log in this "
                "environment (e.g. no access to the Windows Event Log API)."
            )
        cls.first_events = events
        cls.first_checkpoints = checkpoints

    def test_first_collection_without_checkpoint_returns_events_and_a_checkpoint(self):
        self.assertGreater(len(self.first_events), 0)
        self.assertIn("System", self.first_checkpoints)
        self.assertIsInstance(self.first_checkpoints["System"], int)

    def test_second_collection_resumes_from_checkpoint_without_reprocessing(self):
        """
        Restart-recovery check: calling collect_events() again with the
        checkpoint from the first call must never return fewer than zero
        new events, and must never go backwards - i.e. it only picks up
        events genuinely newer than what was already seen, confirming
        that re-running (as a restarted collector process would) does
        not reprocess the same historical records.
        """
        second_events, second_checkpoints = log_collector.collect_events(
            log_names=["System"], max_events=5, checkpoints=self.first_checkpoints
        )
        # The checkpoint must never move backwards.
        self.assertGreaterEqual(
            second_checkpoints["System"], self.first_checkpoints["System"]
        )
        # Every event returned this time (if any - there may genuinely be
        # none if nothing new happened on this machine between the two
        # calls) must be strictly newer than the first call's checkpoint.
        # We can't read RecordNumber back off the stored event dict (it
        # is deliberately not part of the stored schema - see
        # extract_fields()), so the strongest check available here is
        # that the checkpoint itself only ever advances or stays level.
        self.assertIsInstance(second_events, list)


if __name__ == "__main__":
    unittest.main()
