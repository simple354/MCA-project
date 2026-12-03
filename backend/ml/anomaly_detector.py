"""
anomaly_detector.py
Phase 3 - Machine Learning Anomaly Detection using Isolation Forest

Trains an Isolation Forest (scikit-learn: sklearn.ensemble.IsolationForest)
on the numeric features produced by Phase 2 (see
backend/ml/data_preparation.py for which features and why), scores every
processed event, and stores the result in the event_anomaly_results table
alongside the events already sitting in processed_events.

What Isolation Forest does and how to read its output
---------------------------------------------------------
Isolation Forest is an unsupervised algorithm: it is never told which
events are "normal" or "anomalous". It builds a forest of random
partition trees and observes how many splits it takes to isolate each
record - records that separate from the rest of the data quickly (few
splits) are considered more unusual.

Two values are produced per event:
  - is_anomaly: a boolean convenience flag, True when the model's raw
    prediction is -1 (scikit-learn's convention: 1 = normal, -1 =
    anomalous).
  - anomaly_score: the model's raw decision_function() output. Lower
    (more negative) values mean the record was easier for the model to
    isolate, i.e. more unusual relative to the rest of the dataset it
    was trained on.

IMPORTANT - what an anomaly flag does NOT mean: it means the event's
combination of severity, timing and frequency features was statistically
unusual compared to the rest of this dataset. It is not evidence of
malicious activity, a virus, an attack, or a security breach, and no
part of this module or its output should be described that way. A human
reviewer deciding what an anomalous event actually represents is outside
the scope of this phase.

Unsupervised model, no accuracy metrics
-------------------------------------------
This project has no labelled ("this event actually was/was not
anomalous") dataset, so supervised metrics such as accuracy, precision,
recall or F1-score cannot be honestly computed and are not reported here.
Only unsupervised, descriptive statistics are printed (counts, anomaly
percentage, score distribution) - see print_validation_summary().

Reproducibility and data leakage
-------------------------------------
A fixed random_state (see backend/config.py: Config.MODEL_RANDOM_STATE)
makes training and predictions reproducible between runs. The feature
set already avoids look-ahead leakage - event_frequency and
provider_frequency are cumulative-to-date counts computed in Phase 2
(see feature_engineering.py), so no feature depends on data that had not
happened yet at the time of that event.

Run from the backend/ directory:
    python -m ml.anomaly_detector
"""

import os
import sys

import joblib
from sklearn.ensemble import IsolationForest

from config import Config
from database.db import init_db, test_connection, upsert_anomaly_results
from ml.data_preparation import ML_FEATURES, load_processed_events_df, prepare_feature_matrix

MODEL_VERSION = "isolation_forest_v1"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))  # backend/ml/
MODELS_DIR = os.path.join(BASE_DIR, "models")


def train_isolation_forest(X, n_estimators, contamination, random_state):
    """Fit an Isolation Forest on the prepared feature matrix."""
    model = IsolationForest(
        n_estimators=n_estimators,
        contamination=contamination,
        random_state=random_state,
    )
    model.fit(X)
    return model


def generate_anomaly_output(model, X):
    """
    Score every row in X with a trained model.

    Returns (is_anomaly, anomaly_scores): a boolean array and a float
    array, both aligned by position with X's rows.
    """
    raw_predictions = model.predict(X)  # 1 = normal, -1 = anomalous
    is_anomaly = raw_predictions == -1
    anomaly_scores = model.decision_function(X)
    return is_anomaly, anomaly_scores


def build_anomaly_records(reference_df, is_anomaly, anomaly_scores, model_version):
    """Turn model output into event_anomaly_results-shaped dicts."""
    records = []
    for processed_event_id, anomaly_flag, score in zip(
        reference_df["id"], is_anomaly, anomaly_scores
    ):
        records.append({
            "processed_event_id": int(processed_event_id),
            "is_anomaly": bool(anomaly_flag),
            "anomaly_score": float(score),
            "model_version": model_version,
        })
    return records


def save_model(model, model_version=MODEL_VERSION):
    """
    Persist the trained model as a local artifact for inspection/reuse.

    Uses joblib, the standard, scikit-learn-recommended way to persist a
    fitted estimator. This only ever writes a model this process just
    trained itself - nothing in this project loads a model file from an
    untrusted or external source.
    """
    os.makedirs(MODELS_DIR, exist_ok=True)
    path = os.path.join(MODELS_DIR, f"{model_version}.joblib")
    joblib.dump(model, path)
    return path


