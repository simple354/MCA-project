"""
backend/api/notifications.py

Read-only API for Phase 8 email alert status/history
(backend/database/models.py: NotificationLog - see
backend/notifications/alert_processor.py for how rows are produced).

Deliberately read-only and parameter-free beyond pagination/status
filtering: there is no endpoint here (or anywhere else in this project)
that accepts an arbitrary recipient address and sends an email, and no
endpoint ever returns SMTP_HOST/SMTP_USERNAME/SMTP_PASSWORD or the
configured ALERT_TO_EMAIL recipient - see backend/config.py and
docs/api.md.
"""

import logging

from flask import Blueprint, request
from sqlalchemy import func

from api.pagination import parse_pagination
from api.responses import error, success
from config import Config
from database.db import get_session
from database.models import NotificationLog

logger = logging.getLogger(__name__)

notifications_bp = Blueprint("notifications", __name__, url_prefix="/api/notifications")

ALERT_STATUS_VALUES = {
    "sent", "failed", "skipped_due_to_cooldown", "skipped_duplicate", "disabled",
}


def _serialize(log):
    return {
        "id": log.id,
        "processed_event_id": log.processed_event_id,
        "alert_type": log.alert_type,
        "subject": log.subject,
        "status": log.status,
        "model_version": log.model_version,
        "error_message": log.error_message,
        "created_at": log.created_at.isoformat() if log.created_at else None,
        "sent_at": log.sent_at.isoformat() if log.sent_at else None,
    }


@notifications_bp.route("/status", methods=["GET"])
def notifications_status():
    """
    GET /api/notifications/status - alert configuration state and recent
    activity. Reports only whether alerting is enabled and what has
    happened so far - never SMTP host/credentials or the recipient
    address (see module docstring).
    """
    session = None
    try:
        session = get_session()
        total = session.query(func.count(NotificationLog.id)).scalar() or 0

        last_sent = (
            session.query(NotificationLog)
            .filter(NotificationLog.status == "sent")
            .order_by(NotificationLog.sent_at.desc(), NotificationLog.id.desc())
            .first()
        )
        last_attempt = (
            session.query(NotificationLog)
            .order_by(NotificationLog.created_at.desc(), NotificationLog.id.desc())
            .first()
        )
        status_counts = dict(
            session.query(NotificationLog.status, func.count(NotificationLog.id))
            .group_by(NotificationLog.status)
            .all()
        )
    except Exception:
        logger.exception("Failed to build notification status")
        return error("DATABASE_ERROR", "Could not retrieve notification status.", 500)
    finally:
        if session is not None:
            session.close()

    data = {
        "alerts_enabled": Config.ALERT_ENABLED,
        "cooldown_minutes": Config.ALERT_COOLDOWN_MINUTES,
        "total_notifications": total,
        "status_counts": status_counts,
        "last_alert_sent_at": (
            last_sent.sent_at.isoformat() if last_sent and last_sent.sent_at else None
        ),
        "last_attempt_status": last_attempt.status if last_attempt else None,
        "last_attempt_at": (
            last_attempt.created_at.isoformat()
            if last_attempt and last_attempt.created_at else None
        ),
    }
    return success(data)


@notifications_bp.route("/history", methods=["GET"])
def notifications_history():
    """GET /api/notifications/history - paginated alert history, filterable by status."""
    page, limit, err = parse_pagination(request.args)
    if err:
        return err

    status_filter = request.args.get("status")
    if status_filter is not None and status_filter not in ALERT_STATUS_VALUES:
        return error(
            "INVALID_PARAMETER", f"status must be one of {sorted(ALERT_STATUS_VALUES)}.", 400
        )

    session = None
    try:
        session = get_session()
        query = session.query(NotificationLog)
        if status_filter is not None:
            query = query.filter(NotificationLog.status == status_filter)

        total = query.count()
        rows = (
            query.order_by(NotificationLog.created_at.desc(), NotificationLog.id.desc())
            .offset((page - 1) * limit)
            .limit(limit)
            .all()
        )
    except Exception:
        logger.exception("Failed to list notification history")
        return error("DATABASE_ERROR", "Could not retrieve notification history.", 500)
    finally:
        if session is not None:
            session.close()

    data = [_serialize(row) for row in rows]
    pagination = {"page": page, "limit": limit, "total": total}
    return success(data, pagination=pagination)
