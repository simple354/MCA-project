"""
log_collector.py
Phase 1 - Windows Event Log Collection + Neon PostgreSQL Storage
Phase 2 - Checkpoint tracking (resume from last-seen position per channel)
Project: Intelligent Systems for Event Log Generation and Reporting

What it does:
  1. Reads recent events from the Windows System and Application logs
     using the Windows Event Log API (through pywin32), resuming from
     each channel's last successfully processed position (see
     "Checkpoint tracking" below) instead of always re-reading the
     newest MAX_EVENTS_PER_LOG events from scratch.
  2. Extracts: event_id, timestamp, provider, level, message, log_name,
     computer_name.
  3. Saves the raw events to data/raw/events.csv.
  4. Cleans the data and saves data/processed/cleaned_events.csv.
  5. Stores the cleaned events in the Neon PostgreSQL database.
  6. Only after that insert succeeds, advances the on-disk checkpoint -
     see "Checkpoint tracking" below for why that ordering matters.

Checkpoint tracking
----------------------
Windows assigns every event in a given log channel a RecordNumber that
increases monotonically and is never reused or shared between channels
- this is used as the checkpoint position, rather than the event
timestamp, since timestamps only have one-second resolution and are not
guaranteed unique (the existing uq_events_identity database constraint
already has to account for this - see backend/database/models.py).

The checkpoint is a small local JSON file, backend/collector/checkpoint.json,
mapping each monitored channel to the last-seen RecordNumber, e.g.
{"System": 123456, "Application": 98765}. This is deliberately NOT a
database table: it is per-machine operational state, not application
data, so keeping it as a local file avoids any change to the existing
Neon schema.

Reading backwards (EVENTLOG_BACKWARDS_READ, unchanged from Phase 1)
means the newest record comes first, so once a record at or before the
saved checkpoint is reached, every remaining record in that channel is
already stored - it is safe to stop reading early instead of always
reading MAX_EVENTS_PER_LOG.

Log clearing / rollover safety: if the newest record read is numbered
LOWER than the saved checkpoint, that channel's record numbers must
have reset (the log was cleared, or - in principle - wrapped around
after an extremely long time). Rather than silently skipping every new
event (they would otherwise all look "older" than the stale
checkpoint), this is detected and reported, and that channel is read
fresh for this one cycle, exactly as if it had no checkpoint at all.

The checkpoint is only written to disk by save_checkpoint(), called
from main() AFTER backend/database/db.py:insert_events() has returned
successfully - never earlier. If the database insert fails, or the
process crashes before that point, the checkpoint file is left
unchanged, so the next run re-reads the same events rather than ever
silently skipping ones that were never actually persisted. The existing
uq_events_identity database constraint remains the final safety net
against any duplicate rows this re-reading could otherwise cause.

Run from the backend/ directory:
    python -m collector.log_collector
"""

import json
import os
import sys

import pandas as pd
import pywintypes          # error type raised by pywin32
import win32evtlog         # Windows Event Log API
import win32evtlogutil     # helper to build the readable message text

from database.db import init_db, insert_events, test_connection
from preprocessing.clean_events import clean_events

# ---------------------------------------------------------------
# Settings
# ---------------------------------------------------------------
LOG_NAMES = ["System", "Application"]   # logs collected by default
MAX_EVENTS_PER_LOG = 100                # newest N events from each log (upper bound per cycle)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # backend/
COLLECTOR_DIR = os.path.dirname(os.path.abspath(__file__))              # backend/collector/
RAW_DIR = os.path.join(BASE_DIR, "..", "data", "raw")
PROCESSED_DIR = os.path.join(BASE_DIR, "..", "data", "processed")
RAW_FILE = os.path.join(RAW_DIR, "events.csv")
PROCESSED_FILE = os.path.join(PROCESSED_DIR, "cleaned_events.csv")
CHECKPOINT_FILE = os.path.join(COLLECTOR_DIR, "checkpoint.json")

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

# The classic Event Log API stores the level as a number.
# This dictionary converts the number into a readable word.
LEVEL_NAMES = {
    win32evtlog.EVENTLOG_ERROR_TYPE: "Error",
    win32evtlog.EVENTLOG_WARNING_TYPE: "Warning",
    win32evtlog.EVENTLOG_INFORMATION_TYPE: "Information",
    win32evtlog.EVENTLOG_AUDIT_SUCCESS: "Audit Success",
    win32evtlog.EVENTLOG_AUDIT_FAILURE: "Audit Failure",
}


