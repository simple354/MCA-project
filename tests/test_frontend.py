"""
Tests for the Phase 6 dashboard frontend (frontend/templates/index.html,
frontend/static/css/style.css, frontend/static/js/api.js, app.js).

The project has no JavaScript test runner, so these check the frontend
the same way the rest of this project is tested: through Flask's test
client (structure, static file serving) plus static source-file checks
for the security rules Phase 6 requires (no innerHTML with API data, no
hardcoded credentials, no AI/tool references). Detailed JS logic
(bucketing recent events into chart data, badge/label mapping) was
verified separately with Node.js during development - see the session
notes; that is not repeated here since this suite must run without
Node as a dependency.
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app import app

FRONTEND_DIR = os.path.join(os.path.dirname(__file__), "..", "frontend")


def _read(*parts):
    with open(os.path.join(FRONTEND_DIR, *parts), encoding="utf-8") as handle:
        return handle.read()


class DashboardPageTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_index_page_loads(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)

    def test_index_contains_expected_dashboard_sections(self):
        body = self.client.get("/").get_data(as_text=True)
        for expected_id in (
            "status-indicator", "status-text", "last-refreshed", "refresh-button",
            "global-error", "summary-total-events", "summary-total-anomalies",
            "summary-anomaly-percentage", "summary-total-classified",
            "event-activity-chart", "anomaly-chart", "classification-chart",
            "events-table-body", "anomalies-table-body", "classifications-table-body",
            "download-csv-button", "download-pdf-button", "reports-status",
            "collector-status-indicator", "collector-status-text", "collector-last-success",
            "collector-last-attempt", "collector-interval", "collector-events-last-cycle",
            "collector-detail", "live-activity-feed",
        ):
            self.assertIn(f'id="{expected_id}"', body, expected_id)

    def test_index_loads_chartjs_before_dashboard_scripts(self):
        body = self.client.get("/").get_data(as_text=True)
        chart_pos = body.find("chart.js")
        api_pos = body.find("api.js")
        app_pos = body.find("app.js")
        self.assertGreater(chart_pos, 0)
        self.assertGreater(api_pos, chart_pos)
        self.assertGreater(app_pos, api_pos)

    def test_static_assets_are_served(self):
        for path in ("/static/css/style.css", "/static/js/api.js", "/static/js/app.js"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)


class FrontendSourceSecurityTests(unittest.TestCase):
    """Static checks over the frontend source files themselves."""

    def setUp(self):
        self.api_js = _read("static", "js", "api.js")
        self.app_js = _read("static", "js", "app.js")
        self.index_html = _read("templates", "index.html")
        self.style_css = _read("static", "css", "style.css")

    def test_no_innerhtml_assignment_in_dashboard_scripts(self):
        # Any dynamic content must go through textContent, not innerHTML,
        # since event log messages are untrusted external text. Matches an
        # actual assignment/call (".innerHTML =" or ".innerHTML +=") rather
        # than the bare word, since app.js legitimately mentions "innerHTML"
        # in a comment explaining that it is deliberately not used.
        pattern = re.compile(r"\.innerHTML\s*[+]?=")
        for name, source in (("api.js", self.api_js), ("app.js", self.app_js)):
            self.assertIsNone(pattern.search(source), name)

    def test_no_credentials_or_secrets_in_frontend_source(self):
        pattern = re.compile(r"DATABASE_URL|postgres(ql)?://|password\s*=", re.IGNORECASE)
        for name, source in (
            ("api.js", self.api_js), ("app.js", self.app_js),
            ("index.html", self.index_html), ("style.css", self.style_css),
        ):
            self.assertIsNone(pattern.search(source), name)

    def test_no_ai_tool_references_in_frontend_source(self):
        pattern = re.compile(r"claude|chatgpt|openai", re.IGNORECASE)
        for name, source in (
            ("api.js", self.api_js), ("app.js", self.app_js),
            ("index.html", self.index_html), ("style.css", self.style_css),
        ):
            self.assertIsNone(pattern.search(source), name)

    def test_anomaly_wording_avoids_attack_claims(self):
        pattern = re.compile(r"cyberattack|confirmed attack|\bvirus\b|\bhack(ed)?\b", re.IGNORECASE)
        self.assertIsNone(pattern.search(self.app_js))
        self.assertIsNone(pattern.search(self.index_html))

    def test_local_storage_not_used_for_backend_data(self):
        # No reason for this dashboard to persist backend data/credentials
        # in the browser; keeping this absent is the safest default.
        self.assertNotIn("localStorage", self.app_js)
        self.assertNotIn("localStorage", self.api_js)

    def test_only_one_polling_timer_is_created(self):
        # Phase 4 requirement: incremental event updates and collector
        # status must ride the existing single polling timer, never add
        # a second one (no setInterval beyond the one driving loadDashboard).
        self.assertEqual(self.app_js.count("setInterval("), 1)

    def test_collector_status_and_incremental_events_wiring_present(self):
        self.assertIn("collectorStatus", self.api_js)
        self.assertIn("after_id", self.api_js)
        self.assertIn("renderCollectorStatus", self.app_js)
        self.assertIn("prependNewEvents", self.app_js)


if __name__ == "__main__":
    unittest.main()
