"""
backend/api/events.py

Read-only API for raw collected events (backend/database/models.py:
Event, populated by backend/collector/log_collector.py). See docs/api.md
for the full endpoint reference.

List responses use message_preview (truncated) rather than the full
message field, so a page of results does not duplicate potentially long
message text many times over; the detail endpoint returns the full
message for a single event.
"""

import logging

from flask import Blueprint, request

from api.pagination import parse_pagination
from api.responses import error, success
from database.db import get_session
from database.models import Event

logger = logging.getLogger(__name__)

events_bp = Blueprint("events", __name__, url_prefix="/api/events")

ALLOWED_LEVELS = {
    "Information", "Warning", "Error", "Audit Success", "Audit Failure", "Unknown",
}
MESSAGE_PREVIEW_LENGTH = 200


def _serialize_summary(event):
    message = event.message or ""
    preview = (
        message if len(message) <= MESSAGE_PREVIEW_LENGTH
        else message[:MESSAGE_PREVIEW_LENGTH] + "..."
    )
    return {
        "id": event.id,
        "event_id": event.event_id,
        "timestamp": event.timestamp.isoformat() if event.timestamp else None,
        "provider": event.provider,
        "level": event.level,
        "log_name": event.log_name,
        "computer_name": event.computer_name,
        "message_preview": preview,
    }


def _serialize_detail(event):
    return {
        "id": event.id,
        "event_id": event.event_id,
        "timestamp": event.timestamp.isoformat() if event.timestamp else None,
        "provider": event.provider,
        "level": event.level,
        "log_name": event.log_name,
        "computer_name": event.computer_name,
        "message": event.message,
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }


@events_bp.route("", methods=["GET"])
def list_events():
    """GET /api/events - paginated list, filterable by level/log_name/event_id."""
    page, limit, err = parse_pagination(request.args)
    if err:
        return err

    level = request.args.get("level")
    if level is not None and level not in ALLOWED_LEVELS:
        return error(
            "INVALID_PARAMETER", f"level must be one of {sorted(ALLOWED_LEVELS)}.", 400
        )

    log_name = request.args.get("log_name")

    event_id_raw = request.args.get("event_id")
    event_id = None
    if event_id_raw is not None:
        try:
            event_id = int(event_id_raw)
        except ValueError:
            return error("INVALID_PARAMETER", "event_id must be an integer.", 400)

    session = None
    try:
        session = get_session()
        query = session.query(Event)
        if level is not None:
            query = query.filter(Event.level == level)
        if log_name is not None:
            query = query.filter(Event.log_name == log_name)
        if event_id is not None:
            query = query.filter(Event.event_id == event_id)

        total = query.count()
        rows = (
            query.order_by(Event.timestamp.desc(), Event.id.desc())
            .offset((page - 1) * limit)
            .limit(limit)
            .all()
        )
    except Exception:
        logger.exception("Failed to list events")
        return error("DATABASE_ERROR", "Could not retrieve events.", 500)
    finally:
        if session is not None:
            session.close()

    data = [_serialize_summary(row) for row in rows]
    pagination = {"page": page, "limit": limit, "total": total}
    return success(data, pagination=pagination)


@events_bp.route("/recent", methods=["GET"])
def recent_events():
    """
    GET /api/events/recent - the most recent events, newest first.

    Optional after_id query parameter enables incremental polling: when
    given, only events with id > after_id are returned (still ordered
    newest-first, still capped at limit), so a dashboard that already
    knows the highest id it has displayed can ask for just what changed
    since then instead of re-fetching the same snapshot every poll. Event
    id is this table's own autoincrement primary key (database/models.py),
    reused here rather than adding any new column - it is already a
    reliable, strictly-increasing identifier for "newer than X".
    Omitting after_id preserves the exact previous behavior.
    """
    page, limit, err = parse_pagination(request.args)
    if err:
        return err

    after_id = None
    after_id_raw = request.args.get("after_id")
    if after_id_raw is not None:
        try:
            after_id = int(after_id_raw)
        except ValueError:
            return error("INVALID_PARAMETER", "after_id must be an integer.", 400)
        if after_id < 0:
            return error("INVALID_PARAMETER", "after_id must not be negative.", 400)

    session = None
    try:
        session = get_session()
        query = session.query(Event)
        if after_id is not None:
            query = query.filter(Event.id > after_id)
        rows = (
            query.order_by(Event.timestamp.desc(), Event.id.desc())
            .limit(limit)
            .all()
        )
    except Exception:
        logger.exception("Failed to load recent events")
        return error("DATABASE_ERROR", "Could not retrieve recent events.", 500)
    finally:
        if session is not None:
            session.close()

    return success([_serialize_summary(row) for row in rows])


@events_bp.route("/<event_ref_id>", methods=["GET"])
def get_event(event_ref_id):
    """GET /api/events/<id> - full detail for one event."""
    try:
        event_ref_id = int(event_ref_id)
    except ValueError:
        return error("INVALID_PARAMETER", "Event id must be an integer.", 400)
    if event_ref_id < 1:
        return error("INVALID_PARAMETER", "Event id must be a positive integer.", 400)

    session = None
    try:
        session = get_session()
        event = session.get(Event, event_ref_id)
    except Exception:
        logger.exception("Failed to load event %s", event_ref_id)
        return error("DATABASE_ERROR", "Could not retrieve the event.", 500)
    finally:
        if session is not None:
            session.close()

    if event is None:
        return error("EVENT_NOT_FOUND", "Event not found.", 404)

    return success(_serialize_detail(event))
