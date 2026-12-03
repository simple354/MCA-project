"""
Data preparation for Phase 3 anomaly detection.

Loads processed event records (backend/database/models.py: ProcessedEvent,
built by Phase 2 - see backend/preprocessing/feature_engineering.py) and
turns them into a numeric feature matrix Isolation Forest can train on.

Which features are used, and why
-----------------------------------
ML_FEATURES reuses the exact feature set produced by Phase 2
(FEATURE_COLUMNS in feature_engineering.py) - it is not a separate,
possibly-drifting list:

    severity_value       Numeric encoding of the event level. Severity is
                          a direct, meaningful signal for how unusual an
                          event's outcome was.
    hour_of_day           Captures time-of-day patterns (e.g. activity at
                          unusual hours relative to normal usage).
    day_of_week            Captures weekly patterns.
    is_weekend              Cheap, explicit weekend/weekday signal that
                          complements day_of_week for a small forest.
    message_length         A simple numeric proxy for message content
                          without using the raw, unbounded text itself.
    event_frequency         How often this exact event type has occurred
                          so far - rare event types stand out.
    provider_frequency      How often this provider has logged so far -
                          rare providers stand out.

These are exactly the numeric/boolean columns Phase 2 already validated
and stored - not every column on ProcessedEvent is used. Deliberately
excluded, per the project's data-handling policy:

    - id / event_ref_id / event_id: primary/foreign keys and the raw
      Windows event type code are identifiers, not measurements - a
      model would just memorize IDs instead of learning a pattern.
    - timestamp: used only indirectly, through hour_of_day/day_of_week/
      is_weekend, which are meaningful numeric encodings of it. The raw
      timestamp itself is not a useful, comparable numeric feature.
    - provider / level / log_name / computer_name: raw text/categorical
      fields. severity_value and provider_frequency already capture the
      useful signal from level and provider in numeric form; adding the
      raw strings directly would require encoding not needed for this
      prototype.

Isolation Forest partitions data by repeatedly splitting on numeric
feature values, so it needs a purely numeric input matrix - this module's
job is producing exactly that from ProcessedEvent, while keeping the
original record identifiable for traceability.
"""

import pandas as pd

from database.db import get_session
from database.models import ProcessedEvent
from preprocessing.feature_engineering import FEATURE_COLUMNS as ML_FEATURES

# Columns kept alongside the feature matrix so a stored result (or a row
# in the basic analysis summary) can always be traced back to the
# original processed event and raw event fields. Never fed into the model.
REFERENCE_COLUMNS = [
    "id", "event_ref_id", "event_id", "provider", "level", "log_name",
    "timestamp",
]


def load_processed_events_df() -> pd.DataFrame:
    """Read every processed event currently stored in Neon into a DataFrame."""
    session = get_session()
    try:
        rows = session.query(ProcessedEvent).all()
        records = [
            {
                "id": row.id,
                "event_ref_id": row.event_ref_id,
                "event_id": row.event_id,
                "timestamp": row.timestamp,
                "provider": row.provider,
                "level": row.level,
                "log_name": row.log_name,
                "computer_name": row.computer_name,
                "severity_value": row.severity_value,
                "hour_of_day": row.hour_of_day,
                "day_of_week": row.day_of_week,
                "is_weekend": row.is_weekend,
                "message_length": row.message_length,
                "event_frequency": row.event_frequency,
                "provider_frequency": row.provider_frequency,
            }
            for row in rows
        ]
    finally:
        session.close()
    return pd.DataFrame(records)


def prepare_feature_matrix(df: pd.DataFrame):
    """
    Validate a processed-events DataFrame and split it into a numeric
    feature matrix plus an aligned reference table.

    Returns (X, reference_df):
      X: a numeric-only DataFrame (columns in ML_FEATURES order), one row
         per usable record - the direct input to Isolation Forest.
      reference_df: the same rows' id/event_ref_id/event_id/provider/
         level/log_name/timestamp, aligned by position with X (same
         reset index), used to store results and label the basic
         analysis. Never used as model input.

    This never modifies the original processed_events data - df is only
    read from, and the caller (backend/database/models.py: ProcessedEvent
    rows) is left untouched.

    Missing or non-numeric feature values are handled defensively: Phase
    2's NOT NULL columns mean this should not normally happen, but any
    affected rows are dropped (and counted) rather than passed to the
    model, since Isolation Forest requires a fully numeric matrix.
    """
    if df.empty:
        return df[ML_FEATURES].copy(), df[REFERENCE_COLUMNS].copy()

    working = df.copy()

    missing_mask = working[ML_FEATURES].isna().any(axis=1)
    missing_count = int(missing_mask.sum())
    if missing_count:
        print(f"Skipping {missing_count} record(s) with missing feature values.")
    working = working.loc[~missing_mask].reset_index(drop=True)

    X = working[ML_FEATURES].copy()
    X["is_weekend"] = X["is_weekend"].astype(int)
    X = X.apply(pd.to_numeric, errors="coerce")

    invalid_mask = X.isna().any(axis=1)
    invalid_count = int(invalid_mask.sum())
    if invalid_count:
        print(f"Skipping {invalid_count} record(s) with non-numeric feature values.")
    X = X.loc[~invalid_mask].reset_index(drop=True)

    reference_df = working.loc[~invalid_mask, REFERENCE_COLUMNS].reset_index(drop=True)

    return X, reference_df
