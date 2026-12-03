"""
Cleans raw collected events before they are stored in the database.

Cleaning steps (same logic as the original collection prototype):
  1. Remove exact duplicate rows.
  2. Drop rows missing a required field.
  3. Standardize the timestamp format.
"""

import pandas as pd

REQUIRED_FIELDS = ["event_id", "timestamp", "provider", "level", "log_name"]
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def clean_events(df: pd.DataFrame) -> pd.DataFrame:
    """Return a cleaned copy of a raw events DataFrame."""
    df = df.drop_duplicates()

    df = df.dropna(subset=REQUIRED_FIELDS)
    df["event_id"] = df["event_id"].astype(int)
    df["message"] = df["message"].fillna("(no message available)")

    df["timestamp"] = pd.to_datetime(
        df["timestamp"], format=TIMESTAMP_FORMAT, errors="coerce"
    )
    df = df.dropna(subset=["timestamp"])

    return df
