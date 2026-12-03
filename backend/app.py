"""
Flask application entry point.

Phase 0 established the placeholder frontend page, the health endpoint,
and a database connectivity check. Phase 5 adds a read-only REST API
layer (backend/api/) over the data and ML results built in earlier
phases - see docs/api.md for the full endpoint reference. The dashboard
frontend itself is still a later phase.
"""

import os

from flask import Flask, jsonify, render_template

from api import register_blueprints
from config import Config
from database.db import test_connection

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "..", "frontend")

app = Flask(
    __name__,
    template_folder=os.path.join(FRONTEND_DIR, "templates"),
    static_folder=os.path.join(FRONTEND_DIR, "static"),
)
app.config.from_object(Config)

register_blueprints(app)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def health():
    return jsonify(status="ok", service="intelligent-event-log-system")


@app.route("/api/db-check")
def db_check():
    connected, message = test_connection()
    status_code = 200 if connected else 503
    return jsonify(connected=connected, message=message), status_code


@app.errorhandler(404)
def handle_not_found(err):
    return jsonify(
        success=False,
        error={"code": "NOT_FOUND", "message": "The requested resource was not found."},
    ), 404


@app.errorhandler(500)
def handle_server_error(err):
    app.logger.exception("Unhandled server error")
    return jsonify(
        success=False,
        error={"code": "INTERNAL_ERROR", "message": "An unexpected error occurred."},
    ), 500


if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "false").strip().lower() in (
        "1", "true", "yes",
    )
    app.run(debug=debug_mode)
