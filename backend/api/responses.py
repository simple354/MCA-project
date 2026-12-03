"""
Shared JSON response envelope for the API blueprints (backend/api/).

Keeps every endpoint's response shape consistent, so a frontend client
can handle them uniformly instead of learning a different shape per
endpoint:

    success: {"success": true, "data": ..., "pagination": {...}?}
    error:   {"success": false, "error": {"code": ..., "message": ...}}

See docs/api.md for the full endpoint reference.
"""

from flask import jsonify


def success(data, pagination=None, status=200):
    """Build a successful API response."""
    body = {"success": True, "data": data}
    if pagination is not None:
        body["pagination"] = pagination
    return jsonify(body), status


def error(code, message, status):
    """
    Build an error API response.

    code: a short, stable machine-readable identifier (e.g.
    "EVENT_NOT_FOUND", "INVALID_PARAMETER", "DATABASE_ERROR") - never a
    raw exception message or traceback.
    """
    return jsonify({"success": False, "error": {"code": code, "message": message}}), status
