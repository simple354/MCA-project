"""
backend/api/anomalies.py

Read-only API for Isolation Forest anomaly detection results
(backend/database/models.py: EventAnomalyResult, joined with
ProcessedEvent for event context - see backend/ml/anomaly_detector.py
for how these are produced). See docs/api.md for the full endpoint
reference.

An "anomaly" here means the event's pattern was statistically unusual to
the trained Isolation Forest model - it is not a confirmed cyberattack,
virus, or security incident. See the "note" field on the summary
response and backend/ml/anomaly_detector.py for the full explanation.
"""

import logging

from flask import Blueprint, request
from sqlalchemy import func

from api.pagination import parse_pagination
from api.responses import error, success
from database.db import get_session
from database.models import EventAnomalyResult, ProcessedEvent

logger = logging.getLogger(__name__)

anomalies_bp = Blueprint("anomalies", __name__, url_prefix="/api/anomalies")

ANOMALY_STATUS_VALUES = {"true": True, "false": False}


def _serialize(result, processed_event):
    return {
        "id": result.id,
        "processed_event_id": result.processed_event_id,
        "event_id": processed_event.event_id,
        "timestamp": (
            processed_event.timestamp.isoformat() if processed_event.timestamp else None
        ),
        "provider": processed_event.provider,
        "level": processed_event.level,
        "log_name": processed_event.log_name,
        "anomaly_score": result.anomaly_score,
        "is_anomaly": result.is_anomaly,
        "model_version": result.model_version,
        "detected_at": result.detected_at.isoformat() if result.detected_at else None,
    }


@anomalies_bp.route("", methods=["GET"])
def list_anomalies():
    """GET /api/anomalies - paginated list, filterable by severity/status."""
    page, limit, err = parse_pagination(request.args)
    if err:
        return err

    severity = request.args.get("severity")

    status_raw = request.args.get("status")
    is_anomaly = None
    if status_raw is not None:
        if status_raw.lower() not in ANOMALY_STATUS_VALUES:
            return error("INVALID_PARAMETER", "status must be 'true' or 'false'.", 400)
        is_anomaly = ANOMALY_STATUS_VALUES[status_raw.lower()]

    session = None
    try:
        session = get_session()
        query = session.query(EventAnomalyResult, ProcessedEvent).join(
            ProcessedEvent, EventAnomalyResult.processed_event_id == ProcessedEvent.id
        )
        if severity is not None:
            query = query.filter(ProcessedEvent.level == severity)
        if is_anomaly is not None:
            query = query.filter(EventAnomalyResult.is_anomaly.is_(is_anomaly))

        total = query.count()
        rows = (
            query.order_by(
                EventAnomalyResult.detected_at.desc(), EventAnomalyResult.id.desc()
            )
            .offset((page - 1) * limit)
            .limit(limit)
            .all()
        )
    except Exception:
        logger.exception("Failed to list anomalies")
        return error("DATABASE_ERROR", "Could not retrieve anomaly results.", 500)
    finally:
        if session is not None:
            session.close()

    data = [_serialize(result, processed_event) for result, processed_event in rows]
    pagination = {"page": page, "limit": limit, "total": total}
    return success(data, pagination=pagination)


@anomalies_bp.route("/summary", methods=["GET"])
def anomalies_summary():
    """GET /api/anomalies/summary - aggregated anomaly statistics."""
    session = None
    try:
        session = get_session()
        total = session.query(func.count(EventAnomalyResult.id)).scalar() or 0
        total_anomalies = (
            session.query(func.count(EventAnomalyResult.id))
            .filter(EventAnomalyResult.is_anomaly.is_(True))
            .scalar() or 0
        )

        by_severity_rows = (
            session.query(ProcessedEvent.level, func.count(EventAnomalyResult.id))
            .join(ProcessedEvent, EventAnomalyResult.processed_event_id == ProcessedEvent.id)
            .filter(EventAnomalyResult.is_anomaly.is_(True))
            .group_by(ProcessedEvent.level)
            .all()
        )
        by_log_name_rows = (
            session.query(ProcessedEvent.log_name, func.count(EventAnomalyResult.id))
            .join(ProcessedEvent, EventAnomalyResult.processed_event_id == ProcessedEvent.id)
            .filter(EventAnomalyResult.is_anomaly.is_(True))
            .group_by(ProcessedEvent.log_name)
            .all()
        )
    except Exception:
        logger.exception("Failed to summarize anomalies")
        return error("DATABASE_ERROR", "Could not summarize anomaly results.", 500)
    finally:
        if session is not None:
            session.close()

    total_normal = total - total_anomalies
    anomaly_percentage = (total_anomalies / total * 100) if total else 0.0

    data = {
        "total_analysed": total,
        "total_anomalies": total_anomalies,
        "total_normal": total_normal,
        "anomaly_percentage": round(anomaly_percentage, 2),
        "anomalies_by_severity": dict(by_severity_rows),
        "anomalies_by_log_name": dict(by_log_name_rows),
        "note": (
            "An anomaly means the event's pattern was statistically unusual "
            "to the trained model - it is not a confirmed security incident."
        ),
    }
    return success(data)
