"""
Database connection setup using SQLAlchemy.

The connection string is read from the DATABASE_URL environment variable
(a PostgreSQL database hosted on Neon). No credentials are hardcoded here.
"""

import os
import sys

from dotenv import load_dotenv
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import sessionmaker

from database.models import (
    Base, Event, EventAnomalyResult, EventClassificationResult, ProcessedEvent,
)

load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL")

# The engine and session factory are only created if a DATABASE_URL is
# available, so importing this module never fails even before .env is set up.
engine = (
    # pool_pre_ping: Neon's free tier suspends its compute after a period
    # of inactivity, which silently drops any connections already sitting
    # in the pool. Without this, the first query after such a gap fails
    # with "server closed the connection unexpectedly" instead of just
    # transparently reconnecting - pre_ping tests each pooled connection
    # with a lightweight query before handing it out, and replaces it if
    # it's gone stale.
    create_engine(DATABASE_URL, pool_pre_ping=True) if DATABASE_URL else None
)
SessionLocal = sessionmaker(bind=engine) if engine else None


def get_session():
    """Return a new SQLAlchemy session for talking to the database."""
    if SessionLocal is None:
        raise RuntimeError(
            "DATABASE_URL is not configured. Copy .env.example to .env "
            "and set your Neon connection string."
        )
    return SessionLocal()


def test_connection():
    """
    Try to open a connection and run a trivial query.

    Returns a (success, message) tuple instead of raising, so callers
    (such as a health-check API route) can report the result cleanly.
    """
    if engine is None:
        return False, "DATABASE_URL is not configured."

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True, "Database connection successful."
    except Exception as err:
        return False, f"Database connection failed: {err}"


def init_db():
    """Create the events table if it does not already exist."""
    if engine is None:
        return False, "DATABASE_URL is not configured."

    try:
        Base.metadata.create_all(engine)
        return True, "Events table is ready."
    except Exception as err:
        return False, f"Could not initialize the database: {err}"


def insert_events(events):
    """
    Insert collected events into the events table.

    events: a list of dicts with keys matching the Event model
    (event_id, timestamp, provider, level, message, log_name, computer_name).

    Duplicate prevention strategy: the events table has a UNIQUE constraint
    on (event_id, timestamp, provider, computer_name). This combination
    identifies one real Windows event record, so re-running the collector
    over overlapping log entries will not create duplicate rows -
    conflicting rows are simply skipped.

    Returns a (inserted_count, duplicate_count) tuple.
    """
    if engine is None:
        raise RuntimeError("DATABASE_URL is not configured.")
    if not events:
        return 0, 0

    keys = {
        (event["event_id"], event["timestamp"], event["provider"], event["computer_name"])
        for event in events
    }
    event_ids = {event["event_id"] for event in events}

    statement = pg_insert(Event).values(events).on_conflict_do_nothing(
        constraint="uq_events_identity"
    )

    with engine.begin() as connection:
        # rowcount is not reliably populated for this bulk ON CONFLICT DO
        # NOTHING insert with the psycopg driver, so duplicates are
        # determined the same way as the other upsert_* functions below:
        # check which identity keys already exist before writing, then
        # intersect with the keys actually submitted this call.
        already_present = set(
            connection.execute(
                select(Event.event_id, Event.timestamp, Event.provider, Event.computer_name)
                .where(Event.event_id.in_(event_ids))
            ).all()
        )
        connection.execute(statement)

    duplicates = len(already_present & keys)
    inserted = len(events) - duplicates
    return inserted, duplicates


_PROCESSED_UPDATE_COLUMNS = (
    "event_id", "timestamp", "provider", "level", "log_name", "computer_name",
    "severity_value", "hour_of_day", "day_of_week", "is_weekend",
    "message_length", "event_frequency", "provider_frequency",
)


def upsert_processed_events(records):
    """
    Insert or update processed/feature rows in the processed_events table.

    records: a list of dicts with keys matching ProcessedEvent, including
    event_ref_id (the id of the source row in the events table).

    Each event_ref_id is unique, so re-running preprocessing on an event
    that was already processed updates its existing row instead of
    creating a duplicate one.

    Returns a (inserted_count, updated_count) tuple.
    """
    if engine is None:
        raise RuntimeError("DATABASE_URL is not configured.")
    if not records:
        return 0, 0

    ids = [record["event_ref_id"] for record in records]

    insert_stmt = pg_insert(ProcessedEvent).values(records)
    update_columns = {
        column: getattr(insert_stmt.excluded, column)
        for column in _PROCESSED_UPDATE_COLUMNS
    }
    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=["event_ref_id"], set_=update_columns
    )

    with engine.begin() as connection:
        already_processed = set(
            connection.execute(
                select(ProcessedEvent.event_ref_id).where(
                    ProcessedEvent.event_ref_id.in_(ids)
                )
            ).scalars()
        )
        connection.execute(upsert_stmt)

    updated = len(already_processed)
    inserted = len(records) - updated
    return inserted, updated