def load_checkpoint():
    """
    Load the last-seen Windows Event Log RecordNumber for each channel.

    Returns a dict {log_name: last_seen_record_number}. A missing or
    unreadable checkpoint file is treated as "no checkpoint yet" (an
    empty dict) rather than an error - every channel then falls back to
    the original Phase 1 behavior of reading the newest
    MAX_EVENTS_PER_LOG events with no lower bound, so a bad checkpoint
    file can never cause events to be silently skipped.
    """
    if not os.path.exists(CHECKPOINT_FILE):
        return {}
    try:
        with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(log_name): int(record_number) for log_name, record_number in data.items()}
    except Exception as err:
        print(
            f"[WARN] Could not read checkpoint file ({err}); "
            "collecting without a checkpoint this cycle."
        )
        return {}


def save_checkpoint(checkpoints):
    """
    Persist the last-seen RecordNumber for each channel.

    Only ever called from main() after insert_events() has returned
    successfully - see the module docstring for why that ordering
    matters. A failure to write the file is reported but does not stop
    the collector; the next run simply re-reads from the previous
    checkpoint (or from scratch) rather than silently losing position.
    """
    try:
        os.makedirs(COLLECTOR_DIR, exist_ok=True)
        with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(checkpoints, f, indent=2, sort_keys=True)
    except Exception as err:
        print(f"[WARN] Could not save checkpoint file: {err}")


def get_message(record, log_name):
    """Return the readable message text of one event record."""
    try:
        message = win32evtlogutil.SafeFormatMessage(record, log_name)
    except Exception:
        message = ""

    if not message and record.StringInserts:
        message = " ".join(record.StringInserts)
    if not message:
        message = "(no message available)"

    # Remove line breaks and extra spaces so each event fits in one CSV row
    return " ".join(message.split())


def extract_fields(record, log_name):
    """Pick the useful fields from one event record."""
    return {
        "event_id": record.EventID & 0xFFFF,   # keep only the real ID part
        "timestamp": record.TimeGenerated.strftime(TIMESTAMP_FORMAT),
        "provider": record.SourceName,
        "level": LEVEL_NAMES.get(record.EventType, "Unknown"),
        "message": get_message(record, log_name),
        "log_name": log_name,
        "computer_name": getattr(record, "ComputerName", None) or "Unknown",
    }


def _process_batch(records, log_name, max_events, min_record_number, events, newest_record_number):
    """
    Process one batch of event records (as returned by a single call to
    win32evtlog.ReadEventLog, newest-first), appending usable ones to
    the running `events` list in place.

    This is the pure decision logic behind checkpointing, deliberately
    factored out from the real Windows I/O in _read_log_from_position()
    so it can be unit-tested directly with constructed fake records
    (see tests/test_checkpoint.py), the same way extract_fields()
    already is in tests/test_collector.py.

    Returns (effective_min_record_number, newest_record_number, stop):
      effective_min_record_number: unchanged, unless the newest record
        in this batch is numbered LOWER than the given checkpoint -
        meaning the log was cleared/reset since last time (see module
        docstring) - in which case this becomes None, so the rest of
        this cycle reads as if there were no checkpoint at all, rather
        than silently skipping every new event.
      newest_record_number: the highest RecordNumber seen so far across
        every batch processed this call (threaded through so the caller
        can pass it into the next batch).
      stop: True once a record at or before effective_min_record_number
        is reached, or once max_events usable events have been
        collected - the caller should stop reading further batches.
    """
    for record in records:
        record_number = getattr(record, "RecordNumber", None)

        if newest_record_number is None and record_number is not None:
            newest_record_number = record_number
            if min_record_number is not None and record_number < min_record_number:
                print(
                    f"[INFO] '{log_name}' log appears to have been cleared "
                    "or reset since the last checkpoint (its newest record "
                    "is older than the saved position) - collecting fresh "
                    "for this channel this cycle instead of skipping events."
                )
                min_record_number = None

        if (
            min_record_number is not None
            and record_number is not None
            and record_number <= min_record_number
        ):
            return min_record_number, newest_record_number, True

        try:
            events.append(extract_fields(record, log_name))
        except Exception as field_err:
            print(f"[WARN] Skipped one malformed event in "
                  f"'{log_name}': {field_err}")

        if len(events) >= max_events:
            return min_record_number, newest_record_number, True

    return min_record_number, newest_record_number, False


