"""
Unit tests for backend/preprocessing/feature_engineering.py.

Uses small, controlled test data built in code - not real Windows events.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pandas as pd

from preprocessing.feature_engineering import FEATURE_COLUMNS, generate_features


def _sample_df():
    # 2024-01-06 is a Saturday, 2024-01-08 is a Monday.
    return pd.DataFrame([
        {
            "event_id": 1000, "timestamp": pd.Timestamp("2024-01-08 09:00:00"),
            "provider": "ProviderA", "level": "Information", "message": "hello",
            "log_name": "System", "computer_name": "TEST-PC",
        },
        {
            "event_id": 1000, "timestamp": pd.Timestamp("2024-01-08 10:00:00"),
            "provider": "ProviderA", "level": "Error", "message": "hello again",
            "log_name": "System", "computer_name": "TEST-PC",
        },
        {
            "event_id": 2000, "timestamp": pd.Timestamp("2024-01-06 23:00:00"),
            "provider": "ProviderB", "level": "Unknown", "message": "weekend event",
            "log_name": "Application", "computer_name": "TEST-PC",
        },
    ])


class GenerateFeaturesTests(unittest.TestCase):
    def test_all_expected_columns_present(self):
        result = generate_features(_sample_df())
        for column in FEATURE_COLUMNS:
            self.assertIn(column, result.columns)

    def test_severity_mapping(self):
        result = generate_features(_sample_df())
        info_row = result[result["level"] == "Information"].iloc[0]
        error_row = result[result["level"] == "Error"].iloc[0]
        unknown_row = result[result["level"] == "Unknown"].iloc[0]
        self.assertEqual(info_row["severity_value"], 1)
        self.assertEqual(error_row["severity_value"], 3)
        self.assertEqual(unknown_row["severity_value"], 0)

    def test_time_features(self):
        result = generate_features(_sample_df())
        monday_row = result[result["provider"] == "ProviderA"].iloc[0]
        weekend_row = result[result["provider"] == "ProviderB"].iloc[0]

        self.assertEqual(monday_row["day_of_week"], 0)  # Monday
        self.assertFalse(bool(monday_row["is_weekend"]))

        self.assertEqual(weekend_row["day_of_week"], 5)  # Saturday
        self.assertTrue(bool(weekend_row["is_weekend"]))
        self.assertEqual(weekend_row["hour_of_day"], 23)

    def test_message_length(self):
        result = generate_features(_sample_df())
        row = result[result["message"] == "hello"].iloc[0]
        self.assertEqual(row["message_length"], len("hello"))

    def test_frequency_is_cumulative_not_a_future_leaking_total(self):
        result = generate_features(_sample_df())
        provider_a_rows = result[result["provider"] == "ProviderA"].sort_values("timestamp")

        first_seen, second_seen = provider_a_rows["provider_frequency"].tolist()
        self.assertEqual(first_seen, 1)
        self.assertEqual(second_seen, 2)

        first_event_freq, second_event_freq = provider_a_rows["event_frequency"].tolist()
        self.assertEqual(first_event_freq, 1)
        self.assertEqual(second_event_freq, 2)


if __name__ == "__main__":
    unittest.main()
