"""
API blueprint registration (backend/api/).

Each module owns one resource area, documented in full in docs/api.md:
    events.py           GET /api/events, /api/events/<id>, /api/events/recent
    anomalies.py         GET /api/anomalies, /api/anomalies/summary
    classifications.py   GET /api/classifications, /api/classifications/summary
    dashboard.py         GET /api/dashboard/summary
    reports.py            GET /api/reports/events/csv, /api/reports/events/pdf
    notifications.py      GET /api/notifications/status, /api/notifications/history
    collector_status.py   GET /api/collector/status

Same-origin only: the frontend (frontend/templates, frontend/static) is
served by this same Flask application (see backend/app.py), not by a
separate development server, so no cross-origin requests occur and no
CORS configuration is needed. If a separately-hosted frontend is
introduced in a later phase, CORS should be added then, scoped to that
frontend's specific origin only.
"""

from api.anomalies import anomalies_bp
from api.classifications import classifications_bp
from api.collector_status import collector_status_bp
from api.dashboard import dashboard_bp
from api.events import events_bp
from api.notifications import notifications_bp
from api.reports import reports_bp


def register_blueprints(app):
    app.register_blueprint(events_bp)
    app.register_blueprint(anomalies_bp)
    app.register_blueprint(classifications_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(notifications_bp)
    app.register_blueprint(collector_status_bp)
