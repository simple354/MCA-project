"""
email_sender.py
Phase 8 - SMTP email construction and delivery.

Uses only Python's standard library (smtplib, email.message.EmailMessage)
- no third-party email service is introduced. All SMTP configuration
comes from Config (backend/config.py), itself sourced only from
environment variables (see .env.example); nothing here ever hardcodes,
logs, or returns a credential.

Security - untrusted event content
-----------------------------------
Windows event data (provider name, log name, message text, etc.) is
external, untrusted text collected from the machine's event logs - see
backend/collector/log_collector.py. It is inserted into the HTML email
body only after html.escape(), so it is always rendered as plain text
inside the email and never interpreted as HTML/JavaScript markup. The
plain-text part needs no escaping (it is never parsed as markup) but
still only ever contains the same event data, never injected formatting.
"""

import html
import smtplib
from email.message import EmailMessage

from config import Config

SUBJECT_PREFIX = "Security Event Alert"
MESSAGE_PREVIEW_LENGTH = 500
SMTP_TIMEOUT_SECONDS = 15


class EmailConfigError(Exception):
    """Raised when SMTP/alert configuration is incomplete."""


class EmailSendError(Exception):
    """
    Raised when SMTP delivery fails.

    Every message raised through this class is a short, fixed, safe
    description (see send_alert_email) - never the SMTP password, the
    SMTP host, or any other raw exception detail that might embed them.
    """


def smtp_configured():
    """True if enough configuration is present to attempt sending an alert."""
    return bool(
        Config.SMTP_HOST and Config.SMTP_USERNAME and Config.SMTP_PASSWORD
        and Config.ALERT_FROM_EMAIL and Config.ALERT_TO_EMAIL
    )


def build_alert_subject(processed_event):
    return f"{SUBJECT_PREFIX} — Anomalous Activity Detected (Event {processed_event.event_id})"


def build_email_context(processed_event, event, anomaly_result, predicted_class, detected_at):
    """
    Collect the plain values an alert email needs, from already-loaded
    rows - no additional querying here. event.message is the one field
    not duplicated onto ProcessedEvent, so it is read from the original
    Event row and trimmed to a short preview rather than included in full.
    """
    message = (event.message or "").strip()
    if len(message) > MESSAGE_PREVIEW_LENGTH:
        message = message[:MESSAGE_PREVIEW_LENGTH] + "..."

    return {
        "detected_at": detected_at.strftime("%Y-%m-%d %H:%M:%S"),
        "event_id": processed_event.event_id,
        "level": processed_event.level,
        "provider": processed_event.provider,
        "log_name": processed_event.log_name,
        "anomaly_status": "Anomalous" if anomaly_result.is_anomaly else "Normal",
        "anomaly_score": f"{anomaly_result.anomaly_score:.4f}",
        "predicted_class": predicted_class or "N/A",
        "model_version": anomaly_result.model_version,
        "message": message or "(no message available)",
    }


def _plain_text_body(context):
    lines = [
        "Intelligent Event Log Monitoring System",
        "Anomalous activity detected",
        "",
        f"Detection time: {context['detected_at']}",
        f"Windows Event ID: {context['event_id']}",
        f"Windows Event Level: {context['level']}",
        f"Provider: {context['provider']}",
        f"Log Name: {context['log_name']}",
        "",
        f"ML Anomaly Status: {context['anomaly_status']}",
        f"Anomaly Score: {context['anomaly_score']}",
        f"Predicted Class: {context['predicted_class']}",
        f"Model Version: {context['model_version']}",
        "",
        "Event message:",
        context["message"],
        "",
        "This event's pattern was statistically unusual to the trained "
        "detection model. This is not, by itself, a confirmed security "
        "incident - review the event in the dashboard before acting on it.",
    ]
    return "\n".join(lines)


