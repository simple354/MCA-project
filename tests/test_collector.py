"""
Unit tests for backend/collector/log_collector.py.

These use a constructed fake event record (a plain object with the
attributes pywin32 would provide) - they do not read real Windows
Event Logs. See tests/test_live_collection.py for a test against real
Windows events.
"""

import datetime
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import win32evtlog

from collector.log_collector import extract_fields


def _fake_record(**overrides):
    defaults = dict(
        EventID=1074 | (0x1 << 16),  # upper bits must be masked off by extract_fields
        TimeGenerated=datetime.datetime(2024, 1, 1, 10, 30, 0),
        SourceName="User32",
        EventType=win32evtlog.EVENTLOG_INFORMATION_TYPE,
        StringInserts=["The process shut down."],
        ComputerName="TEST-PC",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class ExtractFieldsTests(unittest.TestCase):
    def test_extracts_expected_fields(self):
        result = extract_fields(_fake_record(), "System")

        self.assertEqual(result["event_id"], 1074)
        self.assertEqual(result["timestamp"], "2024-01-01 10:30:00")
        self.assertEqual(result["provider"], "User32")
        self.assertEqual(result["level"], "Information")
        self.assertEqual(result["log_name"], "System")
        self.assertEqual(result["computer_name"], "TEST-PC")
        self.assertEqual(result["message"], "The process shut down.")

    def test_falls_back_when_computer_name_missing(self):
        record = _fake_record()
        del record.ComputerName
        result = extract_fields(record, "System")
        self.assertEqual(result["computer_name"], "Unknown")

    def test_unknown_level_is_labeled(self):
        record = _fake_record(EventType=9999)
        result = extract_fields(record, "System")
        self.assertEqual(result["level"], "Unknown")


if __name__ == "__main__":
    unittest.main()
