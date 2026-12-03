"""
Tests for the Phase 3 anomaly detection module (backend/ml/).

FeatureMatrix/ModelTests use small, controlled test data built in code -
not real Windows events - and need no database connection at all.

LiveAnomalyResultsTests exercise real Neon PostgreSQL storage/retrieval
and are skipped automatically when DATABASE_URL is not configured, so
the suite still runs without live credentials.
"""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import numpy as np
import pandas as pd

import database.db as db_module
from database.models import Event, EventAnomalyResult, ProcessedEvent
from ml.anomaly_detector import (
    MODEL_VERSION, build_anomaly_records, generate_anomaly_output,
    train_isolation_forest,
)
from ml.data_preparation import ML_FEATURES, prepare_feature_matrix


def _sample_processed_df():
    base = {
        "id": 0, "event_ref_id": 0, "event_id": 1000,
        "timestamp": pd.Timestamp("2024-01-08 09:00:00"),
        "provider": "ProviderA", "level": "Information", "log_name": "System",
        "computer_name": "TEST-PC",
        "severity_value": 1, "hour_of_day": 9, "day_of_week": 0,
        "is_weekend": False, "message_length": 20,
        "event_frequency": 1, "provider_frequency": 1,
    }
    rows = []
    for i in range(12):
        row = dict(base)
        row["id"] = i + 1
        row["event_ref_id"] = i + 1
        row["hour_of_day"] = 9
        row["message_length"] = 20 + i
        row["event_frequency"] = i + 1
        row["provider_frequency"] = i + 1
        rows.append(row)
    # One clearly different record so Isolation Forest has something to
    # separate from the rest of the (otherwise very similar) sample data.
    outlier = dict(base)
    outlier["id"] = 999
    outlier["event_ref_id"] = 999
    outlier["severity_value"] = 3
    outlier["hour_of_day"] = 3
    outlier["is_weekend"] = True
    outlier["message_length"] = 5000
    outlier["event_frequency"] = 500
    outlier["provider_frequency"] = 500
    rows.append(outlier)
    return pd.DataFrame(rows)


class FeatureMatrixTests(unittest.TestCase):
    def test_all_ml_features_present_and_numeric(self):
        X, reference_df = prepare_feature_matrix(_sample_processed_df())
        self.assertEqual(list(X.columns), ML_FEATURES)
        for column in X.columns:
            self.assertTrue(pd.api.types.is_numeric_dtype(X[column]))

    def test_reference_df_aligned_with_feature_matrix(self):
        X, reference_df = prepare_feature_matrix(_sample_processed_df())
        self.assertEqual(len(X), len(reference_df))
        self.assertIn("id", reference_df.columns)
        self.assertIn("event_ref_id", reference_df.columns)

    def test_is_weekend_boolean_converted_to_numeric(self):
        X, _ = prepare_feature_matrix(_sample_processed_df())
        self.assertTrue(set(X["is_weekend"].unique()).issubset({0, 1}))

    def test_missing_feature_values_are_dropped_not_passed_to_model(self):
        df = _sample_processed_df()
        df.loc[0, "severity_value"] = None
        X, reference_df = prepare_feature_matrix(df)
        self.assertEqual(len(X), len(df) - 1)
        self.assertNotIn(df.loc[0, "id"], reference_df["id"].tolist())

    def test_non_numeric_feature_values_are_dropped_safely(self):
        df = _sample_processed_df()
        df["message_length"] = df["message_length"].astype(object)
        df.loc[1, "message_length"] = "not-a-number"
        X, reference_df = prepare_feature_matrix(df)
        self.assertEqual(len(X), len(df) - 1)
        self.assertFalse(X.isna().any().any())