def _html_body(context):
    safe = {key: html.escape(str(value)) for key, value in context.items()}
    return f"""\
<html>
<body style="margin:0;padding:20px;background:#f4f6f8;font-family:Segoe UI,Arial,sans-serif;color:#1f2937;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #d1d5db;border-radius:8px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:16px 20px;">
      <p style="margin:0;font-size:12px;letter-spacing:.04em;text-transform:uppercase;opacity:.8;">Intelligent Event Log Monitoring System</p>
      <h1 style="margin:6px 0 0;font-size:18px;">Anomalous Activity Detected</h1>
    </div>
    <div style="padding:20px;">
      <table style="width:100%;border-collapse:collapse;font-size:13px;">
        <tr><td style="padding:6px 0;color:#6b7280;width:42%;">Detection time</td><td style="padding:6px 0;">{safe['detected_at']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Windows Event ID</td><td style="padding:6px 0;">{safe['event_id']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Windows Event Level</td><td style="padding:6px 0;">{safe['level']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Provider</td><td style="padding:6px 0;">{safe['provider']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Log Name</td><td style="padding:6px 0;">{safe['log_name']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">ML Anomaly Status</td><td style="padding:6px 0;"><strong>{safe['anomaly_status']}</strong></td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Anomaly Score</td><td style="padding:6px 0;">{safe['anomaly_score']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Predicted Class</td><td style="padding:6px 0;">{safe['predicted_class']}</td></tr>
        <tr><td style="padding:6px 0;color:#6b7280;">Model Version</td><td style="padding:6px 0;">{safe['model_version']}</td></tr>
      </table>
      <p style="margin:16px 0 4px;color:#6b7280;font-size:12px;">Event message</p>
      <p style="margin:0;padding:10px;background:#f4f6f8;border-radius:6px;font-size:13px;white-space:pre-wrap;word-break:break-word;">{safe['message']}</p>
      <p style="margin:18px 0 0;font-size:12px;color:#6b7280;line-height:1.5;">
        This event's pattern was statistically unusual to the trained detection model.
        This is <strong>not</strong>, by itself, a confirmed security incident &mdash;
        review the event in the dashboard before acting on it.
      </p>
    </div>
  </div>
</body>
</html>"""


def build_alert_message(subject, recipient, context):
    """Build the multipart (plain text + HTML) EmailMessage for one alert."""
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = Config.ALERT_FROM_EMAIL
    message["To"] = recipient
    message.set_content(_plain_text_body(context))
    message.add_alternative(_html_body(context), subtype="html")
    return message


def send_alert_email(subject, recipient, context):
    """
    Send one alert email over SMTP (STARTTLS).

    Raises EmailConfigError if SMTP/alert configuration is incomplete -
    callers should check smtp_configured() first to avoid this on the
    normal path. Raises EmailSendError on any delivery failure, always
    with a short, fixed, safe message (see EmailSendError) - never the
    raw exception's own text, which for some SMTP errors could echo
    back connection details.
    """
    if not smtp_configured():
        raise EmailConfigError("SMTP is not fully configured.")

    message = build_alert_message(subject, recipient, context)

    try:
        with smtplib.SMTP(Config.SMTP_HOST, Config.SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS) as server:
            server.starttls()
            server.login(Config.SMTP_USERNAME, Config.SMTP_PASSWORD)
            server.send_message(message)
    except smtplib.SMTPAuthenticationError as err:
        raise EmailSendError("SMTP authentication failed.") from err
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as err:
        raise EmailSendError("The SMTP server refused the sender or recipient address.") from err
    except smtplib.SMTPConnectError as err:
        raise EmailSendError("Could not connect to the SMTP server.") from err
    except TimeoutError as err:
        raise EmailSendError("The SMTP connection timed out.") from err
    except smtplib.SMTPException as err:
        raise EmailSendError("SMTP delivery failed.") from err
    except OSError as err:
        raise EmailSendError("A network error occurred while sending the email.") from err
