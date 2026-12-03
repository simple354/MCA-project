"""
pdf_report.py
Phase 7 - PDF security/event-monitoring report generator
(backend/reports/report_data.py collects the underlying data).

Uses ReportLab's Platypus layout engine so tables wrap long text inside
their columns (via Paragraph cells) and split across pages automatically
(Table's default splitByRow behavior, with repeatRows=1 so the header
row repeats on every continued page) - no manual pagination logic is
needed to satisfy that.

Generated entirely in memory (io.BytesIO) - no file is ever written to
disk, so there is no server-side path for a user-supplied parameter to
reach, which removes path traversal risk for this report type entirely.

Terminology: see backend/reports/report_data.py's module docstring. A
detected anomaly is not a confirmed attack; a predicted_class is a model
prediction, not verified ground truth. Both caveats are printed in the
report itself, not just in code comments.
"""

import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

HEADER_COLOR = colors.HexColor("#1f2937")
ACCENT_COLOR = colors.HexColor("#0f172a")
ROW_BAND_COLOR = colors.HexColor("#f4f6f8")

_styles = getSampleStyleSheet()
_title_style = ParagraphStyle(
    "ReportTitle", parent=_styles["Title"], fontSize=18, textColor=ACCENT_COLOR,
)
_subtitle_style = ParagraphStyle(
    "ReportSubtitle", parent=_styles["Normal"], fontSize=10, textColor=colors.grey,
    alignment=TA_CENTER, spaceAfter=4,
)
_section_style = ParagraphStyle(
    "SectionHeading", parent=_styles["Heading2"], fontSize=13, textColor=ACCENT_COLOR,
    spaceBefore=14, spaceAfter=6,
)
_body_style = ParagraphStyle("ReportBody", parent=_styles["Normal"], fontSize=9, leading=12)
_note_style = ParagraphStyle(
    "ReportNote", parent=_styles["Normal"], fontSize=8, textColor=colors.grey,
    leading=11, spaceBefore=4,
)
_cell_style = ParagraphStyle("TableCell", parent=_styles["Normal"], fontSize=8, leading=10)
_header_cell_style = ParagraphStyle(
    "TableHeaderCell", parent=_styles["Normal"], fontSize=8, leading=10,
    textColor=colors.white, fontName="Helvetica-Bold",
)


def _cell(text):
    """
    Wrap a value in a Paragraph so long text wraps instead of overflowing.

    Paragraph interprets a small XML-like markup language in its input,
    so any value that ultimately comes from external, untrusted data
    (a Windows event's provider name, message text, etc.) must be
    escaped first - otherwise a value containing '<' or '&' could break
    PDF generation or be misread as formatting markup.
    """
    return Paragraph(escape("" if text is None else str(text)), _cell_style)


def _header_cell(text):
    return Paragraph(escape(str(text)), _header_cell_style)


def _format_timestamp(value):
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else "-"


def _key_value_table(pairs, col_widths=(7 * cm, 9 * cm)):
    data = [[_cell(label), _cell(value)] for label, value in pairs]
    table = Table(data, colWidths=list(col_widths))
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
        ("BACKGROUND", (0, 0), (0, -1), ROW_BAND_COLOR),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _data_table(headers, rows, col_widths, empty_message):
    if not rows:
        return Paragraph(empty_message, _note_style)

    data = [[_header_cell(h) for h in headers]] + rows
    table = Table(data, colWidths=list(col_widths), repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_COLOR),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    for row_index in range(1, len(data)):
        if row_index % 2 == 0:
            style.append(("BACKGROUND", (0, row_index), (-1, row_index), ROW_BAND_COLOR))
    table.setStyle(TableStyle(style))
    return table


def _scope_description(report_data):
    scope = report_data["scope"]
    start_date = report_data["start_date"]
    end_date = report_data["end_date"]
    if start_date or end_date:
        start_text = start_date.isoformat() if start_date else "the earliest available record"
        end_text = end_date.isoformat() if end_date else "the most recent available record"
        return f"Custom date range: {start_text} to {end_text}"
    if scope == "recent":
        return "Recent scope: the most recently processed events"
    return "All available processed events"


