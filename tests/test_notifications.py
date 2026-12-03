"""
Tests for the Phase 8 email alert/notification system
(backend/notifications/, backend/database/models.py: NotificationLog,
backend/api/notifications.py).

Unit test groups (AlertPolicyTests, EmailSenderTests,
NotificationLogModelTests, NotificationApiTests) need no live database
and never perform a real SMTP connection - smtplib.SMTP is always
mocked. LiveAlertProcessorTests exercises the full
anomaly -> condition -> dedupe/cooldown -> record -> (mocked) send ->
status workflow against real Neon PostgreSQL data and is skipped
automatically when DATABASE_URL is not configured, mirroring the
pattern already used in tests/test_database.py and tests/test_api.py.
"""

import datetime as dt
import os
import smtplib
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import database.db as db_module
from app import app
from config import Config
from database.models import Event, EventAnomalyResult, NotificationLog, ProcessedEvent
from notifications import alert_processor
from notifications.alert_policy import alert_condition_met, build_dedupe_key
from notifications.email_sender import (
    EmailConfigError, EmailSendError, build_email_context, send_alert_email,
    smtp_configured,
)


class _FakeAnomalyResult:
    def __init__(self, is_anomaly=True, processed_event_id=1, model_version="test_v1", score=-0.5):
        self.is_anomaly = is_anomaly
        self.processed_event_id = processed_event_id
        self.model_version = model_version
        self.anomaly_score = score


class _FakeProcessedEvent:
    def __init__(self, level="Warning", event_id=7040, provider="Service Control Manager", log_name="System"):
        self.level = level
        self.event_id = event_id
        self.provider = provider
        self.log_name = log_name


class _FakeEvent:
    def __init__(self, message="A routine service status change."):
        self.message = message


class AlertPolicyTests(unittest.TestCase):
    """Alert condition evaluation and deduplication identity."""

    def test_not_triggered_when_not_anomalous(self):
        anomaly = _FakeAnomalyResult(is_anomaly=False)
        event = _FakeProcessedEvent(level="Critical")
        with patch.object(Config, "ALERT_LEVELS", set()), patch.object(Config, "ALERT_CLASSES", set()):
            self.assertFalse(alert_condition_met(event, anomaly))

    def test_triggered_by_is_anomaly_alone_when_no_extra_policy_configured(self):
        anomaly = _FakeAnomalyResult(is_anomaly=True)
        event = _FakeProcessedEvent(level="Information")
        with patch.object(Config, "ALERT_LEVELS", set()), patch.object(Config, "ALERT_CLASSES", set()):
            self.assertTrue(alert_condition_met(event, anomaly))

    def test_warning_or_critical_level_alone_never_triggers_an_alert(self):
        # The project's alert policy is based on the ML result, not the raw
        # Windows Event Level - an anomaly_result that is NOT anomalous must
        # never trigger an alert just because level is Warning or Critical.
        for level in ("Warning", "Critical"):
            anomaly = _FakeAnomalyResult(is_anomaly=False)
            event = _FakeProcessedEvent(level=level)
            with patch.object(Config, "ALERT_LEVELS", set()), patch.object(Config, "ALERT_CLASSES", set()):
                self.assertFalse(alert_condition_met(event, anomaly))

    def test_configured_level_restriction_blocks_non_matching_level(self):
        anomaly = _FakeAnomalyResult(is_anomaly=True)
        event = _FakeProcessedEvent(level="Information")
        with patch.object(Config, "ALERT_LEVELS", {"Warning", "Error", "Critical"}):
            with patch.object(Config, "ALERT_CLASSES", set()):
                self.assertFalse(alert_condition_met(event, anomaly))

    def test_configured_level_restriction_allows_matching_level(self):
        anomaly = _FakeAnomalyResult(is_anomaly=True)
        event = _FakeProcessedEvent(level="Error")
        with patch.object(Config, "ALERT_LEVELS", {"Warning", "Error", "Critical"}):
            with patch.object(Config, "ALERT_CLASSES", set()):
                self.assertTrue(alert_condition_met(event, anomaly))

    def test_configured_class_restriction_requires_matching_predicted_class(self):
        anomaly = _FakeAnomalyResult(is_anomaly=True)
        event = _FakeProcessedEvent()
        with patch.object(Config, "ALERT_LEVELS", set()):
            with patch.object(Config, "ALERT_CLASSES", {"Critical"}):
                self.assertFalse(alert_condition_met(event, anomaly, predicted_class="Normal"))
                self.assertTrue(alert_condition_met(event, anomaly, predicted_class="Critical"))

    def test_dedupe_key_is_based_on_processed_event_id_and_model_version(self):
        anomaly = _FakeAnomalyResult(processed_event_id=42, model_version="isolation_forest_v1")
        key = build_dedupe_key(anomaly)
        self.assertEqual(key, "anomaly:42:isolation_forest_v1")

    def test_dedupe_key_differs_for_different_model_versions_same_event(self):
        key_v1 = build_dedupe_key(_FakeAnomalyResult(processed_event_id=1, model_version="v1"))
        key_v2 = build_dedupe_key(_FakeAnomalyResult(processed_event_id=1, model_version="v2"))
        self.assertNotEqual(key_v1, key_v2)

    def test_dedupe_key_does_not_rely_on_raw_windows_event_id(self):
        # Two different anomaly results for two different processed events
        # that happen to share the same raw Windows event_id must get
        # different dedupe keys - build_dedupe_key must not use event_id.
        key_a = build_dedupe_key(_FakeAnomalyResult(processed_event_id=1, model_version="v1"))
        key_b = build_dedupe_key(_FakeAnomalyResult(processed_event_id=2, model_version="v1"))
        self.assertNotEqual(key_a, key_b)


