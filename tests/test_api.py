"""
Tests for the Phase 5 API layer (backend/api/, backend/app.py).

HealthAndValidationTests need no database connection - they check the
parts of the API that work regardless of DATABASE_URL: the health
check, consistent JSON error envelopes, and input validation. They also
confirm every database-backed route degrades to a clean JSON error
(never a raw traceback) when the database is unavailable.

LiveApiTests exercise the API against real Neon PostgreSQL data and are
skipped automatically when DATABASE_URL is not configured.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import database.db as db_module
from app import app


class HealthAndValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_health_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["service"], "intelligent-event-log-system")

    def test_unknown_route_returns_json_404(self):
        response = self.client.get("/api/does-not-exist")
        self.assertEqual(response.status_code, 404)
        body = response.get_json()
        self.assertFalse(body["success"])
        self.assertEqual(body["error"]["code"], "NOT_FOUND")

    def test_event_detail_invalid_id_returns_400(self):
        response = self.client.get("/api/events/not-a-number")
        self.assertEqual(response.status_code, 400)
        body = response.get_json()
        self.assertFalse(body["success"])
        self.assertEqual(body["error"]["code"], "INVALID_PARAMETER")

    def test_events_invalid_limit_type_returns_400(self):
        response = self.client.get("/api/events?limit=not-a-number")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_events_limit_too_large_returns_400(self):
        response = self.client.get("/api/events?limit=99999")
        self.assertEqual(response.status_code, 400)

    def test_events_zero_page_returns_400(self):
        response = self.client.get("/api/events?page=0")
        self.assertEqual(response.status_code, 400)

    def test_events_invalid_level_returns_400(self):
        response = self.client.get("/api/events?level=NotALevel")
        self.assertEqual(response.status_code, 400)

    def test_recent_events_invalid_after_id_returns_400(self):
        response = self.client.get("/api/events/recent?after_id=not-a-number")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_recent_events_negative_after_id_returns_400(self):
        response = self.client.get("/api/events/recent?after_id=-1")
        self.assertEqual(response.status_code, 400)

    def test_collector_status_endpoint_returns_success_envelope_without_database(self):
        # The collector-status endpoint reads only the local status file
        # and Config - it must answer even when the database is not
        # reachable, since "is the collector running" is independent of
        # whether Neon happens to be reachable right now.
        response = self.client.get("/api/collector/status")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["success"])
        self.assertIn(
            body["data"]["state"], ("running", "stopped", "error", "stale", "unknown")
        )

    def test_classifications_invalid_predicted_class_returns_400(self):
        response = self.client.get("/api/classifications?predicted_class=NotAClass")
        self.assertEqual(response.status_code, 400)

    def test_anomalies_invalid_status_returns_400(self):
        response = self.client.get("/api/anomalies?status=maybe")
        self.assertEqual(response.status_code, 400)

    def test_database_backed_routes_never_return_a_raw_error_page(self):
        # Whether or not DATABASE_URL happens to be configured in this
        # environment, every route must answer with the standard JSON
        # envelope - never an unhandled exception or an HTML error page.
        for path in (
            "/api/events", "/api/events/recent", "/api/anomalies",
            "/api/anomalies/summary", "/api/classifications",
            "/api/classifications/summary", "/api/dashboard/summary",
        ):
            response = self.client.get(path)
            self.assertIn(response.status_code, (200, 500), path)
            body = response.get_json()
            self.assertIsInstance(body, dict, path)
            self.assertIn("success", body, path)
            if not body["success"]:
                self.assertIn("code", body["error"])
                self.assertIn("message", body["error"])


class LiveApiTests(unittest.TestCase):
    """Requires a real DATABASE_URL pointing at Neon PostgreSQL."""

    def setUp(self):
        self.client = app.test_client()

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_events_list_returns_real_data_structure(self):
        response = self.client.get("/api/events?limit=5")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["success"])
        self.assertIn("pagination", body)
        self.assertLessEqual(len(body["data"]), 5)

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_event_detail_not_found_returns_404(self):
        response = self.client.get("/api/events/999999999")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["error"]["code"], "EVENT_NOT_FOUND")

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_recent_events_after_id_returns_only_newer_events(self):
        baseline = self.client.get("/api/events/recent?limit=5").get_json()["data"]
        if not baseline:
            self.skipTest("No events in the database to test after_id against.")
        highest_id = max(event["id"] for event in baseline)

        response = self.client.get(f"/api/events/recent?after_id={highest_id}")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["success"])
        for event in body["data"]:
            self.assertGreater(event["id"], highest_id)

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_recent_events_after_id_far_in_the_future_returns_empty(self):
        response = self.client.get("/api/events/recent?after_id=2147483647")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["data"], [])

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_dashboard_summary_returns_real_counts(self):
        response = self.client.get("/api/dashboard/summary")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["success"])
        self.assertIsInstance(body["data"]["total_events"], int)

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_anomalies_summary_totals_are_internally_consistent(self):
        response = self.client.get("/api/anomalies/summary")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["total_analysed"], data["total_anomalies"] + data["total_normal"])

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_classifications_summary_percentages_sum_near_100(self):
        response = self.client.get("/api/classifications/summary")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        if data["total_classified"] > 0:
            total_pct = sum(data["percentages_by_class"].values())
            self.assertAlmostEqual(total_pct, 100.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
