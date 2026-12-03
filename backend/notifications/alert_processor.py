"""
alert_processor.py
Phase 8 - the email alert workflow:

    Anomaly Result -> Alert Condition -> Duplicate/Cooldown Check ->
    Create Notification Record -> Send Email -> Update Notification Status

Safe to run repeatedly
-----------------------
find_pending_anomalies() only ever returns anomaly results that have no
notification_logs row yet (see backend/notifications/alert_policy.py:
build_dedupe_key and the unique constraint on NotificationLog.dedupe_key
in backend/database/models.py). Each anomaly result is therefore
evaluated for an alert at most once, ever - re-running this module over
the same data never re-sends, re-creates, or re-evaluates a result that
already produced a row. A concurrent/duplicate attempt to create a row
for the same dedupe_key is caught (IntegrityError) and recorded as
"skipped_duplicate" rather than raising or sending a second email.

Cooldown is deliberately global and permanent-per-event, not a retry
queue: at most one email is actually sent within
Config.ALERT_COOLDOWN_MINUTES of the previous one, however many
anomalies qualify in that window, and an anomaly skipped for cooldown
(or because alerts are disabled, or because sending failed) is not
retried later - it already has a row. This keeps the workflow simple,
per the project's alert policy, instead of building a retry queue.

Failure isolation
------------------
Every per-event step after the condition check is wrapped so that one
event's database or SMTP failure never raises out of
process_pending_alerts() - the caller (a scheduled job, a manual CLI
run, or the main event-monitoring pipeline) always gets back a list of
outcomes, and a failed alert never crashes the rest of the application.
"""

import logging
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from config import Config
from database.db import get_session
from database.models import (
    Event, EventAnomalyResult, EventClassificationResult, NotificationLog,
    ProcessedEvent,
)
from notifications.alert_policy import alert_condition_met, build_dedupe_key
from notifications.email_sender import (
    EmailSendError, build_alert_subject, build_email_context, send_alert_email,
    smtp_configured,
)

logger = logging.getLogger(__name__)

ALERT_TYPE_ANOMALY = "anomaly_detected"

STATUS_SENT = "sent"
STATUS_FAILED = "failed"
STATUS_COOLDOWN = "skipped_due_to_cooldown"
STATUS_DUPLICATE = "skipped_duplicate"
STATUS_DISABLED = "disabled"
STATUS_CONDITION_NOT_MET = "condition_not_met"  # never stored - see module docstring

DEFAULT_SCAN_LIMIT = 200


def _latest_predicted_class(session, processed_event_id):
    """The most recent Random Forest predicted_class for this event, if any."""
    row = (
        session.query(EventClassificationResult.predicted_class)
        .filter(EventClassificationResult.processed_event_id == processed_event_id)
        .order_by(
            EventClassificationResult.predicted_at.desc(),
            EventClassificationResult.id.desc(),
        )
        .first()
    )
    return row[0] if row else None


def _in_cooldown(session, now):
    """
    True if a notification was successfully sent within the configured
    cooldown window before `now`. ALERT_COOLDOWN_MINUTES <= 0 disables
    the cooldown check entirely.
    """
    if Config.ALERT_COOLDOWN_MINUTES <= 0:
        return False
    cutoff = now - timedelta(minutes=Config.ALERT_COOLDOWN_MINUTES)
    last_sent_at = (
        session.query(func.max(NotificationLog.sent_at))
        .filter(NotificationLog.status == STATUS_SENT)
        .scalar()
    )
    return last_sent_at is not None and last_sent_at >= cutoff


def find_pending_anomalies(session, limit=DEFAULT_SCAN_LIMIT):
    """
    Anomaly results with is_anomaly=True that have no notification_logs
    row yet, oldest first, joined with their ProcessedEvent/Event
    context (needed for the alert condition and the email content).

    `limit` bounds how many EventAnomalyResult rows are scanned per
    call (not how many ultimately qualify after the dedupe filter) -
    this keeps one processing pass cheap even on a large table, at the
    cost of needing another call later for anything beyond that scan
    window, which is fine since nothing here depends on seeing every
    pending anomaly in a single pass.
    """
    existing_keys = {
        key for (key,) in session.query(NotificationLog.dedupe_key).all()
    }

    rows = (
        session.query(EventAnomalyResult, ProcessedEvent, Event)
        .join(ProcessedEvent, EventAnomalyResult.processed_event_id == ProcessedEvent.id)
        .join(Event, ProcessedEvent.event_ref_id == Event.id)
        .filter(EventAnomalyResult.is_anomaly.is_(True))
        .order_by(EventAnomalyResult.detected_at.asc(), EventAnomalyResult.id.asc())
        .limit(limit)
        .all()
    )

    pending = []
    for anomaly_result, processed_event, event in rows:
        if build_dedupe_key(anomaly_result) in existing_keys:
            continue
        pending.append((anomaly_result, processed_event, event))
    return pending


