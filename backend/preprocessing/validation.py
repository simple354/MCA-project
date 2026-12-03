"""
Validation and cleaning for raw events read from the events table.

Duplicate strategy
-------------------
This reuses the exact identity key already enforced by the Phase 1
database constraint (backend/database/models.py: uq_events_identity):
an event is identified by (event_id, timestamp, provider, computer_name).
The same event_id can legitimately appear many times (e.g. the same
Windows event type happening repeatedly), so event_id alone is never
treated as a duplicate signal - only the full combination is. Because
this constraint already prevents duplicates at insertion time, this
check will normally find zero duplicates; it is kept as a safety net in
case raw data ever reaches this pipeline through another path.

Level normalization
--------------------
Event levels are matched against the known vocabulary produced by the
collector (backend/collector/log_collector.py: LEVEL_NAMES) regardless
of whitespace or casing. Anything that does not match becomes "Unknown"
instead of being invented or left inconsistent.

Required fields
-----------------
event_id, timestamp, provider and log_name must be present for a record
to be usable at all. level always resolves to a value (falling back to
"Unknown"), so it does not need to be checked separately. computer_name
is optional metadata - a missing value is preserved as null rather than
invented or used to exclude the record.
"""

import pandas as pd

KNOWN_LEVELS = {"Information", "Warning", "Error", "Audit Success", "Audit Failure"}
REQUIRED_FIELDS = ["event_id", "timestamp", "provider", "log_name"]
DUPLICATE_KEY = ["event_id", "timestamp", "provider", "computer_name"]


def normalize_level(value):
    """Map a raw level value onto the known vocabulary, or 'Unknown'."""
    if pd.isna(value):
        return "Unknown"
    text = str(value).strip()
    for known in KNOWN_LEVELS:
        if text.lower() == known.lower():
            return known
    return "Unknown"


def validate_and_clean(df: pd.DataFrame):
    """
    Clean a raw events DataFrame and report what was found.

    Returns (valid_records, invalid_records, report):
      - valid_records: cleaned rows usable for feature generation
      - invalid_records: excluded rows, with an 'invalid_reason' column
        explaining why (never silently dropped)
      - report: a dict of counts for the data-quality summary
    """
    report = {"raw_records": len(df)}
    working = df.copy()

    # --- Text cleanup: trim whitespace, treat empty strings as missing ---
    for column in ("provider", "level", "log_name", "message", "computer_name"):
        if column in working.columns:
            working[column] = working[column].astype("string").str.strip()
            working[column] = working[column].replace("", pd.NA)

    # --- Event level normalization -----------------------------------
    if "level" in working.columns:
        working["level"] = working["level"].apply(normalize_level)

    # --- Missing values: report, then apply sensible handling ---------
    report["missing_computer_name"] = (
        int(working["computer_name"].isna().sum())
        if "computer_name" in working.columns else 0
    )
    report["missing_message"] = (
        int(working["message"].isna().sum())
        if "message" in working.columns else 0
    )
    if "message" in working.columns:
        # A missing message is not fatal - the event is still analysable -
        # so it gets an explicit placeholder instead of being dropped.
        working["message"] = working["message"].fillna("(no message available)")
    # computer_name is left as null when missing (optional field).

    # --- Timestamp normalization ---------------------------------------
    working["timestamp"] = pd.to_datetime(working["timestamp"], errors="coerce")

    # --- Duplicate detection (Phase 1 identity key) ---------------------
    duplicate_mask = working.duplicated(subset=DUPLICATE_KEY, keep="first")
    report["duplicate_records"] = int(duplicate_mask.sum())
    working = working.loc[~duplicate_mask].copy()

    # --- Required-field validation --------------------------------------
    missing_required_mask = working[REQUIRED_FIELDS].isna().any(axis=1)
    invalid_records = working.loc[missing_required_mask].copy()
    valid_records = working.loc[~missing_required_mask].copy()

    if not invalid_records.empty:
        invalid_records["invalid_reason"] = invalid_records.apply(
            lambda row: ", ".join(
                field for field in REQUIRED_FIELDS if pd.isna(row[field])
            ),
            axis=1,
        )

    if not valid_records.empty:
        valid_records["event_id"] = valid_records["event_id"].astype(int)

    report["invalid_records"] = len(invalid_records)
    report["valid_records"] = len(valid_records)
    report["missing_values_total"] = (
        report["missing_computer_name"] + report["missing_message"]
    )

    return valid_records, invalid_records, report