def print_validation_summary(total, is_anomaly, anomaly_scores):
    """
    Print unsupervised validation statistics.

    No labelled dataset exists for this project, so supervised metrics
    (accuracy/precision/recall/F1) are not appropriate here and are
    deliberately not computed - see the module docstring.
    """
    normal_count = int((~is_anomaly).sum())
    anomaly_count = int(is_anomaly.sum())
    anomaly_pct = (anomaly_count / total * 100) if total else 0.0

    print(f"Total analysed: {total}")
    print(f"Normal events: {normal_count}")
    print(f"Anomalies detected: {anomaly_count} ({anomaly_pct:.1f}%)")
    print(
        "Anomaly score distribution: "
        f"min={anomaly_scores.min():.4f}, max={anomaly_scores.max():.4f}, "
        f"mean={anomaly_scores.mean():.4f}"
    )
    print(
        "\nNote: Isolation Forest is unsupervised - these statistics describe "
        "how the model partitioned this dataset, not a verified accuracy. "
        "This project has no labelled anomaly dataset, so conventional "
        "supervised metrics (accuracy/precision/recall/F1-score) are not "
        "appropriate at this stage and are not reported."
    )


def summarize_anomalies(reference_df, is_anomaly, anomaly_scores):
    """
    Print a basic descriptive summary of the flagged records.

    Only calculates statistics directly supported by the data itself
    (counts/breakdowns). Never characterizes a flagged event as
    malicious - an anomaly means the pattern was statistically unusual
    to the model, nothing more.
    """
    labelled = reference_df.copy()
    labelled["is_anomaly"] = is_anomaly
    labelled["anomaly_score"] = anomaly_scores
    anomalies = labelled[labelled["is_anomaly"]]

    print("\nBasic anomaly analysis")
    print("-" * 40)

    if anomalies.empty:
        print("No anomalies were detected in this run.")
        return

    print("By event level:")
    for level, count in anomalies["level"].value_counts().items():
        print(f"  {level}: {count}")

    print("By log name:")
    for log_name, count in anomalies["log_name"].value_counts().items():
        print(f"  {log_name}: {count}")

    print("Most common providers among anomalies:")
    for provider, count in anomalies["provider"].value_counts().head(5).items():
        print(f"  {provider}: {count}")

    print(
        "Anomaly score range: "
        f"{anomalies['anomaly_score'].min():.4f} to "
        f"{anomalies['anomaly_score'].max():.4f}"
    )


def main():
    print("Starting anomaly detection...")

    connected, message = test_connection()
    if not connected:
        print("Database connection: FAILED")
        print(message)
        sys.exit(1)

    ready, message = init_db()
    if not ready:
        print(f"[ERROR] {message}")
        sys.exit(1)

    print("Loading processed events...")
    df = load_processed_events_df()
    print(f"Records available: {len(df)}")

    if df.empty:
        print("No processed events found. Run preprocessing (Phase 2) first.")
        sys.exit(0)

    X, reference_df = prepare_feature_matrix(df)

    print("Features used:")
    for column in ML_FEATURES:
        print(f"  - {column}")

    if len(X) < 2:
        print("Not enough valid records to train a model (need at least 2).")
        sys.exit(0)

    contamination = Config.MODEL_CONTAMINATION
    n_estimators = Config.MODEL_ESTIMATORS
    random_state = Config.MODEL_RANDOM_STATE

    print(
        f"Training Isolation Forest "
        f"(n_estimators={n_estimators}, contamination={contamination}, "
        f"random_state={random_state})..."
    )
    model = train_isolation_forest(X, n_estimators, contamination, random_state)
    is_anomaly, anomaly_scores = generate_anomaly_output(model, X)

    model_path = save_model(model)
    print(f"Model artifact saved: {model_path}")

    records = build_anomaly_records(reference_df, is_anomaly, anomaly_scores, MODEL_VERSION)
    try:
        inserted, updated = upsert_anomaly_results(records)
    except Exception as err:
        print(f"[ERROR] Could not store anomaly results: {err}")
        sys.exit(1)

    print("\nAnomaly detection completed.")
    print_validation_summary(len(X), is_anomaly, anomaly_scores)
    print(
        f"\nResults stored: {inserted + updated} "
        f"(new: {inserted}, updated: {updated})"
    )

    summarize_anomalies(reference_df, is_anomaly, anomaly_scores)


if __name__ == "__main__":
    main()