def upsert_anomaly_results(records):
    """
    Insert or update Isolation Forest results in event_anomaly_results.

    records: a list of dicts with keys matching EventAnomalyResult
    (processed_event_id, anomaly_score, is_anomaly, model_version).

    Each (processed_event_id, model_version) pair is unique, so re-running
    the same model configuration over an event updates its existing
    result row instead of creating a duplicate one.

    Returns a (inserted_count, updated_count) tuple.
    """
    if engine is None:
        raise RuntimeError("DATABASE_URL is not configured.")
    if not records:
        return 0, 0

    keys = {(record["processed_event_id"], record["model_version"]) for record in records}
    model_versions = {record["model_version"] for record in records}

    insert_stmt = pg_insert(EventAnomalyResult).values(records)
    update_columns = {
        "anomaly_score": insert_stmt.excluded.anomaly_score,
        "is_anomaly": insert_stmt.excluded.is_anomaly,
        "detected_at": func.now(),
    }
    upsert_stmt = insert_stmt.on_conflict_do_update(
        constraint="uq_anomaly_results_identity", set_=update_columns
    )

    with engine.begin() as connection:
        already_present = set(
            connection.execute(
                select(
                    EventAnomalyResult.processed_event_id,
                    EventAnomalyResult.model_version,
                ).where(EventAnomalyResult.model_version.in_(model_versions))
            ).all()
        )
        connection.execute(upsert_stmt)

    updated = len(already_present & keys)
    inserted = len(records) - updated
    return inserted, updated


def upsert_classification_results(records):
    """
    Insert or update Random Forest results in event_classification_results.

    records: a list of dicts with keys matching EventClassificationResult
    (processed_event_id, actual_class, predicted_class,
    prediction_confidence, model_version).

    Each (processed_event_id, model_version) pair is unique, so re-running
    the same model configuration over an event updates its existing
    result row instead of creating a duplicate one.

    Returns a (inserted_count, updated_count) tuple.
    """
    if engine is None:
        raise RuntimeError("DATABASE_URL is not configured.")
    if not records:
        return 0, 0

    keys = {(record["processed_event_id"], record["model_version"]) for record in records}
    model_versions = {record["model_version"] for record in records}

    insert_stmt = pg_insert(EventClassificationResult).values(records)
    update_columns = {
        "actual_class": insert_stmt.excluded.actual_class,
        "predicted_class": insert_stmt.excluded.predicted_class,
        "prediction_confidence": insert_stmt.excluded.prediction_confidence,
        "predicted_at": func.now(),
    }
    upsert_stmt = insert_stmt.on_conflict_do_update(
        constraint="uq_classification_results_identity", set_=update_columns
    )

    with engine.begin() as connection:
        already_present = set(
            connection.execute(
                select(
                    EventClassificationResult.processed_event_id,
                    EventClassificationResult.model_version,
                ).where(EventClassificationResult.model_version.in_(model_versions))
            ).all()
        )
        connection.execute(upsert_stmt)

    updated = len(already_present & keys)
    inserted = len(records) - updated
    return inserted, updated


