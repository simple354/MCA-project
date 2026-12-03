"""
Tests for backend/preprocessing/preprocessor.py.

LivePreprocessorTests exercises the real Neon round trip (read raw
events -> validate/clean -> engineer features -> store in
processed_events) and is skipped automatically when DATABASE_URL is not
configured, so the suite still runs without live credentials.
"""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import database.db as db_module
from database.models import ProcessedEvent
from preprocessing import preprocessor


class LivePreprocessorTests(unittest.TestCase):
    """Requires a real DATABASE_URL pointing at Neon PostgreSQL."""

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_main_runs_end_to_end_without_raising(self):
        """
        Regression test: ProcessedEvent has no `message` column - it only
        has message_length. The DataFrame built by load_raw_events()
        carries the raw message text through feature generation (needed
        there only to compute message_length), so preprocessor.main()
        must select just the columns ProcessedEvent actually has before
        inserting, or SQLAlchemy raises "Unconsumed column names: message".
        This was only catchable against a real database - the unit tests
        for validation.py/feature_engineering.py use small in-memory
        DataFrames and never exercise the actual insert.
        """
        ready, message = db_module.init_db()
        self.assertTrue(ready, message)

        output = io.StringIO()
        with redirect_stdout(output):
            preprocessor.main()  # must not raise on the real, current dataset

        self.assertIn("Preprocessing completed successfully.", output.getvalue())

        session = db_module.get_session()
        try:
            processed_count = session.query(ProcessedEvent).count()
        finally:
            session.close()
        self.assertGreater(processed_count, 0)


if __name__ == "__main__":
    unittest.main()