def build_pdf_report(report_data, generated_at):
    """
    Build a PDF report from a report_data.py:collect_report_data() result.

    generated_at: a naive datetime (local server time) - printed with an
    explicit "(local server time)" label rather than an unqualified or
    incorrectly-claimed UTC timestamp, since event timestamps collected
    by backend/collector/log_collector.py are themselves local machine
    time, not UTC.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        topMargin=1.8 * cm, bottomMargin=1.8 * cm, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
        title="Event Monitoring Report",
    )

    story = [
        Paragraph("Intelligent Event Log Monitoring System", _title_style),
        Paragraph("Security Event Monitoring Report", _subtitle_style),
        Paragraph(
            f"Generated: {generated_at.strftime('%Y-%m-%d %H:%M:%S')} (local server time)",
            _subtitle_style,
        ),
        Paragraph(f"Scope: {_scope_description(report_data)}", _subtitle_style),
        Spacer(1, 10),
    ]

    story.append(Paragraph("Summary Statistics", _section_style))
    story.append(_key_value_table([
        ("Processed events in scope", report_data["total_events"]),
        ("Events analysed for anomalies", report_data["total_analysed"]),
        ("Anomalous events detected", report_data["total_anomalies"]),
        ("Normal events", report_data["total_normal"]),
        ("Anomaly percentage", f"{report_data['anomaly_percentage']:.1f}%"),
        ("Events classified", report_data["total_classified"]),
    ]))
    story.append(Paragraph(
        "\"Anomalous\" means the event's pattern was statistically unusual to the "
        "trained Isolation Forest model relative to the rest of the analysed data - "
        "it is not, by itself, a confirmed attack or security incident.",
        _note_style,
    ))

    story.append(Paragraph("Event Severity Summary", _section_style))
    severity_rows = [
        [_cell(level), _cell(count)]
        for level, count in sorted(report_data["severity_counts"].items(), key=lambda p: -p[1])
    ]
    story.append(_data_table(
        ["Level", "Count"], severity_rows, [10 * cm, 6 * cm],
        "No processed events were available in the selected scope.",
    ))

    story.append(Paragraph("Classification Summary", _section_style))
    total_classified = report_data["total_classified"]
    classification_rows = []
    for predicted_class, count in sorted(
        report_data["classification_counts"].items(), key=lambda p: -p[1]
    ):
        pct = (count / total_classified * 100) if total_classified else 0.0
        classification_rows.append([_cell(predicted_class), _cell(count), _cell(f"{pct:.1f}%")])
    story.append(_data_table(
        ["Predicted Class", "Count", "Percentage"], classification_rows, [7 * cm, 4.5 * cm, 4.5 * cm],
        "No classification results were available in the selected scope.",
    ))
    story.append(Paragraph(
        "Predicted classes are Random Forest model predictions of a rule-based "
        "severity category (see the project's classification methodology) - they "
        "are model output, not verified ground truth.",
        _note_style,
    ))

    story.append(Paragraph("Recent Anomalous Events", _section_style))
    anomaly_rows = [
        [
            _cell(_format_timestamp(row["timestamp"])), _cell(row["event_id"]),
            _cell(row["provider"]), _cell(row["level"]),
            _cell(f"{row['anomaly_score']:.4f}"), _cell(row["model_version"]),
        ]
        for row in report_data["recent_anomalies"]
    ]
    story.append(_data_table(
        ["Timestamp", "Event ID", "Provider", "Severity", "Anomaly Score", "Model Version"],
        anomaly_rows, [3.2 * cm, 2 * cm, 4 * cm, 2.3 * cm, 2.8 * cm, 2.7 * cm],
        "No anomalous events were detected in the selected dataset.",
    ))

    story.append(Paragraph("Recent Classified Events", _section_style))
    classification_detail_rows = []
    for row in report_data["recent_classifications"]:
        confidence = (
            f"{row['prediction_confidence'] * 100:.1f}%"
            if row["prediction_confidence"] is not None else "N/A"
        )
        classification_detail_rows.append([
            _cell(_format_timestamp(row["timestamp"])), _cell(row["event_id"]),
            _cell(row["provider"]), _cell(row["predicted_class"]),
            _cell(confidence), _cell(row["model_version"]),
        ])
    story.append(_data_table(
        ["Timestamp", "Event ID", "Provider", "Predicted Class", "Confidence", "Model Version"],
        classification_detail_rows, [3.2 * cm, 2 * cm, 4 * cm, 2.6 * cm, 2.2 * cm, 2.7 * cm],
        "No classification results were available in the selected dataset.",
    ))

    story.append(Paragraph("Model Information", _section_style))
    model_rows = [
        ("Isolation Forest model version(s)", ", ".join(report_data["anomaly_model_versions"]) or "N/A"),
        ("Random Forest model version(s)", ", ".join(report_data["classification_model_versions"]) or "N/A"),
        ("Events analysed by Isolation Forest", report_data["total_analysed"]),
        ("Events analysed by Random Forest", report_data["total_classified"]),
    ]
    story.append(_key_value_table(model_rows))
    story.append(Paragraph(
        "Model figures reflect this project's own evaluation on its own dataset "
        "(see the project documentation for evaluation details) and are not a "
        "claim of validated real-world detection accuracy.",
        _note_style,
    ))

    story.append(Paragraph("Email Alert Summary", _section_style))
    story.append(_key_value_table([
        ("Alerts sent", report_data["alerts_sent"]),
        ("Alerts failed", report_data["alerts_failed"]),
        (
            "Latest alert sent",
            _format_timestamp(report_data["latest_alert_at"]) if report_data["latest_alert_at"] else "N/A",
        ),
    ]))
    story.append(Paragraph(
        "Figures only - no SMTP configuration or recipient address is included "
        "in this report. See the dashboard for full alert history.",
        _note_style,
    ))

    doc.build(story)
    return buffer.getvalue()