def _read_log_from_position(log_name, max_events, min_record_number=None):
    """
    Read the newest events from one Windows log, stopping early once a
    record at or before min_record_number is reached (see module
    docstring). Returns (events, newest_record_number) -
    newest_record_number is None if nothing could be read at all (for
    example, an access-denied channel).
    """
    events = []
    handle = None
    newest_record_number = None

    try:
        handle = win32evtlog.OpenEventLog(None, log_name)  # None = this computer

        flags = (win32evtlog.EVENTLOG_BACKWARDS_READ |
                 win32evtlog.EVENTLOG_SEQUENTIAL_READ)

        stop = False
        while len(events) < max_events and not stop:
            records = win32evtlog.ReadEventLog(handle, flags, 0)
            if not records:
                break
            min_record_number, newest_record_number, stop = _process_batch(
                records, log_name, max_events, min_record_number,
                events, newest_record_number,
            )

    except pywintypes.error as err:
        print(f"[ERROR] Could not read '{log_name}' log: "
              f"{err.strerror} (code {err.winerror})")
        if err.winerror == 5:
            print("        Access denied. This log may require "
                  "administrator privileges.")
    except Exception as err:
        print(f"[ERROR] Unexpected problem while reading '{log_name}': {err}")
    finally:
        if handle is not None:
            win32evtlog.CloseEventLog(handle)

    return events, newest_record_number


def read_log(log_name, max_events):
    """
    Read the newest events from one Windows log. Returns a list of dicts.

    Unchanged public signature and return type from Phase 1 (several
    existing tests and callers rely on this) - this now delegates to
    _read_log_from_position() with no checkpoint, which is exactly
    equivalent to the original Phase 1 implementation. collect_events()
    below uses the checkpoint-aware path directly.

    Access problems (for example a Security log that needs administrator
    rights) are reported and skipped instead of stopping the whole
    collector, so the other logs can still be collected.
    """
    events, _ = _read_log_from_position(log_name, max_events, min_record_number=None)
    return events


def collect_events(log_names=None, max_events=None, checkpoints=None):
    """
    Collect events from all configured logs, resuming from each
    channel's checkpoint when one is available.

    Returns (all_events, updated_checkpoints). updated_checkpoints is a
    NEW dict (the input `checkpoints` is never mutated) holding each
    channel's newest-seen RecordNumber from this cycle - the caller
    (main()) must not persist this until the events have actually been
    stored; see save_checkpoint().
    """
    log_names = log_names or LOG_NAMES
    max_events = max_events or MAX_EVENTS_PER_LOG
    checkpoints = checkpoints or {}

    all_events = []
    updated_checkpoints = dict(checkpoints)
    for log_name in log_names:
        min_record_number = checkpoints.get(log_name)
        print(
            f"Reading '{log_name}' log "
            f"({'resuming from checkpoint' if min_record_number is not None else 'no checkpoint yet'}) ..."
        )
        events, newest_record_number = _read_log_from_position(
            log_name, max_events, min_record_number
        )
        print(f"  -> {len(events)} new event(s) collected")
        all_events.extend(events)
        if newest_record_number is not None:
            updated_checkpoints[log_name] = newest_record_number
    return all_events, updated_checkpoints


def main():
    print("Starting Windows Event Log collection...")
    checkpoints = load_checkpoint()
    events, updated_checkpoints = collect_events(checkpoints=checkpoints)
    print(f"Events collected: {len(events)}")

    if not events:
        print("No events were collected. Nothing to store.")
        sys.exit(1)

    df = pd.DataFrame(events)
    os.makedirs(RAW_DIR, exist_ok=True)
    df.to_csv(RAW_FILE, index=False, encoding="utf-8-sig")

    cleaned_df = clean_events(df)
    os.makedirs(PROCESSED_DIR, exist_ok=True)
    cleaned_df.to_csv(PROCESSED_FILE, index=False, encoding="utf-8-sig")

    if cleaned_df.empty:
        print("No valid events remained after cleaning. Nothing to store.")
        sys.exit(1)

    print("\nConnecting to Neon PostgreSQL...")
    connected, message = test_connection()
    if not connected:
        print("Database connection: FAILED")
        print(message)
        sys.exit(1)
    print("Database connection: OK")

    ready, message = init_db()
    if not ready:
        print(f"[ERROR] {message}")
        sys.exit(1)

    records = cleaned_df.to_dict("records")
    for record in records:
        # SQLAlchemy's DateTime column expects a real datetime object,
        # not the text format used for the CSV files.
        record["timestamp"] = pd.to_datetime(record["timestamp"]).to_pydatetime()

    try:
        inserted, duplicates = insert_events(records)
    except Exception as err:
        print(f"[ERROR] Could not store events in the database: {err}")
        sys.exit(1)

    print(f"Events inserted: {inserted}")
    print(f"Duplicates skipped: {duplicates}")

    # Only now that the insert has actually succeeded is it safe to move
    # the checkpoint forward - see the module docstring.
    save_checkpoint(updated_checkpoints)

    print("Collection completed successfully.")


if __name__ == "__main__":
    main()
