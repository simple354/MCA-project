"""
event_classifier.py
Phase 4 - Supervised Event Classification using Random Forest

Trains a Random Forest classifier (scikit-learn:
sklearn.ensemble.RandomForestClassifier) to predict a rule-based severity
category for each processed event, evaluates it on a held-out test split,
and stores the test-set predictions in event_classification_results.

Classification target and features
---------------------------------------
The target label is defined in backend/ml/label_strategy.py: a
deterministic, rule-based grouping of severity_value into
Normal / Suspicious / Critical - see that module for the full rationale,
including why this is not a claim of verified malicious activity.

RF_FEATURES reuses backend/ml/data_preparation.py's ML_FEATURES (the same
Phase 2 feature set Isolation Forest uses), MINUS severity_value:
severity_value is the field the target label is directly derived from,
so including it as an input feature would leak the answer into the model
instead of testing whether the other event characteristics
(hour_of_day, day_of_week, is_weekend, message_length, event_frequency,
provider_frequency) predict it. This classifier also never uses Phase
3's Isolation Forest output as a feature or label, keeping it
independent of that unsupervised model (see label_strategy.py).

Small-dataset honesty
--------------------------
This is an academic prototype dataset, not a large real-world corpus.
Accuracy/precision/recall/F1 reported here describe how well the model
reproduces the rule-based label on THIS dataset's held-out test split -
they are not a claim of real-world cybersecurity detection accuracy, and
should not be read as one. Dataset size and class counts are always
printed alongside the metrics so the numbers can be judged in context.

Workflow (no data leakage)
-------------------------------
Labelled dataset -> feature selection -> train/test split (stratified
where class counts allow, fixed random_state) -> Random Forest training
on the TRAINING split only -> evaluation on the untouched TEST split ->
feature importance -> only the test-set predictions (with their actual
label for comparison) are stored in Neon. Training and evaluation never
share records.

Run from the backend/ directory:
    python -m ml.event_classifier
"""

import os
import sys

import joblib
import pandas as pd
from sklearn.base import clone
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score, classification_report, confusion_matrix,
    precision_recall_fscore_support,
)
from sklearn.model_selection import StratifiedKFold, cross_val_score, train_test_split

from config import Config
from database.db import init_db, test_connection, upsert_classification_results
from ml.data_preparation import ML_FEATURES, load_processed_events_df
from ml.label_strategy import CATEGORY_LABELS, assign_category

MODEL_VERSION = "random_forest_v1"

RF_FEATURES = [column for column in ML_FEATURES if column != "severity_value"]

REFERENCE_COLUMNS = [
    "id", "event_ref_id", "event_id", "provider", "level", "log_name",
    "timestamp", "category",
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))  # backend/ml/
MODELS_DIR = os.path.join(BASE_DIR, "models")


def prepare_classification_dataset(labelled_df: pd.DataFrame):
    """
    Validate a labelled DataFrame (backend/ml/label_strategy.py:
    assign_category output) and split it into RF_FEATURES/target/
    reference tables, aligned by position.

    Missing or non-numeric feature values are handled defensively (see
    backend/ml/data_preparation.py:prepare_feature_matrix for the same
    approach) - affected rows are dropped and counted rather than passed
    to the model.
    """
    working = labelled_df.copy()

    missing_mask = working[RF_FEATURES].isna().any(axis=1)
    missing_count = int(missing_mask.sum())
    if missing_count:
        print(f"Skipping {missing_count} record(s) with missing feature values.")
    working = working.loc[~missing_mask].reset_index(drop=True)

    X = working[RF_FEATURES].copy()
    X["is_weekend"] = X["is_weekend"].astype(int)
    X = X.apply(pd.to_numeric, errors="coerce")

    invalid_mask = X.isna().any(axis=1)
    invalid_count = int(invalid_mask.sum())
    if invalid_count:
        print(f"Skipping {invalid_count} record(s) with non-numeric feature values.")
    X = X.loc[~invalid_mask].reset_index(drop=True)

    y = working.loc[~invalid_mask, "category"].reset_index(drop=True)
    reference_df = working.loc[~invalid_mask, REFERENCE_COLUMNS].reset_index(drop=True)

    return X, y, reference_df


