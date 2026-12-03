"""
Tests for the Phase 4 event classification module (backend/ml/).

DatasetTests/ModelTests use small, controlled test data built in code -
not real Windows events - and need no database connection at all.

LiveClassificationResultsTests exercise real Neon PostgreSQL storage/
retrieval and are skipped automatically when DATABASE_URL is not
configured, so the suite still runs without live credentials.
"""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import numpy as np
import pandas as pd

import database.db as db_module
from database.models import Event, EventClassificationResult, ProcessedEvent
from ml.event_classifier import (
    MODEL_VERSION, RF_FEATURES, build_classification_records, evaluate_model,
    get_feature_importance, prepare_classification_dataset, run_cross_validation,
    split_dataset, train_random_forest,
)
from ml.label_strategy import CATEGORY_LABELS, assign_category


def _sample_processed_df():
    """30 records: 10 per category (severity 1/2/3), plus 2 Unknown (severity 0)."""
    rows = []
    severities = {1: 10, 2: 10, 3: 10, 0: 2}
    row_id = 1
    for severity, count in severities.items():
        for i in range(count):
            rows.append({
                "id": row_id, "event_ref_id": row_id, "event_id": 1000 + severity,
                "timestamp": pd.Timestamp("2024-01-08 09:00:00") + pd.Timedelta(hours=i),
                "provider": f"Provider{severity}", "level": "Information",
                "log_name": "System", "computer_name": "TEST-PC",
                "severity_value": severity,
                "hour_of_day": (9 + i) % 24,
                "day_of_week": i % 7,
                "is_weekend": (i % 7) in (5, 6),
                "message_length": 20 + severity * 50 + i,
                "event_frequency": i + 1,
                "provider_frequency": i + 1,
            })
            row_id += 1
    return pd.DataFrame(rows)


class LabelStrategyTests(unittest.TestCase):
    def test_known_severities_mapped_correctly(self):
        labelled_df, excluded = assign_category(_sample_processed_df())
        self.assertEqual(excluded, 2)  # the 2 Unknown (severity_value 0) rows
        for severity, expected_category in ((1, "Normal"), (2, "Suspicious"), (3, "Critical")):
            rows = labelled_df[labelled_df["severity_value"] == severity]
            self.assertTrue((rows["category"] == expected_category).all())

    def test_unknown_severity_excluded_not_labelled(self):
        labelled_df, _ = assign_category(_sample_processed_df())
        self.assertNotIn(0, labelled_df["severity_value"].tolist())


class DatasetPreparationTests(unittest.TestCase):
    def setUp(self):
        self.labelled_df, _ = assign_category(_sample_processed_df())

    def test_severity_value_excluded_from_features(self):
        self.assertNotIn("severity_value", RF_FEATURES)

    def test_feature_matrix_matches_rf_features(self):
        X, y, reference_df = prepare_classification_dataset(self.labelled_df)
        self.assertEqual(list(X.columns), RF_FEATURES)
        for column in X.columns:
            self.assertTrue(pd.api.types.is_numeric_dtype(X[column]))

    def test_target_and_reference_aligned_with_features(self):
        X, y, reference_df = prepare_classification_dataset(self.labelled_df)
        self.assertEqual(len(X), len(y))
        self.assertEqual(len(X), len(reference_df))
        self.assertIn("id", reference_df.columns)
        self.assertIn("category", reference_df.columns)

    def test_missing_feature_values_dropped_safely(self):
        df = self.labelled_df.copy()
        df.loc[0, "message_length"] = None
        X, y, reference_df = prepare_classification_dataset(df)
        self.assertEqual(len(X), len(df) - 1)


