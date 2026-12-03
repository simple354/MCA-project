"""
status.py
Collector/scheduler process status - Phase 4 live monitoring support.

Deliberately a small, lightweight module with no heavy dependencies
(pandas/scikit-learn/pywin32) - backend/scheduler.py uses it to record
its own lifecycle, and backend/api/collector_status.py (read by the
dashboard) imports only this module, not the full scheduler, so Flask
never needs to import the ML/Windows Event Log stack just to answer
"is the collector running?".

backend/status.json (plain local file, no database schema change - this
is per-machine process state, the same reasoning as
backend/collector/checkpoint.json) records the scheduler's pid, state
("running"/"stopped"), when it started/stopped, and the outcome of its
most recent cycle - split into last_success_at (the last cycle that
actually completed without error) and last_attempt_at (the last cycle
attempted at all, which may be the same timestamp or may be more recent
if the most recent attempt failed).

A status consumer must never take a stale "running" claim at face
value - the process may have crashed without writing "stopped" - so
get_collector_status() re-derives the real state instead of reading the
file verbatim: the recorded pid is checked for being genuinely alive
right now (via Windows' own `tasklist`, so no new pip dependency is
introduced), and the last attempt's timestamp is checked for being
recent - only then is "running" reported as true. The same liveness
check is reused by backend/scheduler.py to refuse starting a second,
overlapping instance.

events_collected_last_cycle is deliberately computed by the caller
(backend/scheduler.py:run_cycle()) from a direct before/after database
row-count comparison, never from the collector's own self-reported
"inserted" count, which is already known to be unreliable for batches
containing same-second repeating events (see
backend/database/db.py:insert_events()'s docstring) - so this value can
be trusted when present.
"""

import json
import os
import subprocess
from datetime import datetime, timedelta

from config import Config

STATUS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "status.json")

# How stale the last recorded attempt may be before a "running" process
# is reported as "stale" instead (e.g. hung/stuck) rather than genuinely
# healthy. Generous relative to the configured interval so a single slow
# cycle is never mistaken for a hang.
_STALE_AFTER_SECONDS = max(Config.PIPELINE_INTERVAL_SECONDS * 3, 180)


def is_pid_alive(pid):
    """
    True if a process with this pid is currently running on this
    Windows machine. Uses the OS's own `tasklist` command rather than a
    new pip dependency, consistent with this project already being
    Windows-only (pywin32).
    """
    if not pid:
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
        )
        return str(pid) in result.stdout
    except Exception:
        # If the check itself fails for any reason, don't claim a
        # process is alive when we can't actually confirm it.
        return False


def read_status_file():
    if not os.path.exists(STATUS_FILE):
        return None
    try:
        with open(STATUS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def write_status(**fields):
    """
    Merge-update the status file with the given fields. Never includes
    anything beyond process/cycle bookkeeping - no connection strings,
    no credentials, no raw exception objects (only short string messages).
    """
    current = read_status_file() or {}
    current.update(fields)
    try:
        os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
        with open(STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2, sort_keys=True)
    except Exception as err:
        print(f"[WARN] Could not update status file: {err}")


def get_collector_status():
    """
    Determine whether the scheduler is genuinely running right now -
    never just "Flask is up", and never a stale file claim taken at
    face value.

    Always returns a dict with:
      state: "running" | "stopped" | "error" | "stale" | "unknown" -
        describes the PROCESS's liveness.
      last_success_at, last_attempt_at, last_cycle_status, last_error:
        describe the most recent cycle's OUTCOME, independent of
        whether the process itself is currently alive (so a "running"
        process whose last attempt failed is still visibly reported as
        such via last_cycle_status/last_error, without needing a
        separate state value).
      interval_seconds, events_collected_last_cycle: context for display.
    """
    status = read_status_file()
    # Prefer the interval the scheduler process itself actually recorded
    # at startup (written below in write_status(interval_seconds=...))
    # over this process's own Config default - the dashboard API and the
    # scheduler are separate processes and could in principle be started
    # with different PIPELINE_INTERVAL_SECONDS values, so showing the
    # scheduler's real, running interval (not a guess from the reader's
    # own environment) is what makes this figure trustworthy.
    interval_seconds = Config.PIPELINE_INTERVAL_SECONDS
    if status and status.get("interval_seconds"):
        interval_seconds = status.get("interval_seconds")

    base = {
        "last_success_at": status.get("last_success_at") if status else None,
        "last_attempt_at": status.get("last_attempt_at") if status else None,
        "last_cycle_status": status.get("last_cycle_status") if status else None,
        "last_error": status.get("last_error") if status else None,
        "interval_seconds": interval_seconds,
        "events_collected_last_cycle": (
            status.get("events_collected_last_cycle") if status else None
        ),
    }

    if status is None:
        return {**base, "state": "unknown", "detail": "No collector status has been recorded yet."}

    if status.get("state") == "stopped":
        return {**base, "state": "stopped", "stopped_at": status.get("stopped_at")}

    pid = status.get("pid")
    if not is_pid_alive(pid):
        return {
            **base, "state": "error",
            "detail": "Recorded as running, but the process is no longer active "
                      "(it likely crashed or was terminated without a clean shutdown).",
        }

    last_attempt_raw = status.get("last_attempt_at")
    if last_attempt_raw:
        try:
            last_attempt_at = datetime.fromisoformat(last_attempt_raw)
            if datetime.now() - last_attempt_at > timedelta(seconds=_STALE_AFTER_SECONDS):
                return {
                    **base, "state": "stale",
                    "detail": "The process is alive but has not completed a "
                              "collection cycle recently - it may be stuck.",
                }
        except ValueError:
            pass

    return {**base, "state": "running", "started_at": status.get("started_at")}