class IsolationForestTests(unittest.TestCase):
    def setUp(self):
        self.X, self.reference_df = prepare_feature_matrix(_sample_processed_df())

    def test_model_initializes_with_configured_parameters(self):
        model = train_isolation_forest(
            self.X, n_estimators=50, contamination=0.1, random_state=42
        )
        self.assertEqual(model.n_estimators, 50)
        self.assertEqual(model.contamination, 0.1)
        self.assertEqual(model.random_state, 42)

    def test_predictions_generated_for_every_row(self):
        model = train_isolation_forest(
            self.X, n_estimators=50, contamination=0.1, random_state=42
        )
        is_anomaly, anomaly_scores = generate_anomaly_output(model, self.X)
        self.assertEqual(len(is_anomaly), len(self.X))
        self.assertEqual(len(anomaly_scores), len(self.X))
        self.assertEqual(is_anomaly.dtype, np.bool_)

    def test_anomaly_scores_are_floats_with_variation(self):
        model = train_isolation_forest(
            self.X, n_estimators=50, contamination=0.1, random_state=42
        )
        _, anomaly_scores = generate_anomaly_output(model, self.X)
        self.assertTrue(np.issubdtype(anomaly_scores.dtype, np.floating))
        self.assertGreater(anomaly_scores.max() - anomaly_scores.min(), 0)

    def test_reproducible_with_fixed_random_state(self):
        model_a = train_isolation_forest(
            self.X, n_estimators=50, contamination=0.1, random_state=42
        )
        model_b = train_isolation_forest(
            self.X, n_estimators=50, contamination=0.1, random_state=42
        )
        _, scores_a = generate_anomaly_output(model_a, self.X)
        _, scores_b = generate_anomaly_output(model_b, self.X)
        np.testing.assert_array_equal(scores_a, scores_b)

    def test_build_anomaly_records_shape(self):
        model = train_isolation_forest(
            self.X, n_estimators=50, contamination=0.1, random_state=42
        )
        is_anomaly, anomaly_scores = generate_anomaly_output(model, self.X)
        records = build_anomaly_records(
            self.reference_df, is_anomaly, anomaly_scores, MODEL_VERSION
        )
        self.assertEqual(len(records), len(self.X))
        for record in records:
            self.assertIn("processed_event_id", record)
            self.assertIn("anomaly_score", record)
            self.assertIn("is_anomaly", record)
            self.assertEqual(record["model_version"], MODEL_VERSION)
            self.assertIsInstance(record["is_anomaly"], bool)
            self.assertIsInstance(record["anomaly_score"], float)


class LiveAnomalyResultsTests(unittest.TestCase):
    """Requires a real DATABASE_URL pointing at Neon PostgreSQL."""

    TEST_EVENT_ID = 999997

    def _cleanup(self):
        session = db_module.get_session()
        try:
            raw = session.query(Event).filter_by(
                event_id=self.TEST_EVENT_ID, log_name="UnitTest"
            ).first()
            if raw:
                session.query(EventAnomalyResult).filter_by(
                    processed_event_id=(
                        session.query(ProcessedEvent.id)
                        .filter_by(event_ref_id=raw.id).scalar()
                    )
                ).delete()
                session.query(ProcessedEvent).filter_by(event_ref_id=raw.id).delete()
                session.query(Event).filter_by(id=raw.id).delete()
                session.commit()
        finally:
            session.close()

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_upsert_then_update_and_retrieve(self):
        db_module.init_db()
        self._cleanup()

        sample_event = {
            "event_id": self.TEST_EVENT_ID,
            "timestamp": datetime.datetime(2000, 1, 1, 0, 0, 0),
            "provider": "UnitTestProvider",
            "level": "Information",
            "message": "Unit test event",
            "log_name": "UnitTest",
            "computer_name": "UNIT-TEST-PC",
        }
        db_module.insert_events([sample_event])

        session = db_module.get_session()
        try:
            ref_id = session.query(Event).filter_by(
                event_id=self.TEST_EVENT_ID, log_name="UnitTest"
            ).one().id
        finally:
            session.close()

        processed_record = {
            "event_ref_id": ref_id,
            "event_id": self.TEST_EVENT_ID,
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
        db_module.upsert_processed_events([processed_record])

        session = db_module.get_session()
        try:
            processed_id = session.query(ProcessedEvent.id).filter_by(
                event_ref_id=ref_id
            ).scalar()
        finally:
            session.close()

        anomaly_record = {
            "processed_event_id": processed_id,
            "anomaly_score": -0.1234,
            "is_anomaly": True,
            "model_version": "unit-test-model",
        }

        inserted_first, updated_first = db_module.upsert_anomaly_results([anomaly_record])
        inserted_second, updated_second = db_module.upsert_anomaly_results([anomaly_record])

        self.assertEqual((inserted_first, updated_first), (1, 0))
        self.assertEqual((inserted_second, updated_second), (0, 1))

        session = db_module.get_session()
        try:
            stored = session.query(EventAnomalyResult).filter_by(
                processed_event_id=processed_id, model_version="unit-test-model"
            ).one()
            self.assertTrue(stored.is_anomaly)
            self.assertAlmostEqual(stored.anomaly_score, -0.1234, places=4)
        finally:
            session.close()

        self._cleanup()


if __name__ == "__main__":
    unittest.main()
