"""
backend/api/dashboard.py

A single lightweight summary endpoint aggregating the main figures the
future dashboard needs (see docs/api.md), so it does not have to call
every other summary endpoint separately on first load. All figures come
from database aggregation (COUNT/GROUP BY), not from loading full tables
into Python.
"""

import logging
from datetime import datetime, timedelta

from flask import Blueprint
from sqlalchemy import func

from api.responses import error, success
from database.db import get_session
from database.models import (
    Event, EventAnomalyResult, EventClassificationResult, ProcessedEvent,
)

logger = logging.getLogger(__name__)

dashboard_bp = Blueprint("dashboard", __name__, url_prefix="/api/dashboard")

RECENT_WINDOW = timedelta(hours=24)


@dashboard_bp.route("/summary", methods=["GET"])
def dashboard_summary():
    """GET /api/dashboard/summary - top-level figures for the future dashboard."""
    session = None
    try:
        session = get_session()
        total_events = session.query(func.count(Event.id)).scalar() or 0
        total_processed = session.query(func.count(ProcessedEvent.id)).scalar() or 0

        total_anomaly_results = session.query(func.count(EventAnomalyResult.id)).scalar() or 0
        total_anomalies = (
            session.query(func.count(EventAnomalyResult.id))
            .filter(EventAnomalyResult.is_anomaly.is_(True))
            .scalar() or 0
        )

        total_classified = session.query(func.count(EventClassificationResult.id)).scalar() or 0
        classification_counts_rows = (
            session.query(
                EventClassificationResult.predicted_class,
                func.count(EventClassificationResult.id),
            )
            .group_by(EventClassificationResult.predicted_class)
            .all()
        )

        level_counts_rows = (
            session.query(ProcessedEvent.level, func.count(ProcessedEvent.id))
            .group_by(ProcessedEvent.level)
            .all()
        )

        recent_cutoff = datetime.now() - RECENT_WINDOW
        recent_event_count = (
            session.query(func.count(Event.id))
            .filter(Event.timestamp >= recent_cutoff)
            .scalar() or 0
        )

        latest_anomaly_row = (
            session.query(EventAnomalyResult, ProcessedEvent)
            .join(ProcessedEvent, EventAnomalyResult.processed_event_id == ProcessedEvent.id)
            .filter(EventAnomalyResult.is_anomaly.is_(True))
            .order_by(EventAnomalyResult.detected_at.desc(), EventAnomalyResult.id.desc())
            .first()
        )
    except Exception:
        logger.exception("Failed to build dashboard summary")
        return error("DATABASE_ERROR", "Could not build dashboard summary.", 500)
    finally:
        if session is not None:
            session.close()

    anomaly_percentage = (
        (total_anomalies / total_anomaly_results * 100) if total_anomaly_results else 0.0
    )

    latest_anomaly = None
    if latest_anomaly_row is not None:
        anomaly_result, processed_event = latest_anomaly_row
        latest_anomaly = {
            "processed_event_id": anomaly_result.processed_event_id,
            "event_id": processed_event.event_id,
            "provider": processed_event.provider,
            "level": processed_event.level,
            "anomaly_score": anomaly_result.anomaly_score,
            "detected_at": (
                anomaly_result.detected_at.isoformat() if anomaly_result.detected_at else None
            ),
        }

    data = {
        "total_events": total_events,
        "total_processed_events": total_processed,
        "total_anomalies": total_anomalies,
        "anomaly_percentage": round(anomaly_percentage, 2),
        "total_classified_events": total_classified,
        "classification_counts": dict(classification_counts_rows),
        "event_level_counts": dict(level_counts_rows),
        "recent_event_count_24h": recent_event_count,
        "latest_anomaly": latest_anomaly,
    }
    return success(data)
