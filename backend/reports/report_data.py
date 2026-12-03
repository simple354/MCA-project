"""
report_data.py
Phase 7 - Data collection for CSV/PDF event-monitoring reports.

Every figure produced here comes straight from the same tables the
Phase 5 API and Phase 6 dashboard read (ProcessedEvent,
EventAnomalyResult, EventClassificationResult), aggregated in SQL the
same way backend/api/dashboard.py already does - nothing is invented,
hardcoded, or loaded wholesale into Python. With the default scope
("all", no date filter), the totals computed here are the exact same
COUNT/GROUP BY queries over the same unfiltered tables the dashboard's
summary endpoints use, so they match by construction. When a scope or
date range IS supplied, the numbers describe that narrower window on
purpose - they are then expected to differ from the (always unfiltered)
dashboard, not a bug.

Only a bounded number of individual rows (DETAIL_ROW_LIMIT) are ever
loaded as full objects, for the report's "recent anomalies"/"recent
classifications" tables and the CSV export - everything else is a
COUNT/GROUP BY that never touches full row data, so this stays cheap
regardless of how large the underlying tables grow.

Terminology
-------------
A detected anomaly means Isolation Forest found the event's pattern
statistically unusual relative to the rest of the data it was trained
on - never presented here as a confirmed attack or security incident.
A predicted_class is a Random Forest model prediction of a rule-based
severity category (see backend/ml/label_strategy.py) - never presented
as verified ground truth. See backend/ml/anomaly_detector.py and
backend/ml/event_classifier.py for the full rationale.
"""

import datetime as dt

from sqlalchemy import func

from database.db import get_session
from database.models import (
    EventAnomalyResult, EventClassificationResult, NotificationLog, ProcessedEvent,
)

# How many most-recently-processed events the "recent" scope covers.
RECENT_SCOPE_EVENT_COUNT = 100

# How many rows the anomaly/classification detail tables (and the CSV
# export) show in one report, regardless of how many events the chosen
# scope covers - keeps reports readable and generation fast even if the
# underlying tables are large.
DETAIL_ROW_LIMIT = 50


class ReportFilterError(ValueError):
    """Raised when scope/date parameters supplied to a report are invalid."""


def parse_date_param(value, field_name):
    """Parse an ISO 'YYYY-MM-DD' date string, or raise ReportFilterError."""
    if value is None or value == "":
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError as err:
        raise ReportFilterError(
            f"{field_name} must be a valid date in YYYY-MM-DD format."
        ) from err


def _latest_by_key(rows, key_attr, order_attr):
    """Reduce a list of rows to the latest one per key_attr value."""
    latest = {}
    for row in rows:
        key = getattr(row, key_attr)
        current = latest.get(key)
        if current is None or getattr(row, order_attr) > getattr(current, order_attr):
            latest[key] = row
    return latest


