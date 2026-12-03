"""
Tests for the Phase 7 reporting module (backend/reports/, backend/api/reports.py).

CsvReportTests/PdfReportTests/ReportDataValidationTests use small,
controlled data built in code and need no database connection.

LiveReportDataTests exercises collect_report_data() against real Neon
PostgreSQL data and is skipped automatically when DATABASE_URL is not
configured.
"""

import csv
import datetime as dt
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from pypdf import PdfReader

import database.db as db_module
from app import app
from reports.csv_report import CSV_FIELDS, build_csv_report
from reports.pdf_report import build_pdf_report
from reports.report_data import ReportFilterError, collect_report_data, parse_date_param


def _sample_report_data(with_rows=True):
    if not with_rows:
        return {
            "scope": "all", "start_date": None, "end_date": None,
            "total_events": 0, "total_analysed": 0, "total_anomalies": 0,
            "total_normal": 0, "anomaly_percentage": 0.0, "total_classified": 0,
            "classification_counts": {}, "severity_counts": {},
            "anomaly_model_versions": [], "classification_model_versions": [],
            "recent_anomalies": [], "recent_classifications": [], "csv_rows": [],
            "detail_row_limit": 50,
            "alerts_sent": 0, "alerts_failed": 0, "latest_alert_at": None,
        }

    return {
        "scope": "all", "start_date": None, "end_date": None,
        "total_events": 2, "total_analysed": 2, "total_anomalies": 1, "total_normal": 1,
        "anomaly_percentage": 50.0, "total_classified": 2,
        "classification_counts": {"Normal": 1, "Suspicious": 1},
        "severity_counts": {"Information": 1, "Warning": 1},
        "anomaly_model_versions": ["isolation_forest_v1"],
        "classification_model_versions": ["random_forest_v1"],
        "recent_anomalies": [{
            "timestamp": dt.datetime(2026, 1, 8, 9, 0, 0), "event_id": 7040,
            "provider": "Service Control Manager", "level": "Warning",
            "anomaly_score": -0.1234, "model_version": "isolation_forest_v1",
        }],
        "recent_classifications": [{
            "timestamp": dt.datetime(2026, 1, 8, 9, 0, 0), "event_id": 7040,
            "provider": "Service Control Manager", "predicted_class": "Suspicious",
            "prediction_confidence": 0.81, "model_version": "random_forest_v1",
        }],
        "csv_rows": [
            {
                "timestamp": dt.datetime(2026, 1, 8, 9, 0, 0), "event_id": 7040,
                "provider": "Service Control Manager", "level": "Warning",
                "log_name": "System", "computer_name": "HOST01",
                "anomaly_score": -0.1234, "is_anomaly": True,
                "predicted_class": "Suspicious",
                "anomaly_model_version": "isolation_forest_v1",
                "classification_model_version": "random_forest_v1",
            },
            {
                "timestamp": dt.datetime(2026, 1, 8, 10, 0, 0), "event_id": 1000,
                "provider": "ProviderX", "level": "Information",
                "log_name": "Application", "computer_name": "HOST01",
                "anomaly_score": None, "is_anomaly": None, "predicted_class": None,
                "anomaly_model_version": None, "classification_model_version": None,
            },
        ],
        "detail_row_limit": 50,
        "alerts_sent": 3, "alerts_failed": 1,
        "latest_alert_at": dt.datetime(2026, 1, 8, 9, 5, 0),
    }


class ReportDataValidationTests(unittest.TestCase):
    def test_parse_date_param_accepts_iso_date(self):
        self.assertEqual(parse_date_param("2026-01-08", "start_date"), dt.date(2026, 1, 8))

    def test_parse_date_param_none_and_empty_return_none(self):
        self.assertIsNone(parse_date_param(None, "start_date"))
        self.assertIsNone(parse_date_param("", "start_date"))

    def test_parse_date_param_rejects_invalid_format(self):
        with self.assertRaises(ReportFilterError):
            parse_date_param("08/01/2026", "start_date")

    def test_invalid_scope_rejected(self):
        with self.assertRaises(ReportFilterError):
            collect_report_data(scope="everything")


class CsvReportTests(unittest.TestCase):
    def test_csv_contains_expected_headers(self):
        csv_bytes = build_csv_report(_sample_report_data())
        text = csv_bytes.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text))
        headers = next(reader)
        self.assertEqual(headers, CSV_FIELDS)

    def test_csv_is_parseable_and_row_count_matches(self):
        data = _sample_report_data()
        csv_bytes = build_csv_report(data)
        text = csv_bytes.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(rows), len(data["csv_rows"]))
        self.assertEqual(rows[0]["event_id"], "7040")
        self.assertEqual(rows[0]["is_anomaly"], "True")

    def test_csv_missing_values_are_blank_not_none_text(self):
        csv_bytes = build_csv_report(_sample_report_data())
        text = csv_bytes.decode("utf-8-sig")
        self.assertNotIn("None", text)

    def test_csv_handles_empty_dataset_without_rows(self):
        csv_bytes = build_csv_report(_sample_report_data(with_rows=False))
        text = csv_bytes.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(rows, [])

    def test_csv_uses_utf8_bom_for_excel_compatibility(self):
        csv_bytes = build_csv_report(_sample_report_data())
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))


