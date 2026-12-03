"""
scheduler.py
Dynamic/live event monitoring - continuous pipeline runner.

Repeatedly runs the existing, unmodified pipeline stages so newly
collected Windows events are automatically collected, cleaned, featured,
scored for anomalies, and classified without anyone needing to run each
stage by hand:

    collector.log_collector -> preprocessing.preprocessor ->
    ml.anomaly_detector -> ml.event_classifier

This script only calls each stage's existing main() function - none of
their logic, the database schema, or any output format is changed.

Avoiding unnecessary retraining
-------------------------------------
Isolation Forest and Random Forest (ml.anomaly_detector, ml.event_classifier)
retrain from scratch on the whole processed_events table every time their
main() runs - that is existing, unmodified behavior. Running them on
every short cycle regardless of whether anything changed would be
wasteful, so each cycle first checks the total row count in the events
table; preprocessing and the two ML stages only run when that count has
grown since the last cycle that actually processed something. If
nothing new was collected, the cycle logs that it is skipping analysis
and moves on - no retraining, no wasted work. This is a scheduling
decision made here, not a change to any ML file.

This loop is also completely independent of the dashboard's own polling
(frontend/static/js/app.js) - the dashboard only ever calls the existing
read-only API endpoints and never triggers this script or any retraining
itself, so a faster dashboard refresh never causes more frequent model
training.

Error handling
-------------------
Each stage's main() is a CLI entry point written to call sys.exit() on
both expected "nothing to do yet" outcomes (exit code 0) and real errors
(exit code 1) - sys.exit() raises SystemExit, which is caught here (not
just Exception) so one stage's exit, or an unexpected error such as a
transient database connection drop, never kills the loop: the scheduler
always logs what happened and moves on to the next stage or the next
cycle, so a temporary Neon/network outage cannot crash the running
application. The whole cycle body is also guarded by one more
try/except in main(), so a genuinely unexpected bug in the scheduler's
own bookkeeping (not just the stages it calls) still cannot crash the
loop - it is logged to the status file as an error and the loop
continues to the next scheduled cycle, never retrying faster than the
configured interval (no unbounded retry loop).

Process status and overlap prevention
----------------------------------------
Process lifecycle/status bookkeeping (pid liveness, running/stopped/
stale detection, the status.json file itself) lives in backend/status.py,
not here, so the read-only dashboard API (backend/api/collector_status.py)
can answer "is the collector running?" without importing this module's
heavy dependencies (pywin32, scikit-learn). See status.py's own
docstring for the full reasoning behind the status fields and the
running/stopped/error/stale/unknown states.

That same status module is reused here to refuse starting a second
overlapping instance of this scheduler (see main()) - within a single
process, the while-loop below is already strictly sequential and can
never overlap with itself; this additionally prevents a second,
independently-started process from racing the same checkpoint file.

Email alerts (backend/notifications/) are deliberately NOT included in
this loop - they remain a separate, manually-triggered step exactly as
before (see notifications/test_notification.py), so continuous
collection can never, by itself, cause a repeated or unexpected email.

Run from the backend/ directory, alongside `python app.py` in another
terminal:
    python scheduler.py
Stop with Ctrl+C - the status file is updated to "stopped" before exit.
"""

import os
import sys
import time
from datetime import datetime

from sqlalchemy import func

import status as status_module
from collector import log_collector
from config import Config
from database.db import get_session, test_connection
from database.models import Event
from ml import anomaly_detector, event_classifier
from preprocessing import preprocessor

ANALYSIS_STAGES = [
    ("Preprocessor", preprocessor.main),
    ("Anomaly detector", anomaly_detector.main),
    ("Event classifier", event_classifier.main),
]


def _run_stage(label, stage_main):
    """
    Run one existing stage's main(), catching the SystemExit it always
    raises (both for normal "nothing new yet" outcomes and for real
    errors) plus any unexpected exception, so the scheduler loop is
    never terminated by a single stage's failure.
    """
    print(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] --- {label} ---")
    try:
        stage_main()
    except SystemExit as exit_signal:
        code = exit_signal.code or 0
        if code != 0:
            print(f"[{label}] exited with status {code} (see output above).")
    except Exception as err:
        # A stage should not normally raise outside SystemExit, but a
        # transient issue (e.g. a dropped Neon connection) must not take
        # down the whole scheduler loop either.
        print(f"[{label}] unexpected error, continuing: {err}")


