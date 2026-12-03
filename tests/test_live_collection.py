"""
Live test for backend/collector/log_collector.py against real Windows
Event Logs (see tests/test_collector.py for the fake-record unit tests
of field extraction logic).

Reads a handful of real events from the local System log through the
actual Windows Event Log API - no database connection is needed or
used, and nothing is written anywhere. Skipped automatically on a
non-Windows platform or when the log cannot be opened (for example, no
access to the Windows Event Log API in the current environment),
rather than failing the whole suite for an environment limitation.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

try:
    import win32evtlog  # noqa: F401
    from collector.log_collector import read_log
    PYWIN32_AVAILABLE = True
except ImportError:
    PYWIN32_AVAILABLE = False


REQUIRED_FIELDS = {
    "event_id", "timestamp", "provider", "level", "message",
    "log_name", "computer_name",
}


@unittest.skipUnless(sys.platform == "win32", "Windows Event Log API is Windows-only")
@unittest.skipUnless(PYWIN32_AVAILABLE, "pywin32 is not installed")
class LiveEventLogCollectionTests(unittest.TestCase):
    """Exercises the real Windows Event Log API, not a fake record."""

    @classmethod
    def setUpClass(cls):
        cls.events = read_log("System", max_events=5)
        if not cls.events:
            raise unittest.SkipTest(
                "No events were readable from the local System log in this "
                "environment (e.g. no access to the Windows Event Log API)."
            )

    def test_reads_real_events_from_system_log(self):
        self.assertGreater(len(self.events), 0)
        self.assertLessEqual(len(self.events), 5)

    def test_every_event_has_the_required_fields(self):
        for event in self.events:
            self.assertEqual(set(event.keys()), REQUIRED_FIELDS)

    def test_event_id_is_a_plain_integer(self):
        for event in self.events:
            self.assertIsInstance(event["event_id"], int)
            # extract_fields masks off the qualifier bits (see
            # backend/collector/log_collector.py:extract_fields) - the
            # stored value must fit in the 16-bit event id range.
            self.assertGreaterEqual(event["event_id"], 0)
            self.assertLessEqual(event["event_id"], 0xFFFF)

    def test_level_is_from_the_known_vocabulary(self):
        known_levels = {
            "Error", "Warning", "Information",
            "Audit Success", "Audit Failure", "Unknown",
        }
        for event in self.events:
            self.assertIn(event["level"], known_levels)

    def test_message_is_never_empty(self):
        # get_message() always falls back to a placeholder rather than
        # an empty string (see backend/collector/log_collector.py).
        for event in self.events:
            self.assertTrue(event["message"])

    def test_timestamp_matches_expected_format(self):
        import datetime
        for event in self.events:
            # Raises ValueError (failing the test) if the format does
            # not match "%Y-%m-%d %H:%M:%S".
            datetime.datetime.strptime(event["timestamp"], "%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    unittest.main()