def verify_database(limit=10):
    """
    Check that Neon is reachable, the events table exists, and print a
    short summary of stored data. Used as a manual verification step.
    """
    print("Database connection: ", end="")
    connected, message = test_connection()
    if not connected:
        print("FAILED")
        print(message)
        return False
    print("OK")

    try:
        table_exists = inspect(engine).has_table(Event.__tablename__)
    except Exception as err:
        print(f"Events table: FAILED ({err})")
        return False

    if not table_exists:
        print("Events table: NOT FOUND (run with --init first)")
        return False
    print("Events table: OK")

    session = get_session()
    try:
        total = session.query(Event).count()
        print(f"Total events: {total}")

        recent = (
            session.query(Event)
            .order_by(Event.timestamp.desc(), Event.id.desc())
            .limit(limit)
            .all()
        )

        print("\nRecent events:")
        print("-" * 60)
        print(f"{'Event ID':<10}{'Timestamp':<22}{'Provider':<20}{'Level'}")
        print("-" * 60)
        for event in recent:
            print(
                f"{event.event_id:<10}{str(event.timestamp):<22}"
                f"{event.provider:<20}{event.level}"
            )
    finally:
        session.close()

    try:
        processed_table_exists = inspect(engine).has_table(
            ProcessedEvent.__tablename__
        )
    except Exception as err:
        print(f"\nProcessed events table: FAILED ({err})")
        return False

    if not processed_table_exists:
        print("\nProcessed events table: NOT FOUND (run with --init first)")
        return True
    print("\nProcessed events table: OK")

    session = get_session()
    try:
        processed_total = session.query(ProcessedEvent).count()
        print(f"Total processed events: {processed_total}")

        recent_processed = (
            session.query(ProcessedEvent)
            .order_by(ProcessedEvent.timestamp.desc(), ProcessedEvent.id.desc())
            .limit(limit)
            .all()
        )

        print("\nRecent processed events:")
        print("-" * 70)
        print(
            f"{'Event ID':<10}{'Severity':<10}{'Hour':<6}"
            f"{'Weekend':<9}{'MsgLen':<8}{'EvtFreq':<9}{'ProvFreq'}"
        )
        print("-" * 70)
        for row in recent_processed:
            print(
                f"{row.event_id:<10}{row.severity_value:<10}{row.hour_of_day:<6}"
                f"{str(row.is_weekend):<9}{row.message_length:<8}"
                f"{row.event_frequency:<9}{row.provider_frequency}"
            )
    finally:
        session.close()

    try:
        anomaly_table_exists = inspect(engine).has_table(
            EventAnomalyResult.__tablename__
        )
    except Exception as err:
        print(f"\nAnomaly results table: FAILED ({err})")
        return False

    if not anomaly_table_exists:
        print("\nAnomaly results table: NOT FOUND (run with --init first)")
        return True
    print("\nAnomaly results table: OK")

    session = get_session()
    try:
        anomaly_total = session.query(EventAnomalyResult).count()
        print(f"Total anomaly results: {anomaly_total}")

        recent_anomalies = (
            session.query(EventAnomalyResult)
            .order_by(EventAnomalyResult.detected_at.desc(), EventAnomalyResult.id.desc())
            .limit(limit)
            .all()
        )

        print("\nRecent anomaly results:")
        print("-" * 70)
        print(
            f"{'ProcEvtID':<12}{'IsAnomaly':<12}{'Score':<12}{'ModelVersion'}"
        )
        print("-" * 70)
        for row in recent_anomalies:
            print(
                f"{row.processed_event_id:<12}{str(row.is_anomaly):<12}"
                f"{row.anomaly_score:<12.4f}{row.model_version}"
            )
    finally:
        session.close()

    try:
        classification_table_exists = inspect(engine).has_table(
            EventClassificationResult.__tablename__
        )
    except Exception as err:
        print(f"\nClassification results table: FAILED ({err})")
        return False

    if not classification_table_exists:
        print("\nClassification results table: NOT FOUND (run with --init first)")
        return True
    print("\nClassification results table: OK")

    session = get_session()
    try:
        classification_total = session.query(EventClassificationResult).count()
        print(f"Total classification results: {classification_total}")

        recent_classifications = (
            session.query(EventClassificationResult)
            .order_by(
                EventClassificationResult.predicted_at.desc(),
                EventClassificationResult.id.desc(),
            )
            .limit(limit)
            .all()
        )

        print("\nRecent classification results:")
        print("-" * 80)
        print(
            f"{'ProcEvtID':<12}{'Actual':<12}{'Predicted':<12}"
            f"{'Confidence':<12}{'ModelVersion'}"
        )
        print("-" * 80)
        for row in recent_classifications:
            confidence_text = (
                f"{row.prediction_confidence:.4f}"
                if row.prediction_confidence is not None else "n/a"
            )
            print(
                f"{row.processed_event_id:<12}{str(row.actual_class):<12}"
                f"{row.predicted_class:<12}{confidence_text:<12}{row.model_version}"
            )
    finally:
        session.close()

    return True


if __name__ == "__main__":
    if "--init" in sys.argv:
        success, result_message = init_db()
        print(result_message)
    elif "--verify" in sys.argv:
        verify_database()
    else:
        print("Usage: python -m database.db --init | --verify")