class EmailSenderTests(unittest.TestCase):
    """Email configuration validation, content generation, and HTML escaping."""

    def setUp(self):
        self._patches = [
            patch.object(Config, "SMTP_HOST", "smtp.example.com"),
            patch.object(Config, "SMTP_PORT", 587),
            patch.object(Config, "SMTP_USERNAME", "alerts@example.com"),
            patch.object(Config, "SMTP_PASSWORD", "super-secret-password"),
            patch.object(Config, "ALERT_FROM_EMAIL", "alerts@example.com"),
            patch.object(Config, "ALERT_TO_EMAIL", "admin@example.com"),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _sample_context(self, message="A routine service status change."):
        return build_email_context(
            processed_event=_FakeProcessedEvent(), event=_FakeEvent(message=message),
            anomaly_result=_FakeAnomalyResult(), predicted_class="Suspicious",
            detected_at=dt.datetime(2026, 1, 8, 9, 0, 0),
        )

    def test_smtp_configured_true_when_all_settings_present(self):
        self.assertTrue(smtp_configured())

    def test_smtp_configured_false_when_password_missing(self):
        with patch.object(Config, "SMTP_PASSWORD", None):
            self.assertFalse(smtp_configured())

    def test_build_email_context_uses_anomalous_not_confirmed_attack_wording(self):
        context = self._sample_context()
        self.assertEqual(context["anomaly_status"], "Anomalous")
        self.assertEqual(context["predicted_class"], "Suspicious")
        self.assertEqual(context["level"], "Warning")

    def test_build_email_context_truncates_long_messages(self):
        context = self._sample_context(message="x" * 1000)
        self.assertLessEqual(len(context["message"]), 503)  # 500 chars + "..."

    def test_send_alert_email_raises_config_error_when_not_configured(self):
        with patch.object(Config, "SMTP_HOST", None):
            with self.assertRaises(EmailConfigError):
                send_alert_email("subject", "admin@example.com", self._sample_context())

    @patch("notifications.email_sender.smtplib.SMTP")
    def test_send_alert_email_uses_starttls_and_login(self, mock_smtp_cls):
        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        send_alert_email("Test subject", "admin@example.com", self._sample_context())

        mock_server.starttls.assert_called_once()
        mock_server.login.assert_called_once_with("alerts@example.com", "super-secret-password")
        mock_server.send_message.assert_called_once()

    @patch("notifications.email_sender.smtplib.SMTP")
    def test_send_alert_email_wraps_authentication_failure_safely(self, mock_smtp_cls):
        mock_server = MagicMock()
        mock_server.login.side_effect = smtplib.SMTPAuthenticationError(
            535, b"Authentication credentials invalid: super-secret-password"
        )
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        with self.assertRaises(EmailSendError) as ctx:
            send_alert_email("Test subject", "admin@example.com", self._sample_context())

        # The error surfaced to callers (and ultimately stored in
        # notification_logs.error_message) must never contain the password,
        # even though the raw SMTP exception above did.
        self.assertNotIn("super-secret-password", str(ctx.exception))

    @patch("notifications.email_sender.smtplib.SMTP")
    def test_send_alert_email_wraps_connection_failure_safely(self, mock_smtp_cls):
        mock_smtp_cls.return_value.__enter__.side_effect = TimeoutError("timed out")
        with self.assertRaises(EmailSendError):
            send_alert_email("Test subject", "admin@example.com", self._sample_context())


class HtmlEscapingTests(unittest.TestCase):
    """Event data must never be interpreted as HTML/JavaScript markup."""

    def test_script_tag_in_message_is_escaped_not_executed(self):
        from notifications.email_sender import _html_body

        context = build_email_context(
            processed_event=_FakeProcessedEvent(),
            event=_FakeEvent(message="<script>alert('xss')</script>"),
            anomaly_result=_FakeAnomalyResult(), predicted_class=None,
            detected_at=dt.datetime(2026, 1, 8, 9, 0, 0),
        )
        html_body = _html_body(context)
        self.assertNotIn("<script>", html_body)
        self.assertIn("&lt;script&gt;", html_body)

    def test_ampersand_and_quotes_in_provider_are_escaped(self):
        from notifications.email_sender import _html_body

        context = build_email_context(
            processed_event=_FakeProcessedEvent(provider='AT&T "Service" <Manager>'),
            event=_FakeEvent(), anomaly_result=_FakeAnomalyResult(), predicted_class=None,
            detected_at=dt.datetime(2026, 1, 8, 9, 0, 0),
        )
        html_body = _html_body(context)
        self.assertNotIn("<Manager>", html_body)
        self.assertIn("AT&amp;T", html_body)

    def test_plain_text_body_contains_the_raw_message_unescaped(self):
        from notifications.email_sender import _plain_text_body

        context = build_email_context(
            processed_event=_FakeProcessedEvent(),
            event=_FakeEvent(message="Service <X> stopped & restarted."),
            anomaly_result=_FakeAnomalyResult(), predicted_class=None,
            detected_at=dt.datetime(2026, 1, 8, 9, 0, 0),
        )
        text_body = _plain_text_body(context)
        self.assertIn("Service <X> stopped & restarted.", text_body)


class NotificationLogModelTests(unittest.TestCase):
    def test_table_name(self):
        self.assertEqual(NotificationLog.__tablename__, "notification_logs")

    def test_expected_columns_exist(self):
        columns = {column.name for column in NotificationLog.__table__.columns}
        expected = {
            "id", "processed_event_id", "dedupe_key", "alert_type", "recipient",
            "subject", "status", "model_version", "error_message",
            "created_at", "sent_at",
        }
        self.assertEqual(columns, expected)

    def test_no_smtp_credential_columns_exist(self):
        columns = {column.name for column in NotificationLog.__table__.columns}
        for forbidden in ("smtp_password", "smtp_username", "password", "connection_string"):
            self.assertNotIn(forbidden, columns)

    def test_dedupe_key_column_is_unique(self):
        constraint_names = {
            getattr(constraint, "name", None) for constraint in NotificationLog.__table__.constraints
        }
        self.assertIn("uq_notification_logs_dedupe_key", constraint_names)


class NotificationApiTests(unittest.TestCase):
    """No DATABASE_URL required - checks validation and the safe-failure envelope."""

    def setUp(self):
        self.client = app.test_client()

    def test_history_rejects_invalid_status(self):
        response = self.client.get("/api/notifications/history?status=bogus")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"]["code"], "INVALID_PARAMETER")

    def test_history_rejects_invalid_pagination(self):
        response = self.client.get("/api/notifications/history?limit=not-a-number")
        self.assertEqual(response.status_code, 400)

    def test_status_and_history_never_return_raw_traceback(self):
        for path in ("/api/notifications/status", "/api/notifications/history"):
            response = self.client.get(path)
            self.assertIn(response.status_code, (200, 500), path)
            body = response.get_json()
            self.assertIsInstance(body, dict, path)
            self.assertIn("success", body, path)

    def test_status_response_never_exposes_smtp_or_recipient_fields(self):
        response = self.client.get("/api/notifications/status")
        body = response.get_json()
        raw_text = str(body).lower()
        for forbidden in ("smtp_host", "smtp_username", "smtp_password", "alert_to_email", "recipient"):
            self.assertNotIn(forbidden, raw_text)

    def test_no_route_accepts_an_arbitrary_recipient_or_sends_email(self):
        # There must be no POST/send endpoint under /api/notifications at all.
        response = self.client.post(
            "/api/notifications/send", json={"to": "attacker@example.com", "subject": "x"}
        )
        self.assertEqual(response.status_code, 404)


class LiveAlertProcessorTests(unittest.TestCase):
    """
    Requires a real DATABASE_URL pointing at Neon PostgreSQL. Exercises
    the full workflow (condition -> dedupe/cooldown -> record -> send ->
    status) with smtplib.SMTP mocked, so no real network connection or
    email is ever made by the automated test suite.
    """

    TEST_EVENT_ID = 900001

    def setUp(self):
        if not db_module.DATABASE_URL:
            self.skipTest("DATABASE_URL is not configured")
        ready, message = db_module.init_db()
        self.assertTrue(ready, message)
        self._cleanup_rows()
        self._quarantine_real_pending_anomalies()

    def tearDown(self):
        if db_module.DATABASE_URL:
            self._release_quarantined_anomalies()
            self._cleanup_rows()

    def _quarantine_real_pending_anomalies(self):
        """
        process_pending_alerts() scans every pending anomaly system-wide
        by design (see alert_processor.py) - it has no test-only filter,
        nor should it, since that global scan is exactly the behavior
        being tested. Left alone, that means these tests would process
        (and permanently mark as already-alerted) any real anomaly
        collected by ml.anomaly_detector, corrupting real application
        data as a side effect of running the test suite.

        To keep this test class isolated, every currently-pending real
        anomaly is given a temporary placeholder notification_logs row
        before each test, so find_pending_anomalies() skips it for the
        duration of the test; _release_quarantined_anomalies() removes
        the placeholder afterward, leaving real data exactly as found.
        """
        self._quarantined_dedupe_keys = []
        session = db_module.get_session()
        try:
            pending = alert_processor.find_pending_anomalies(session)
            for anomaly_result, _, _ in pending:
                dedupe_key = build_dedupe_key(anomaly_result)
                session.add(NotificationLog(
                    processed_event_id=anomaly_result.processed_event_id,
                    dedupe_key=dedupe_key,
                    alert_type="test_isolation_placeholder",
                    recipient="test-isolation@placeholder.invalid",
                    subject="Temporary placeholder - excludes real data from a live test run",
                    status="test_isolation_placeholder",
                ))
                self._quarantined_dedupe_keys.append(dedupe_key)
            session.commit()
        finally:
            session.close()

    def _release_quarantined_anomalies(self):
        if not getattr(self, "_quarantined_dedupe_keys", None):
            return
        session = db_module.get_session()
        try:
            session.query(NotificationLog).filter(
                NotificationLog.alert_type == "test_isolation_placeholder",
                NotificationLog.dedupe_key.in_(self._quarantined_dedupe_keys),
            ).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()
        self._quarantined_dedupe_keys = []

    def _cleanup_rows(self):
        session = db_module.get_session()
        try:
            processed_ids = [
                row[0] for row in session.query(ProcessedEvent.id)
                .filter(ProcessedEvent.event_id == self.TEST_EVENT_ID).all()
            ]
            if processed_ids:
                session.query(NotificationLog).filter(
                    NotificationLog.processed_event_id.in_(processed_ids)
                ).delete(synchronize_session=False)
                session.query(EventAnomalyResult).filter(
                    EventAnomalyResult.processed_event_id.in_(processed_ids)
                ).delete(synchronize_session=False)
            session.query(ProcessedEvent).filter(
                ProcessedEvent.event_id == self.TEST_EVENT_ID
            ).delete(synchronize_session=False)
            session.query(Event).filter(Event.event_id == self.TEST_EVENT_ID).delete(
                synchronize_session=False
            )
            session.commit()
        finally:
            session.close()

    def _make_anomalous_event(self, model_version="phase8_test_v1", processed_event_id=None):
        """
        Create an anomaly result for a test event.

        By default this creates a brand-new Event + ProcessedEvent pair.
        Pass an existing `processed_event_id` to instead add a second,
        distinct anomaly result (different model_version) for the SAME
        event - reusing the identity instead of inserting another Event
        row with the same (event_id, timestamp, provider, computer_name),
        which would hit the Phase 1 uq_events_identity unique constraint.
        """
        session = db_module.get_session()
        try:
            if processed_event_id is None:
                event = Event(
                    event_id=self.TEST_EVENT_ID, timestamp=dt.datetime(2026, 1, 8, 9, 0, 0),
                    provider="Phase8UnitTest", level="Warning", message="Unit test event message.",
                    log_name="UnitTest", computer_name="UNIT-TEST-PC",
                )
                session.add(event)
                session.flush()

                processed = ProcessedEvent(
                    event_ref_id=event.id, event_id=self.TEST_EVENT_ID,
                    timestamp=event.timestamp, provider=event.provider, level=event.level,
                    log_name=event.log_name, computer_name=event.computer_name,
                    severity_value=2, hour_of_day=9, day_of_week=3, is_weekend=False,
                    message_length=len(event.message), event_frequency=1, provider_frequency=1,
                )
                session.add(processed)
                session.flush()
                processed_event_id = processed.id

            anomaly = EventAnomalyResult(
                processed_event_id=processed_event_id, anomaly_score=-0.42,
                is_anomaly=True, model_version=model_version,
            )
            session.add(anomaly)
            session.commit()
            return processed_event_id
        finally:
            session.close()

    def _enabled_patches(self):
        return [
            patch.object(Config, "ALERT_ENABLED", True),
            patch.object(Config, "ALERT_LEVELS", set()),
            patch.object(Config, "ALERT_CLASSES", set()),
            patch.object(Config, "ALERT_COOLDOWN_MINUTES", 30),
            patch.object(Config, "ALERT_TO_EMAIL", "admin@example.com"),
            # send_alert_email() is mocked below in every test that uses these
            # patches, so no real SMTP connection is ever made - these values
            # only need to satisfy smtp_configured()'s presence check so the
            # mocked send path is actually reached instead of short-circuiting
            # on "SMTP is not fully configured."
            patch.object(Config, "SMTP_HOST", "smtp.example.com"),
            patch.object(Config, "SMTP_USERNAME", "alerts@example.com"),
            patch.object(Config, "SMTP_PASSWORD", "test-password"),
            patch.object(Config, "ALERT_FROM_EMAIL", "alerts@example.com"),
        ]

    def test_disabled_alerts_creates_disabled_record_without_sending(self):
        self._make_anomalous_event()
        patches = [patch.object(Config, "ALERT_ENABLED", False)] + self._enabled_patches()[1:]
        for p in patches:
            p.start()
        try:
            with patch("notifications.alert_processor.send_alert_email") as mock_send:
                outcomes = alert_processor.process_pending_alerts()
        finally:
            for p in patches:
                p.stop()

        self.assertEqual([o["status"] for o in outcomes], ["disabled"])
        mock_send.assert_not_called()

        session = db_module.get_session()
        try:
            log = session.query(NotificationLog).filter(
                NotificationLog.dedupe_key.like("anomaly:%")
            ).order_by(NotificationLog.id.desc()).first()
            self.assertIsNotNone(log)
            self.assertEqual(log.status, "disabled")
            self.assertIsNone(log.sent_at)
        finally:
            session.close()

    def test_successful_send_then_second_run_is_duplicate_not_resent(self):
        self._make_anomalous_event()
        patches = self._enabled_patches()
        for p in patches:
            p.start()
        try:
            with patch("notifications.alert_processor.send_alert_email") as mock_send:
                first_outcomes = alert_processor.process_pending_alerts()
                second_outcomes = alert_processor.process_pending_alerts()
        finally:
            for p in patches:
                p.stop()

        self.assertEqual([o["status"] for o in first_outcomes], ["sent"])
        # The anomaly already has a notification_logs row, so a second run
        # must not find it pending at all (and must not send a second email).
        self.assertEqual(second_outcomes, [])
        self.assertEqual(mock_send.call_count, 1)

    def test_cooldown_blocks_a_second_qualifying_anomaly(self):
        processed_event_id = self._make_anomalous_event(model_version="phase8_test_v1")

        patches = self._enabled_patches()
        for p in patches:
            p.start()
        try:
            with patch("notifications.alert_processor.send_alert_email") as mock_send:
                first_outcomes = alert_processor.process_pending_alerts()
                # A second, distinct anomaly result for the same event
                # (different model_version -> different dedupe_key) arriving
                # immediately after must be cooled down, not sent.
                self._make_anomalous_event(
                    model_version="phase8_test_v2", processed_event_id=processed_event_id
                )
                second_outcomes = alert_processor.process_pending_alerts()
        finally:
            for p in patches:
                p.stop()

        self.assertEqual([o["status"] for o in first_outcomes], ["sent"])
        self.assertEqual([o["status"] for o in second_outcomes], ["skipped_due_to_cooldown"])
        self.assertEqual(mock_send.call_count, 1)

    def test_smtp_failure_is_recorded_without_raising(self):
        self._make_anomalous_event()
        patches = self._enabled_patches()
        for p in patches:
            p.start()
        try:
            with patch(
                "notifications.alert_processor.send_alert_email",
                side_effect=EmailSendError("SMTP authentication failed."),
            ):
                outcomes = alert_processor.process_pending_alerts()
        finally:
            for p in patches:
                p.stop()

        self.assertEqual([o["status"] for o in outcomes], ["failed"])

        session = db_module.get_session()
        try:
            log = session.query(NotificationLog).order_by(NotificationLog.id.desc()).first()
            self.assertEqual(log.status, "failed")
            self.assertEqual(log.error_message, "SMTP authentication failed.")
            self.assertNotIn("password", log.error_message.lower())
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
