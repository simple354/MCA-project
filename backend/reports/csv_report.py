"""
csv_report.py
Phase 7 - CSV export of processed events plus their anomaly/classification
results (backend/reports/report_data.py collects the underlying data).

Generated entirely in memory (io.StringIO) - no file is ever written to
disk, so there is no server-side path for a user-supplied parameter to
reach, which removes path traversal risk for this report type entirely.
"""

import csv
import io

CSV_FIELDS = [
    "timestamp", "event_id", "provider", "level", "log_name", "computer_name",
    "anomaly_score", "is_anomaly", "predicted_class",
    "anomaly_model_version", "classification_model_version",
]


def _format_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def build_csv_report(report_data):
    """
    Build a CSV report from a report_data.py:collect_report_data() result.

    Returns UTF-8-with-BOM encoded bytes (utf-8-sig) - the same encoding
    already used elsewhere in this project (see
    backend/preprocessing/preprocessor.py) so the file opens correctly
    in Excel without a manual encoding step. Only fields that genuinely
    exist on ProcessedEvent/EventAnomalyResult/EventClassificationResult
    are included; nothing internal (database ids, credentials) is
    exposed.
    """
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS)
    writer.writeheader()

    for row in report_data["csv_rows"]:
        writer.writerow({field: _format_value(row.get(field)) for field in CSV_FIELDS})

    return buffer.getvalue().encode("utf-8-sig")
