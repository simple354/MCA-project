"""
backend/api/collector_status.py

Read-only API exposing the collector/scheduler's real process status
(backend/status.py), so the dashboard can show genuine live-monitoring
state instead of assuming "Flask is up" means "the collector is
running". Deliberately imports only backend/status.py - a small module
with no pywin32/scikit-learn dependency - not backend/scheduler.py
itself, so this endpoint stays available and fast even though it has
nothing to do with the database.
"""

import logging

from flask import Blueprint

from api.responses import error, success
import status as status_module

logger = logging.getLogger(__name__)

collector_status_bp = Blueprint("collector_status", __name__, url_prefix="/api/collector")


@collector_status_bp.route("/status", methods=["GET"])
def collector_status():
    """GET /api/collector/status - the collector/scheduler's current real state."""
    try:
        data = status_module.get_collector_status()
    except Exception:
        logger.exception("Failed to determine collector status")
        return error("STATUS_UNAVAILABLE", "Could not determine collector status.", 500)
    return success(data)
