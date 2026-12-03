"""
preprocessor.py
Phase 2 - Event Log Preprocessing and Feature Engineering

Reads every raw event currently stored in Neon PostgreSQL (the `events`
table populated by backend/collector/log_collector.py), validates and
cleans it, generates a small set of explainable features, and stores the
result in the `processed_events` table.

The original events table is never modified or deleted from - processed
data is always derived from it, so the raw records stay available for
debugging, comparison, future reprocessing and project demonstration.

Run from the backend/ directory:
    python -m preprocessing.preprocessor
"""

import os
import sys

import pandas as pd

from database.db import get_session, init_db, test_connection, upsert_processed_events
from database.models import Event
from preprocessing.feature_engineering import FEATURE_COLUMNS, generate_features
from preprocessing.validation import validate_and_clean

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # backend/
PROCESSED_DIR = os.path.join(BASE_DIR, "..", "data", "processed")
EXCLUDED_FILE = os.path.join(PROCESSED_DIR, "excluded_events.csv")


def load_raw_events() -> pd.DataFrame:
    """Read every raw event currently stored in Neon into a DataFrame."""
    session = get_session()
    try:
        rows = session.query(Event).all()
        records = [
            {
                "event_ref_id": row.id,
                "event_id": row.event_id,
                "timestamp": row.timestamp,
                "provider": row.provider,
                "level": row.level,
                "message": row.message,
                "log_name": row.log_name,
                "computer_name": row.computer_name,
            }
            for row in rows
        ]
    finally:
        session.close()
    return pd.DataFrame(records)


def main():
    print("Starting preprocessing...")

    connected, message = test_connection()
    if not connected:
        print("Database connection: FAILED")
        print(message)
        sys.exit(1)

    ready, message = init_db()
    if not ready:
        print(f"[ERROR] {message}")
        sys.exit(1)

    df = load_raw_events()
    print(f"Raw events: {len(df)}")

    if df.empty:
        print("No raw events found in the database. Nothing to process.")
        sys.exit(0)

    valid_df, invalid_df, report = validate_and_clean(df)

    print(f"Duplicates handled: {report['duplicate_records']}")
    print(f"Records with missing values: {report['missing_values_total']}")
    print(f"Invalid records excluded: {report['invalid_records']}")

    if not invalid_df.empty:
        os.makedirs(PROCESSED_DIR, exist_ok=True)
        invalid_df.to_csv(EXCLUDED_FILE, index=False, encoding="utf-8-sig")
        print(f"Excluded records saved to: {EXCLUDED_FILE}")

    if valid_df.empty:
        print("No valid records remained after cleaning. Nothing to store.")
        sys.exit(0)

    featured_df = generate_features(valid_df)
    print(f"Processed events: {len(featured_df)}")

    print("Features generated:")
    for column in FEATURE_COLUMNS:
        print(f"  - {column}")

    # featured_df still carries the raw "message" text (only needed above to
    # compute message_length) - ProcessedEvent has no message column, so it
    # must be dropped before insert or SQLAlchemy rejects the extra key.
    processed_columns = [
        "event_ref_id", "event_id", "timestamp", "provider", "level",
        "log_name", "computer_name",
    ] + FEATURE_COLUMNS
    records = featured_df[processed_columns].to_dict("records")
    try:
        inserted, updated = upsert_processed_events(records)
    except Exception as err:
        print(f"[ERROR] Could not store processed events: {err}")
        sys.exit(1)

    print(
        f"Processed records stored: {inserted + updated} "
        f"(new: {inserted}, updated: {updated})"
    )
    print("Preprocessing completed successfully.")


if __name__ == "__main__":
    main()