def _current_event_count():
    """
    Total rows in the events table right now, or None if the database
    is not reachable. Used both to decide whether anything changed since
    the last cycle, and to report a reliable events-collected-this-cycle
    figure - never fabricated, never cached beyond one cycle.
    """
    connected, message = test_connection()
    if not connected:
        print(f"Database connection check failed: {message}")
        return None

    session = get_session()
    try:
        return session.query(func.count(Event.id)).scalar() or 0
    except Exception as err:
        print(f"Could not read the current event count: {err}")
        return None
    finally:
        session.close()


def run_cycle(last_known_count):
    """
    Run one full cycle: collect, then only preprocess/analyze if the
    events table actually grew since the last cycle that processed
    something.

    Returns (current_count, events_this_cycle):
      current_count: the event count to compare against next cycle
        (unchanged from last_known_count if the count could not be read).
      events_this_cycle: current_count - last_known_count, i.e. a real
        before/after database row-count delta - never the collector's
        own self-reported "inserted" count, which is already known to be
        unreliable for batches containing same-second repeating events
        (see database/db.py:insert_events()). None when it cannot be
        reliably determined (the database was unreachable this cycle, or
        this is the first cycle since the scheduler started and there is
        no earlier count to compare against).
    """
    _run_stage("Collector", log_collector.main)

    current_count = _current_event_count()
    if current_count is None:
        # Database unreachable this cycle - skip analysis rather than
        # guessing, and keep the previous known count for next time.
        return last_known_count, None

    events_this_cycle = (
        max(0, current_count - last_known_count) if last_known_count is not None else None
    )

    if last_known_count is not None and current_count <= last_known_count:
        print(
            f"No new events since the last cycle ({current_count} total) - "
            "skipping preprocessing/analysis."
        )
        return current_count, events_this_cycle

    print(
        f"Event count changed ({last_known_count} -> {current_count}); "
        "running preprocessing and analysis."
    )
    for label, stage_main in ANALYSIS_STAGES:
        _run_stage(label, stage_main)

    return current_count, events_this_cycle


def main():
    # Refuse to start a second, overlapping instance - a genuinely live
    # previous instance already owns the checkpoint file. A "running"
    # status left behind by a crashed process (pid no longer alive) does
    # not block startup, so a crash can never permanently lock out a
    # fresh start.
    existing = status_module.get_collector_status()
    if existing["state"] == "running":
        print(
            "Another collector/scheduler instance already appears to be "
            "running (its process is still alive). Refusing to start a "
            "second one, to avoid two processes racing the same checkpoint. "
            "Stop the other instance first if this is unexpected."
        )
        sys.exit(1)

    interval = Config.PIPELINE_INTERVAL_SECONDS
    print("Starting the dynamic/live event-monitoring scheduler.")
    print(
        f"Collecting every {interval} seconds; preprocessing and ML analysis "
        "only run when the event count actually grows. Press Ctrl+C to stop."
    )

    status_module.write_status(
        pid=os.getpid(), state="running",
        started_at=datetime.now().isoformat(), stopped_at=None,
        last_attempt_at=None, last_success_at=None,
        last_cycle_status=None, last_error=None,
        events_collected_last_cycle=None, interval_seconds=interval,
    )

    last_known_count = None
    try:
        while True:
            attempt_time = datetime.now().isoformat()
            try:
                last_known_count, events_this_cycle = run_cycle(last_known_count)
                status_module.write_status(
                    last_attempt_at=attempt_time, last_success_at=attempt_time,
                    last_cycle_status="ok", last_error=None,
                    events_collected_last_cycle=events_this_cycle,
                )
            except Exception as err:
                # A genuinely unexpected bug in the scheduler's own
                # bookkeeping (not one of the stages, which are already
                # individually guarded above) must still not end
                # continuous monitoring - log it and continue on the
                # same configured interval, never retrying faster.
                # last_success_at is deliberately left untouched here, so
                # a failed attempt never masquerades as a success.
                print(f"[ERROR] Unexpected error in this cycle, continuing: {err}")
                status_module.write_status(
                    last_attempt_at=attempt_time,
                    last_cycle_status="error", last_error=str(err),
                )
            print(f"\nCycle complete. Sleeping {interval} seconds...")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nScheduler stopped.")
        status_module.write_status(state="stopped", stopped_at=datetime.now().isoformat())
        sys.exit(0)


if __name__ == "__main__":
    main()