class SplitTrainModelTests(unittest.TestCase):
    def setUp(self):
        labelled_df, _ = assign_category(_sample_processed_df())
        self.X, self.y, self.reference_df = prepare_classification_dataset(labelled_df)

    def test_stratified_split_preserves_all_records(self):
        X_train, X_test, y_train, y_test, ref_train, ref_test = split_dataset(
            self.X, self.y, self.reference_df, test_size=0.2, random_state=42
        )
        self.assertEqual(len(X_train) + len(X_test), len(self.X))
        self.assertEqual(len(y_train) + len(y_test), len(self.y))
        # No overlap between train and test reference ids (no shared records).
        train_ids = set(ref_train["id"])
        test_ids = set(ref_test["id"])
        self.assertEqual(train_ids & test_ids, set())

    def test_model_initializes_with_configured_parameters(self):
        X_train, X_test, y_train, y_test, ref_train, ref_test = split_dataset(
            self.X, self.y, self.reference_df, test_size=0.2, random_state=42
        )
        model = train_random_forest(
            X_train, y_train, n_estimators=50, max_depth=5,
            class_weight="balanced", random_state=42,
        )
        self.assertEqual(model.n_estimators, 50)
        self.assertEqual(model.max_depth, 5)
        self.assertEqual(model.class_weight, "balanced")
        self.assertEqual(model.random_state, 42)

    def test_predictions_generated_for_test_split(self):
        X_train, X_test, y_train, y_test, ref_train, ref_test = split_dataset(
            self.X, self.y, self.reference_df, test_size=0.2, random_state=42
        )
        model = train_random_forest(
            X_train, y_train, n_estimators=50, max_depth=5,
            class_weight="balanced", random_state=42,
        )
        results = evaluate_model(model, X_test, y_test)
        self.assertEqual(len(results["y_pred"]), len(X_test))
        self.assertTrue(0.0 <= results["accuracy"] <= 1.0)
        self.assertTrue(0.0 <= results["precision_macro"] <= 1.0)
        self.assertTrue(0.0 <= results["recall_macro"] <= 1.0)
        self.assertTrue(0.0 <= results["f1_macro"] <= 1.0)
        self.assertEqual(results["confusion_matrix"].shape, (3, 3))

    def test_feature_importance_covers_every_feature(self):
        X_train, X_test, y_train, y_test, ref_train, ref_test = split_dataset(
            self.X, self.y, self.reference_df, test_size=0.2, random_state=42
        )
        model = train_random_forest(
            X_train, y_train, n_estimators=50, max_depth=5,
            class_weight="balanced", random_state=42,
        )
        pairs = get_feature_importance(model, RF_FEATURES)
        self.assertEqual({feature for feature, _ in pairs}, set(RF_FEATURES))
        total_importance = sum(importance for _, importance in pairs)
        self.assertAlmostEqual(total_importance, 1.0, places=4)

    def test_cross_validation_runs_with_enough_samples_per_class(self):
        model = train_random_forest(
            self.X, self.y, n_estimators=50, max_depth=5,
            class_weight="balanced", random_state=42,
        )
        scores = run_cross_validation(model, self.X, self.y, random_state=42)
        self.assertIsNotNone(scores)
        self.assertTrue(all(0.0 <= score <= 1.0 for score in scores))

    def test_cross_validation_skipped_when_class_too_small(self):
        small_y = self.y.copy()
        # Shrink one class down to a single sample so cross-validation
        # cannot form a meaningful fold for it.
        suspicious_idx = small_y[small_y == "Suspicious"].index[1:]
        keep_mask = ~small_y.index.isin(suspicious_idx)
        small_X = self.X.loc[keep_mask].reset_index(drop=True)
        small_y = small_y.loc[keep_mask].reset_index(drop=True)

        model = train_random_forest(
            small_X, small_y, n_estimators=50, max_depth=5,
            class_weight="balanced", random_state=42,
        )
        scores = run_cross_validation(model, small_X, small_y, random_state=42)
        self.assertIsNone(scores)

    def test_build_classification_records_shape(self):
        X_train, X_test, y_train, y_test, ref_train, ref_test = split_dataset(
            self.X, self.y, self.reference_df, test_size=0.2, random_state=42
        )
        model = train_random_forest(
            X_train, y_train, n_estimators=50, max_depth=5,
            class_weight="balanced", random_state=42,
        )
        results = evaluate_model(model, X_test, y_test)
        confidences = model.predict_proba(X_test).max(axis=1)
        records = build_classification_records(
            ref_test, y_test, results["y_pred"], confidences, MODEL_VERSION
        )
        self.assertEqual(len(records), len(X_test))
        for record in records:
            self.assertIn(record["actual_class"], CATEGORY_LABELS)
            self.assertIn(record["predicted_class"], CATEGORY_LABELS)
            self.assertTrue(0.0 <= record["prediction_confidence"] <= 1.0)
            self.assertEqual(record["model_version"], MODEL_VERSION)


class LiveClassificationResultsTests(unittest.TestCase):
    """Requires a real DATABASE_URL pointing at Neon PostgreSQL."""

    TEST_EVENT_ID = 999996

    def _cleanup(self):
        session = db_module.get_session()
        try:
            raw = session.query(Event).filter_by(
                event_id=self.TEST_EVENT_ID, log_name="UnitTest"
            ).first()
            if raw:
                processed_id = (
                    session.query(ProcessedEvent.id)
                    .filter_by(event_ref_id=raw.id).scalar()
                )
                if processed_id:
                    session.query(EventClassificationResult).filter_by(
                        processed_event_id=processed_id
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
            "level": "Warning",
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
            "level": "Warning",
            "log_name": "UnitTest",
            "computer_name": "UNIT-TEST-PC",
            "severity_value": 2,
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

        classification_record = {
            "processed_event_id": processed_id,
            "actual_class": "Suspicious",
            "predicted_class": "Suspicious",
            "prediction_confidence": 0.8123,
            "model_version": "unit-test-model",
        }

        inserted_first, updated_first = db_module.upsert_classification_results(
            [classification_record]
        )
        inserted_second, updated_second = db_module.upsert_classification_results(
            [classification_record]
        )

        self.assertEqual((inserted_first, updated_first), (1, 0))
        self.assertEqual((inserted_second, updated_second), (0, 1))

        session = db_module.get_session()
        try:
            stored = session.query(EventClassificationResult).filter_by(
                processed_event_id=processed_id, model_version="unit-test-model"
            ).one()
            self.assertEqual(stored.actual_class, "Suspicious")
            self.assertEqual(stored.predicted_class, "Suspicious")
            self.assertAlmostEqual(stored.prediction_confidence, 0.8123, places=4)
        finally:
            session.close()

        self._cleanup()


if __name__ == "__main__":
    unittest.main()