class PdfReportTests(unittest.TestCase):
    def _extract_text(self, pdf_bytes):
        reader = PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join(page.extract_text() or "" for page in reader.pages)

    def test_pdf_is_valid(self):
        pdf_bytes = build_pdf_report(_sample_report_data(), generated_at=dt.datetime(2026, 9, 30, 12, 0, 0))
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        # Confirms pypdf can actually parse it, not just that the header bytes match.
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 1)

    def test_pdf_contains_expected_sections(self):
        pdf_bytes = build_pdf_report(_sample_report_data(), generated_at=dt.datetime(2026, 9, 30, 12, 0, 0))
        text = self._extract_text(pdf_bytes)
        for expected in (
            "Summary Statistics", "Event Severity Summary", "Classification Summary",
            "Recent Anomalous Events", "Recent Classified Events", "Model Information",
            "Email Alert Summary",
        ):
            self.assertIn(expected, text)

    def test_pdf_avoids_confirmed_attack_language(self):
        # "confirmed attack" is expected to appear exactly once, inside the
        # required disclaimer ("...is not, by itself, a confirmed attack...").
        # What must never appear is an affirmative claim, or these other terms.
        pdf_bytes = build_pdf_report(_sample_report_data(), generated_at=dt.datetime(2026, 9, 30, 12, 0, 0))
        text = self._extract_text(pdf_bytes).lower()
        self.assertIn("not, by itself, a confirmed attack", text)
        self.assertNotIn("is a confirmed attack", text)
        for forbidden in ("cyberattack", "virus", "hacked"):
            self.assertNotIn(forbidden, text)

    def test_pdf_handles_empty_dataset_with_meaningful_message(self):
        pdf_bytes = build_pdf_report(_sample_report_data(with_rows=False), generated_at=dt.datetime(2026, 9, 30, 12, 0, 0))
        text = self._extract_text(pdf_bytes)
        self.assertIn("No anomalous events were detected", text)
        self.assertIn("No classification results were available", text)

    def test_pdf_handles_special_characters_in_untrusted_fields_safely(self):
        # Provider/level/etc. ultimately come from external Windows event
        # data. ReportLab's Paragraph interprets a small XML-like markup
        # language, so unescaped '<', '>', '&' could break generation or
        # be misread as formatting - this must not happen.
        data = _sample_report_data()
        data["recent_anomalies"][0]["provider"] = "AT&T <Service> \"Manager\" 'X'"
        data["severity_counts"] = {"Weird & <Level>": 1}
        pdf_bytes = build_pdf_report(data, generated_at=dt.datetime(2026, 9, 30, 12, 0, 0))
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        text = self._extract_text(pdf_bytes)
        self.assertIn("AT&T", text)
        self.assertIn("Service", text)

    def test_pdf_generation_timestamp_not_mislabelled_as_utc(self):
        pdf_bytes = build_pdf_report(_sample_report_data(), generated_at=dt.datetime(2026, 9, 30, 12, 0, 0))
        text = self._extract_text(pdf_bytes)
        self.assertIn("local server time", text)
        self.assertNotIn("UTC", text)


class ReportApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_csv_endpoint_rejects_invalid_scope(self):
        response = self.client.get("/api/reports/events/csv?scope=bogus")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_pdf_endpoint_rejects_invalid_scope(self):
        response = self.client.get("/api/reports/events/pdf?scope=bogus")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_csv_endpoint_rejects_invalid_date(self):
        response = self.client.get("/api/reports/events/csv?start_date=not-a-date")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_pdf_endpoint_rejects_start_after_end(self):
        response = self.client.get(
            "/api/reports/events/pdf?start_date=2026-01-10&end_date=2026-01-01"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_endpoints_never_return_a_raw_traceback_without_database(self):
        # Whether or not DATABASE_URL happens to be configured in this
        # environment, a failure must come back as the clean JSON error
        # envelope, never a stack trace or an empty/fake file.
        for path in ("/api/reports/events/csv", "/api/reports/events/pdf"):
            response = self.client.get(path)
            self.assertIn(response.status_code, (200, 500), path)
            if response.status_code == 500:
                body = response.get_json()
                self.assertIsInstance(body, dict, path)
                self.assertFalse(body["success"], path)
                self.assertIn("code", body["error"], path)


class LiveReportDataTests(unittest.TestCase):
    """Requires a real DATABASE_URL pointing at Neon PostgreSQL."""

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_collect_report_data_matches_dashboard_summary_when_unfiltered(self):
        client = app.test_client()
        dashboard_summary = client.get("/api/dashboard/summary").get_json()["data"]

        report_data = collect_report_data(scope="all")

        self.assertEqual(report_data["total_anomalies"], dashboard_summary["total_anomalies"])
        self.assertEqual(
            report_data["total_classified"], dashboard_summary["total_classified_events"]
        )

    @unittest.skipUnless(db_module.DATABASE_URL, "DATABASE_URL is not configured")
    def test_csv_and_pdf_endpoints_return_real_files(self):
        client = app.test_client()

        csv_response = client.get("/api/reports/events/csv")
        self.assertEqual(csv_response.status_code, 200)
        self.assertIn("text/csv", csv_response.content_type)

        pdf_response = client.get("/api/reports/events/pdf")
        self.assertEqual(pdf_response.status_code, 200)
        self.assertIn("application/pdf", pdf_response.content_type)
        self.assertTrue(pdf_response.data.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