def print_class_distribution(y):
    """Report total samples, samples per class, and class percentages."""
    total = len(y)
    print(f"Total labelled samples: {total}")
    counts = y.value_counts()
    for category in CATEGORY_LABELS:
        count = int(counts.get(category, 0))
        pct = (count / total * 100) if total else 0.0
        print(f"  {category}: {count} ({pct:.1f}%)")
    return counts


def split_dataset(X, y, reference_df, test_size, random_state):
    """
    Split into train/test, stratified by class when every class has at
    least 2 samples (the minimum needed for stratification to be
    meaningful); otherwise falls back to a plain random split with a
    printed warning, rather than failing outright.
    """
    counts = y.value_counts()
    if counts.min() >= 2:
        return train_test_split(
            X, y, reference_df, test_size=test_size, random_state=random_state,
            stratify=y,
        )
    print(
        "Warning: at least one class has fewer than 2 samples - splitting "
        "without stratification."
    )
    return train_test_split(
        X, y, reference_df, test_size=test_size, random_state=random_state,
    )


def train_random_forest(X_train, y_train, n_estimators, max_depth, class_weight, random_state):
    """Fit a Random Forest classifier on the training split only."""
    model = RandomForestClassifier(
        n_estimators=n_estimators,
        max_depth=max_depth,
        class_weight=class_weight,
        random_state=random_state,
    )
    model.fit(X_train, y_train)
    return model


def evaluate_model(model, X_test, y_test):
    """
    Evaluate a trained model on its held-out test split.

    Uses macro averaging for precision/recall/F1, appropriate for this
    multiclass (3-category) target where every class matters equally,
    rather than being dominated by the largest class.
    """
    y_pred = model.predict(X_test)
    accuracy = accuracy_score(y_test, y_pred)
    precision, recall, f1, _ = precision_recall_fscore_support(
        y_test, y_pred, average="macro", zero_division=0, labels=CATEGORY_LABELS,
    )
    report = classification_report(
        y_test, y_pred, labels=CATEGORY_LABELS, zero_division=0,
    )
    matrix = confusion_matrix(y_test, y_pred, labels=CATEGORY_LABELS)
    return {
        "accuracy": accuracy,
        "precision_macro": precision,
        "recall_macro": recall,
        "f1_macro": f1,
        "report": report,
        "confusion_matrix": matrix,
        "y_pred": y_pred,
    }


def run_cross_validation(model, X, y, random_state):
    """
    Report a separate cross-validation accuracy, distinct from the single
    train/test split evaluation above.

    Uses stratified k-fold with as many folds as the smallest class can
    support, up to 5. If the smallest class has fewer than 5 samples,
    cross-validation is skipped and the reason is explained rather than
    forcing a fold count the data cannot meaningfully support.
    """
    min_class_count = int(y.value_counts().min())
    if min_class_count < 5:
        print(
            "Cross-validation skipped: the smallest class has only "
            f"{min_class_count} sample(s), too few for a meaningful "
            "stratified k-fold split on this dataset."
        )
        return None

    cv_folds = min(5, min_class_count)
    splitter = StratifiedKFold(n_splits=cv_folds, shuffle=True, random_state=random_state)
    scores = cross_val_score(clone(model), X, y, cv=splitter, scoring="accuracy")
    return scores


def get_feature_importance(model, feature_names):
    """Return (feature, importance) pairs from the trained model, sorted descending."""
    importances = model.feature_importances_
    return sorted(zip(feature_names, importances), key=lambda pair: pair[1], reverse=True)


def build_classification_records(reference_test_df, y_test, y_pred, confidences, model_version):
    """Turn test-set predictions into event_classification_results-shaped dicts."""
    records = []
    for processed_event_id, actual, predicted, confidence in zip(
        reference_test_df["id"], y_test, y_pred, confidences
    ):
        records.append({
            "processed_event_id": int(processed_event_id),
            "actual_class": str(actual),
            "predicted_class": str(predicted),
            "prediction_confidence": float(confidence),
            "model_version": model_version,
        })
    return records


def save_model(model, model_version=MODEL_VERSION):
    """
    Persist the trained model (fit on the training split) as a local
    artifact for inspection/reuse, the same way Phase 3 does in
    backend/ml/anomaly_detector.py. Only ever writes a model this process
    just trained itself.
    """
    os.makedirs(MODELS_DIR, exist_ok=True)
    path = os.path.join(MODELS_DIR, f"{model_version}.joblib")
    joblib.dump(model, path)
    return path


