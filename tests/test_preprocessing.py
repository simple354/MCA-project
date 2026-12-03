"""
Unit tests for backend/preprocessing/clean_events.py.

These use small, controlled test data built in code - they do not read
real Windows Event Logs and do not require a database connection.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pandas as pd

from preprocessing.clean_events import clean_events


def _sample_df():
    return pd.DataFrame([
        {
            "event_id": 1000, "timestamp": "2024-01-01 10:00:00",
            "provider": "TestSource", "level": "Information",
            "message": "First event", "log_name": "System",
            "computer_name": "TEST-PC",
        },
        {
            "event_id": 1000, "timestamp": "2024-01-01 10:00:00",
            "provider": "TestSource", "level": "Information",
            "message": "First event", "log_name": "System",
            "computer_name": "TEST-PC",
        },  # exact duplicate of the row above
        {
            "event_id": 1001, "timestamp": "not-a-valid-date",
            "provider": "TestSource", "level": "Error",
            "message": "Bad timestamp", "log_name": "System",
            "computer_name": "TEST-PC",
        },
        {
            "event_id": None, "timestamp": "2024-01-01 11:00:00",
            "provider": "TestSource", "level": "Warning",
            "message": "Missing event id", "log_name": "System",
            "computer_name": "TEST-PC",
        },
    ])


class CleanEventsTests(unittest.TestCase):
    def test_removes_exact_duplicates(self):
        cleaned = clean_events(_sample_df())
        self.assertEqual(len(cleaned[cleaned["event_id"] == 1000]), 1)

    def test_drops_rows_with_invalid_timestamp(self):
        cleaned = clean_events(_sample_df())
        self.assertNotIn(1001, cleaned["event_id"].tolist())

    def test_drops_rows_missing_required_fields(self):
        cleaned = clean_events(_sample_df())
        self.assertTrue(cleaned["event_id"].notna().all())

    def test_result_row_count(self):
        # Of the 4 input rows: 1 is a duplicate, 1 has a bad timestamp,
        # and 1 is missing event_id. Only the first row should remain.
        cleaned = clean_events(_sample_df())
        self.assertEqual(len(cleaned), 1)


if __name__ == "__main__":
    unittest.main()
