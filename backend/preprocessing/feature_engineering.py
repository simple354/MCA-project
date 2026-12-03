"""
Feature engineering for cleaned event records.

Turns cleaned event fields into a small set of simple, explainable
features that Isolation Forest and Random Forest can use in a later
phase. Only features that can be reliably calculated from the fields
actually collected (see backend/database/models.py: Event) are included.

Severity mapping
------------------
The classic Windows Event Log API used by the collector
(backend/collector/log_collector.py: LEVEL_NAMES) can only ever produce
Information, Warning, Error, Audit Success or Audit Failure - there is
no "Critical" level in this API, so it is not included here. Any value
that does not match a known level has already been normalized to
"Unknown" by backend/preprocessing/validation.py.

    Information    -> 1  (normal operation)
    Audit Success  -> 1  (successful, expected activity)
    Warning        -> 2  (needs attention, not yet a failure)
    Error          -> 3  (a failure occurred)
    Audit Failure  -> 3  (a failed/denied action)
    Unknown        -> 0  (level could not be determined)

Frequency features and data leakage
-------------------------------------
event_frequency and provider_frequency are cumulative counts computed in
timestamp order: each row only counts occurrences up to and including
itself. This means a record's features never depend on events that had
not happened yet, which keeps later model training/evaluation realistic.
"""

import pandas as pd

SEVERITY_MAP = {
    "Information": 1,
    "Audit Success": 1,
    "Warning": 2,
    "Error": 3,
    "Audit Failure": 3,
    "Unknown": 0,
}
DEFAULT_SEVERITY = 0

# Printed/used in this exact order.
FEATURE_COLUMNS = [
    "severity_value",
    "hour_of_day",
    "day_of_week",
    "is_weekend",
    "message_length",
    "event_frequency",
    "provider_frequency",
]


def add_severity_value(df: pd.DataFrame) -> pd.DataFrame:
    df["severity_value"] = (
        df["level"].map(SEVERITY_MAP).fillna(DEFAULT_SEVERITY).astype(int)
    )
    return df


def add_time_features(df: pd.DataFrame) -> pd.DataFrame:
    df["hour_of_day"] = df["timestamp"].dt.hour
    df["day_of_week"] = df["timestamp"].dt.dayofweek  # 0 = Monday ... 6 = Sunday
    df["is_weekend"] = df["day_of_week"].isin([5, 6])
    return df


def add_message_length(df: pd.DataFrame) -> pd.DataFrame:
    df["message_length"] = df["message"].fillna("").str.len()
    return df


def add_frequency_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add cumulative, timestamp-ordered occurrence counts (see module docstring)."""
    df = df.sort_values("timestamp").reset_index(drop=True)
    df["event_frequency"] = df.groupby("event_id").cumcount() + 1
    df["provider_frequency"] = df.groupby("provider").cumcount() + 1
    return df


def generate_features(df: pd.DataFrame) -> pd.DataFrame:
    """Apply all feature engineering steps and return the enriched DataFrame."""
    df = df.copy()
    df = add_severity_value(df)
    df = add_frequency_features(df)  # sorts by timestamp first
    df = add_time_features(df)
    df = add_message_length(df)
    return df