def main():
    print("Starting event classification...")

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
    print(f"Processed records available: {len(df)}")

    if df.empty:
        print("No processed events found. Run preprocessing (Phase 2) first.")
        sys.exit(0)

    labelled_df, excluded_count = assign_category(df)
    if excluded_count:
        print(
            f"Excluded {excluded_count} record(s) with Unknown severity "
            "(no reliable category - see backend/ml/label_strategy.py)."
        )

    X, y, reference_df = prepare_classification_dataset(labelled_df)

    print("Features used:")
    for column in RF_FEATURES:
        print(f"  - {column}")
    print(
        "Note: severity_value is deliberately excluded - it is the source "
        "of the category label itself (see backend/ml/label_strategy.py)."
    )

    print("\nClass distribution:")
    counts = print_class_distribution(y)

    if len(y) < 10 or (counts > 0).sum() < 2:
        print(
            "\nInsufficient labelled data to train Random Forest responsibly "
            "(need at least 10 samples across at least 2 classes). "
            "Dataset preparation and labelling are complete; classification "
            "training was not attempted rather than fabricating results."
        )
        sys.exit(0)

    random_state = Config.MODEL_RANDOM_STATE
    test_size = 0.2

    X_train, X_test, y_train, y_test, ref_train, ref_test = split_dataset(
        X, y, reference_df, test_size, random_state
    )
    print(
        f"\nTrain/test split: {len(X_train)} training, {len(X_test)} testing "
        f"(test_size={test_size}, random_state={random_state})"
    )

    n_estimators = Config.RF_ESTIMATORS
    max_depth = Config.RF_MAX_DEPTH
    class_weight = Config.RF_CLASS_WEIGHT

    print(
        f"Training Random Forest "
        f"(n_estimators={n_estimators}, max_depth={max_depth}, "
        f"class_weight={class_weight}, random_state={random_state})..."
    )
    model = train_random_forest(
        X_train, y_train, n_estimators, max_depth, class_weight, random_state
    )

    model_path = save_model(model)
    print(f"Model artifact saved: {model_path}")

    print("\nEvaluation on held-out test split:")
    results = evaluate_model(model, X_test, y_test)
    print(f"Accuracy:  {results['accuracy']:.4f}")
    print(f"Precision (macro): {results['precision_macro']:.4f}")
    print(f"Recall (macro):    {results['recall_macro']:.4f}")
    print(f"F1-score (macro):  {results['f1_macro']:.4f}")
    print("\nClassification report:")
    print(results["report"])
    print("Confusion matrix (rows=actual, columns=predicted, order="
          f"{CATEGORY_LABELS}):")
    print(results["confusion_matrix"])
    print(
        "\nNote: these metrics describe how well the model reproduces the "
        "rule-based category (see backend/ml/label_strategy.py) on this "
        f"dataset's {len(X_test)}-record held-out test split. They are not "
        "a measure of real-world cybersecurity detection accuracy."
    )

    print("\nCross-validation (separate from the test-split result above):")
    cv_scores = run_cross_validation(model, X, y, random_state)
    if cv_scores is not None:
        print(
            f"Cross-validation accuracy: {cv_scores.mean():.4f} "
            f"(+/- {cv_scores.std():.4f}) across {len(cv_scores)} folds"
        )

    print("\nFeature importance:")
    print(f"{'Feature':<20}Importance")
    for feature, importance in get_feature_importance(model, RF_FEATURES):
        print(f"{feature:<20}{importance:.4f}")

    confidences = model.predict_proba(X_test).max(axis=1)
    print(
        "\nNote: prediction_confidence is the model's own estimated "
        "probability for its predicted class (predict_proba) - a model "
        "estimate, not a calibrated real-world probability."
    )

    records = build_classification_records(
        ref_test, y_test, results["y_pred"], confidences, MODEL_VERSION
    )
    try:
        inserted, updated = upsert_classification_results(records)
    except Exception as err:
        print(f"[ERROR] Could not store classification results: {err}")
        sys.exit(1)

    print(
        f"\nResults stored: {inserted + updated} "
        f"(new: {inserted}, updated: {updated}) - test-set predictions only."
    )
    print("Event classification completed.")


if __name__ == "__main__":
    main()
