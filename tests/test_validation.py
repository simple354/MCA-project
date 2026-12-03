"""
Unit tests for backend/preprocessing/validation.py.

Uses small, controlled test data built in code - not real Windows events
and no database connection required.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pandas as pd

from preprocessing.validation import normalize_level, validate_and_clean


def _sample_df():
    return pd.DataFrame([
        {
            "event_ref_id": 1, "event_id": 1000, "timestamp": "2024-01-01 10:00:00",
            "provider": "  TestSource  ", "level": "information", "message": "  Hello  ",
            "log_name": "System", "computer_name": "TEST-PC",
        },
        {
            # exact duplicate identity (event_id, timestamp, provider, computer_name)
            "event_ref_id": 2, "event_id": 1000, "timestamp": "2024-01-01 10:00:00",
            "provider": "TestSource", "level": "Information", "message": "Different text",
            "log_name": "System", "computer_name": "TEST-PC",
        },
        {
            "event_ref_id": 3, "event_id": 1001, "timestamp": "2024-01-01 11:00:00",
            "provider": "TestSource", "level": "SomethingWeird", "message": "",
            "log_name": "System", "computer_name": None,
        },
        {
            "event_ref_id": 4, "event_id": None, "timestamp": "2024-01-01 12:00:00",
            "provider": "TestSource", "level": "Error", "message": "Missing id",
            "log_name": "System", "computer_name": "TEST-PC",
        },
    ])


class NormalizeLevelTests(unittest.TestCase):
    def test_matches_known_level_case_insensitively(self):
        self.assertEqual(normalize_level("information"), "Information")
        self.assertEqual(normalize_level("  Warning  ".strip()), "Warning")

    def test_unknown_value_falls_back(self):
        self.assertEqual(normalize_level("SomethingWeird"), "Unknown")
        self.assertEqual(normalize_level(None), "Unknown")


class ValidateAndCleanTests(unittest.TestCase):
    def test_reports_raw_record_count(self):
        _, _, report = validate_and_clean(_sample_df())
        self.assertEqual(report["raw_records"], 4)

    def test_removes_duplicate_identity(self):
        valid, _, report = validate_and_clean(_sample_df())
        self.assertEqual(report["duplicate_records"], 1)
        self.assertEqual(len(valid[valid["event_id"] == 1000]), 1)

    def test_excludes_missing_required_field_with_reason(self):
        _, invalid, report = validate_and_clean(_sample_df())
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(invalid.iloc[0]["invalid_reason"], "event_id")

    def test_missing_computer_name_is_preserved_as_null_not_dropped(self):
        valid, _, report = validate_and_clean(_sample_df())
        self.assertEqual(report["missing_computer_name"], 1)
        row = valid[valid["event_id"] == 1001].iloc[0]
        self.assertTrue(pd.isna(row["computer_name"]))

    def test_empty_message_gets_placeholder(self):
        valid, _, _ = validate_and_clean(_sample_df())
        row = valid[valid["event_id"] == 1001].iloc[0]
        self.assertEqual(row["message"], "(no message available)")

    def test_unknown_level_normalized(self):
        valid, _, _ = validate_and_clean(_sample_df())
        row = valid[valid["event_id"] == 1001].iloc[0]
        self.assertEqual(row["level"], "Unknown")

    def test_text_fields_are_trimmed(self):
        valid, _, _ = validate_and_clean(_sample_df())
        row = valid[valid["event_id"] == 1000].iloc[0]
        self.assertEqual(row["provider"], "TestSource")


if __name__ == "__main__":
    unittest.main()