def collect_report_data(scope="all", start_date=None, end_date=None):
    """
    Gather everything a CSV/PDF report needs in one pass.

    scope: "all" (every processed event - matches the dashboard's own
    totals exactly when no dates are given) or "recent" (only the
    RECENT_SCOPE_EVENT_COUNT most recently processed events).
    start_date/end_date: optional date objects (inclusive), further
    restricting which processed events are included; when given they
    take precedence over "scope", and the resulting figures will
    legitimately differ from the dashboard - that is intentional
    filtering, not an inconsistency.

    Returns a plain dict - no Flask/HTTP/SQLAlchemy objects - so this is
    reusable and unit-testable from both the CSV and PDF builders
    without duplicating a single query.
    """
    if scope not in ("all", "recent"):
        raise ReportFilterError("scope must be 'all' or 'recent'.")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ReportFilterError("start_date must not be after end_date.")

    date_filtered = start_date is not None or end_date is not None

    session = get_session()
    try:
        id_query = session.query(ProcessedEvent.id).order_by(
            ProcessedEvent.timestamp.desc(), ProcessedEvent.id.desc()
        )
        if start_date is not None:
            id_query = id_query.filter(
                ProcessedEvent.timestamp >= dt.datetime.combine(start_date, dt.time.min)
            )
        if end_date is not None:
            id_query = id_query.filter(
                ProcessedEvent.timestamp <= dt.datetime.combine(end_date, dt.time.max)
            )
        if scope == "recent" and not date_filtered:
            id_query = id_query.limit(RECENT_SCOPE_EVENT_COUNT)

        # Only bare ids are loaded here (newest first) - lightweight even
        # for a large table, unlike hydrating every full ProcessedEvent row.
        scoped_ids = [row[0] for row in id_query.all()]
        total_events = len(scoped_ids)

        if scoped_ids:
            severity_counts = dict(
                session.query(ProcessedEvent.level, func.count(ProcessedEvent.id))
                .filter(ProcessedEvent.id.in_(scoped_ids))
                .group_by(ProcessedEvent.level)
                .all()
            )

            total_analysed = (
                session.query(func.count(EventAnomalyResult.id))
                .filter(EventAnomalyResult.processed_event_id.in_(scoped_ids))
                .scalar() or 0
            )
            total_anomalies = (
                session.query(func.count(EventAnomalyResult.id))
                .filter(EventAnomalyResult.processed_event_id.in_(scoped_ids))
                .filter(EventAnomalyResult.is_anomaly.is_(True))
                .scalar() or 0
            )

            classification_counts = dict(
                session.query(
                    EventClassificationResult.predicted_class,
                    func.count(EventClassificationResult.id),
                )
                .filter(EventClassificationResult.processed_event_id.in_(scoped_ids))
                .group_by(EventClassificationResult.predicted_class)
                .all()
            )

            anomaly_model_versions = sorted({
                version for (version,) in
                session.query(EventAnomalyResult.model_version)
                .filter(EventAnomalyResult.processed_event_id.in_(scoped_ids))
                .distinct()
                .all()
            })
            classification_model_versions = sorted({
                version for (version,) in
                session.query(EventClassificationResult.model_version)
                .filter(EventClassificationResult.processed_event_id.in_(scoped_ids))
                .distinct()
                .all()
            })
        else:
            severity_counts = {}
            total_analysed = total_anomalies = 0
            classification_counts = {}
            anomaly_model_versions = classification_model_versions = []

        total_normal = total_analysed - total_anomalies
        anomaly_percentage = (total_anomalies / total_analysed * 100) if total_analysed else 0.0
        total_classified = sum(classification_counts.values())

        # Email alert figures (Phase 8) - project-wide totals, not scoped to
        # the chosen date range/scope (alerts are a one-time-per-anomaly
        # decision, not a per-report-window figure - see
        # backend/notifications/alert_processor.py). Only a few summary
        # numbers, never the full notification_logs history, per the
        # reporting module's own "don't duplicate data" principle above.
        alerts_sent = (
            session.query(func.count(NotificationLog.id))
            .filter(NotificationLog.status == "sent")
            .scalar() or 0
        )
        alerts_failed = (
            session.query(func.count(NotificationLog.id))
            .filter(NotificationLog.status == "failed")
            .scalar() or 0
        )
        latest_alert_at = (
            session.query(func.max(NotificationLog.sent_at))
            .filter(NotificationLog.status == "sent")
            .scalar()
        )

        # Detail rows (report tables + CSV export): bounded to
        # DETAIL_ROW_LIMIT full objects regardless of scope size.
        detail_ids = scoped_ids[:DETAIL_ROW_LIMIT]
        if detail_ids:
            detail_events = (
                session.query(ProcessedEvent)
                .filter(ProcessedEvent.id.in_(detail_ids))
                .order_by(ProcessedEvent.timestamp.desc(), ProcessedEvent.id.desc())
                .all()
            )
            detail_anomaly_rows = (
                session.query(EventAnomalyResult)
                .filter(EventAnomalyResult.processed_event_id.in_(detail_ids))
                .all()
            )
            detail_classification_rows = (
                session.query(EventClassificationResult)
                .filter(EventClassificationResult.processed_event_id.in_(detail_ids))
                .all()
            )
        else:
            detail_events, detail_anomaly_rows, detail_classification_rows = [], [], []

        latest_anomaly_by_event = _latest_by_key(
            detail_anomaly_rows, "processed_event_id", "detected_at"
        )
        latest_classification_by_event = _latest_by_key(
            detail_classification_rows, "processed_event_id", "predicted_at"
        )

        recent_anomalies = []
        recent_classifications = []
        csv_rows = []
        for event in detail_events:
            anomaly_result = latest_anomaly_by_event.get(event.id)
            classification_result = latest_classification_by_event.get(event.id)

            if anomaly_result is not None and anomaly_result.is_anomaly:
                recent_anomalies.append({
                    "timestamp": event.timestamp,
                    "event_id": event.event_id,
                    "provider": event.provider,
                    "level": event.level,
                    "anomaly_score": anomaly_result.anomaly_score,
                    "model_version": anomaly_result.model_version,
                })

            if classification_result is not None:
                recent_classifications.append({
                    "timestamp": event.timestamp,
                    "event_id": event.event_id,
                    "provider": event.provider,
                    "predicted_class": classification_result.predicted_class,
                    "prediction_confidence": classification_result.prediction_confidence,
                    "model_version": classification_result.model_version,
                })

            csv_rows.append({
                "timestamp": event.timestamp,
                "event_id": event.event_id,
                "provider": event.provider,
                "level": event.level,
                "log_name": event.log_name,
                "computer_name": event.computer_name,
                "anomaly_score": anomaly_result.anomaly_score if anomaly_result else None,
                "is_anomaly": anomaly_result.is_anomaly if anomaly_result else None,
                "predicted_class": (
                    classification_result.predicted_class if classification_result else None
                ),
                "anomaly_model_version": anomaly_result.model_version if anomaly_result else None,
                "classification_model_version": (
                    classification_result.model_version if classification_result else None
                ),
            })

        return {
            "scope": scope,
            "start_date": start_date,
            "end_date": end_date,
            "total_events": total_events,
            "total_analysed": total_analysed,
            "total_anomalies": total_anomalies,
            "total_normal": total_normal,
            "anomaly_percentage": anomaly_percentage,
            "total_classified": total_classified,
            "classification_counts": classification_counts,
            "severity_counts": severity_counts,
            "anomaly_model_versions": anomaly_model_versions,
            "classification_model_versions": classification_model_versions,
            "recent_anomalies": recent_anomalies,
            "recent_classifications": recent_classifications,
            "csv_rows": csv_rows,
            "detail_row_limit": DETAIL_ROW_LIMIT,
            "alerts_sent": alerts_sent,
            "alerts_failed": alerts_failed,
            "latest_alert_at": latest_alert_at,
        }
    finally:
        session.close()