def _process_one(session, anomaly_result, processed_event, event):
    """Run the full per-event workflow; always returns, never raises."""
    dedupe_key = build_dedupe_key(anomaly_result)

    try:
        predicted_class = _latest_predicted_class(session, processed_event.id)
    except Exception:
        logger.exception("Failed to load predicted_class for processed_event_id=%s", processed_event.id)
        predicted_class = None

    if not alert_condition_met(processed_event, anomaly_result, predicted_class):
        return {"dedupe_key": dedupe_key, "status": STATUS_CONDITION_NOT_MET}

    now = datetime.utcnow()
    recipient = Config.ALERT_TO_EMAIL or ""
    subject = build_alert_subject(processed_event)

    log = NotificationLog(
        processed_event_id=processed_event.id,
        dedupe_key=dedupe_key,
        alert_type=ALERT_TYPE_ANOMALY,
        recipient=recipient,
        subject=subject,
        model_version=anomaly_result.model_version,
        status="pending",
    )
    session.add(log)
    try:
        session.flush()  # surfaces a dedupe_key unique-constraint conflict now, not later
    except IntegrityError:
        session.rollback()
        logger.info("Alert for %s already recorded; skipping duplicate.", dedupe_key)
        return {"dedupe_key": dedupe_key, "status": STATUS_DUPLICATE}

    if not Config.ALERT_ENABLED:
        log.status = STATUS_DISABLED
        session.commit()
        return {"dedupe_key": dedupe_key, "status": STATUS_DISABLED}

    try:
        on_cooldown = _in_cooldown(session, now)
    except Exception:
        logger.exception("Cooldown check failed for %s; treating as not on cooldown.", dedupe_key)
        on_cooldown = False

    if on_cooldown:
        log.status = STATUS_COOLDOWN
        session.commit()
        return {"dedupe_key": dedupe_key, "status": STATUS_COOLDOWN}

    if not smtp_configured():
        log.status = STATUS_FAILED
        log.error_message = "SMTP is not fully configured."
        session.commit()
        logger.warning("Alert for %s not sent: SMTP is not fully configured.", dedupe_key)
        return {"dedupe_key": dedupe_key, "status": STATUS_FAILED}

    context = build_email_context(
        processed_event=processed_event, event=event, anomaly_result=anomaly_result,
        predicted_class=predicted_class, detected_at=now,
    )

    try:
        send_alert_email(subject=subject, recipient=recipient, context=context)
    except EmailSendError as err:
        log.status = STATUS_FAILED
        log.error_message = str(err)
        session.commit()
        logger.warning("Alert email delivery failed for %s: %s", dedupe_key, err)
        return {"dedupe_key": dedupe_key, "status": STATUS_FAILED, "error": str(err)}
    except Exception:
        log.status = STATUS_FAILED
        log.error_message = "Unexpected error while sending the email."
        session.commit()
        logger.exception("Unexpected error sending alert email for %s", dedupe_key)
        return {"dedupe_key": dedupe_key, "status": STATUS_FAILED}

    log.status = STATUS_SENT
    log.sent_at = now
    session.commit()
    logger.info("Alert email sent for %s.", dedupe_key)
    return {"dedupe_key": dedupe_key, "status": STATUS_SENT}


def process_pending_alerts(limit=DEFAULT_SCAN_LIMIT):
    """
    Run one pass of the alert workflow over anomaly results that have
    not been evaluated for an alert yet.

    Returns a list of per-event outcome dicts ({"dedupe_key", "status"},
    "error" when relevant). Never raises for an individual event's
    database or SMTP failure (see module docstring) - a database
    failure encountered while fetching the pending list itself IS
    allowed to propagate, since no event-level work can proceed without it.
    """
    session = get_session()
    try:
        pending = find_pending_anomalies(session, limit=limit)
        outcomes = []
        for anomaly_result, processed_event, event in pending:
            try:
                outcomes.append(_process_one(session, anomaly_result, processed_event, event))
            except Exception:
                session.rollback()
                logger.exception(
                    "Unexpected failure processing anomaly_result_id=%s; continuing.",
                    anomaly_result.id,
                )
                outcomes.append({
                    "dedupe_key": build_dedupe_key(anomaly_result), "status": STATUS_FAILED,
                })
        return outcomes
    finally:
        session.close()
