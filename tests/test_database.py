"""
Tests for backend/database/models.py and backend/database/db.py.

EventModelTests check the ORM table structure and need no database
connection at all.

LiveDatabaseTests exercise real Neon PostgreSQL behavior (connection and
duplicate handling) and are skipped automatically when DATABASE_URL is
not configured, so the suite still runs without live credentials.
"""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import database.db as db_module
from database.models import Event, ProcessedEvent


class EventModelTests(unittest.TestCase):
    def test_table_name(self):
        self.assertEqual(Event.__tablename__, "events")

    def test_expected_columns_exist(self):
        columns = {column.name for column in Event.__table__.columns}
        expected = {
            "id", "event_id", "timestamp", "provider", "level",
            "message", "log_name", "computer_name", "created_at",
        }
        self.assertEqual(columns, expected)

    def test_no_ml_fields_present(self):
        columns = {column.name for column in Event.__table__.columns}
        ml_fields = (
            "anomaly_score", "is_anomaly", "classification",
            "prediction", "model_output",
        )
        for field in ml_fields:
            self.assertNotIn(field, columns)


class ProcessedEventModelTests(unittest.TestCase):
    def test_table_name(self):
        self.assertEqual(ProcessedEvent.__tablename__, "processed_events")

    def test_expected_columns_exist(self):
        columns = {column.name for column in ProcessedEvent.__table__.columns}
        expected = {
            "id", "event_ref_id", "event_id", "timestamp", "provider",
            "level", "log_name", "computer_name", "severity_value",
            "hour_of_day", "day_of_week", "is_weekend", "message_length",
            "event_frequency", "provider_frequency", "created_at",
        }
        self.assertEqual(columns, expected)

    def test_no_ml_fields_present(self):
        columns = {column.name for column in ProcessedEvent.__table__.columns}
        ml_fields = ("anomaly_score", "is_anomaly", "classification", "prediction")
        for field in ml_fields:
            self.assertNotIn(field, columns)

    def test_event_ref_id_is_unique(self):
        event_ref_column = ProcessedEvent.__table__.columns["event_ref_id"]
        self.assertTrue(event_ref_column.unique)


class LiveDatabaseTests(unittest.TestCase):
    """Requires a real DATABASE_URL pointing at Neon PostgreSQL."""

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_connection_succeeds(self):
        connected, message = db_module.test_connection()
        self.assertTrue(connected, message)

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_insert_then_skip_duplicate(self):
        ready, message = db_module.init_db()
        self.assertTrue(ready, message)

        sample_event = {
            "event_id": 999999,
            "timestamp": datetime.datetime(2000, 1, 1, 0, 0, 0),
            "provider": "UnitTestProvider",
            "level": "Information",
            "message": "Unit test event",
            "log_name": "UnitTest",
            "computer_name": "UNIT-TEST-PC",
        }

        session = db_module.get_session()
        try:
            session.query(Event).filter_by(
                event_id=999999, log_name="UnitTest"
            ).delete()
            session.commit()
        finally:
            session.close()

        inserted_first, duplicates_first = db_module.insert_events([sample_event])
        inserted_second, duplicates_second = db_module.insert_events([sample_event])

        self.assertEqual(inserted_first, 1)
        self.assertEqual(duplicates_first, 0)
        self.assertEqual(inserted_second, 0)
        self.assertEqual(duplicates_second, 1)

        session = db_module.get_session()
        try:
            session.query(Event).filter_by(
                event_id=999999, log_name="UnitTest"
            ).delete()
            session.commit()
        finally:
            session.close()

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_upsert_processed_event_inserts_then_updates(self):
        ready, message = db_module.init_db()
        self.assertTrue(ready, message)

        sample_event = {
            "event_id": 999998,
            "timestamp": datetime.datetime(2000, 1, 1, 0, 0, 0),
            "provider": "UnitTestProvider",
            "level": "Information",
            "message": "Unit test event",
            "log_name": "UnitTest",
            "computer_name": "UNIT-TEST-PC",
        }

        session = db_module.get_session()
        try:
            session.query(Event).filter_by(
                event_id=999998, log_name="UnitTest"
            ).delete()
            session.commit()
        finally:
            session.close()

        db_module.insert_events([sample_event])

        session = db_module.get_session()
        try:
            raw_row = session.query(Event).filter_by(
                event_id=999998, log_name="UnitTest"
            ).one()
            ref_id = raw_row.id
        finally:
            session.close()

        processed_record = {
            "event_ref_id": ref_id,
            "event_id": 999998,
            "timestamp": sample_event["timestamp"],
            "provider": "UnitTestProvider",
            "level": "Information",
            "log_name": "UnitTest",
            "computer_name": "UNIT-TEST-PC",
            "severity_value": 1,
            "hour_of_day": 0,
            "day_of_week": 5,
            "is_weekend": True,
            "message_length": 16,
            "event_frequency": 1,
            "provider_frequency": 1,
        }

        inserted_first, updated_first = db_module.upsert_processed_events(
            [processed_record]
        )
        inserted_second, updated_second = db_module.upsert_processed_events(
            [processed_record]
        )

        self.assertEqual((inserted_first, updated_first), (1, 0))
        self.assertEqual((inserted_second, updated_second), (0, 1))

        session = db_module.get_session()
        try:
            session.query(ProcessedEvent).filter_by(event_ref_id=ref_id).delete()
            session.query(Event).filter_by(id=ref_id).delete()
            session.commit()
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
