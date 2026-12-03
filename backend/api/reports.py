"""
backend/api/reports.py

Flask endpoints for on-demand CSV/PDF event-monitoring reports
(backend/reports/). See docs/api.md for the full endpoint reference.

Reports are generated entirely in memory (see backend/reports/csv_report.py
and pdf_report.py) - no file is ever written to or read from the
server's filesystem based on a request parameter, so there is no path
for user input to reach a filesystem path at all (no path traversal,
arbitrary read/write, or execution surface to defend here).
"""

import io
import logging
from datetime import datetime

from flask import Blueprint, request, send_file

from api.responses import error
from reports.csv_report import build_csv_report
from reports.pdf_report import build_pdf_report
from reports.report_data import ReportFilterError, collect_report_data, parse_date_param

logger = logging.getLogger(__name__)

reports_bp = Blueprint("reports", __name__, url_prefix="/api/reports")

ALLOWED_SCOPES = {"all", "recent"}


def _parse_report_params(args):
    """
    Validate scope/start_date/end_date query parameters.

    Returns (scope, start_date, end_date, error_response); error_response
    is None on success.
    """
    scope = args.get("scope", "all")
    if scope not in ALLOWED_SCOPES:
        return None, None, None, error(
            "INVALID_PARAMETER", f"scope must be one of {sorted(ALLOWED_SCOPES)}.", 400
        )

    try:
        start_date = parse_date_param(args.get("start_date"), "start_date")
        end_date = parse_date_param(args.get("end_date"), "end_date")
    except ReportFilterError as filter_err:
        return None, None, None, error("INVALID_PARAMETER", str(filter_err), 400)

    return scope, start_date, end_date, None


def _collect_or_error(scope, start_date, end_date):
    """Returns (report_data, error_response); error_response is None on success."""
    try:
        return collect_report_data(scope=scope, start_date=start_date, end_date=end_date), None
    except ReportFilterError as filter_err:
        return None, error("INVALID_PARAMETER", str(filter_err), 400)
    except Exception:
        logger.exception("Failed to collect report data")
        return None, error("DATABASE_ERROR", "Could not retrieve report data.", 500)


@reports_bp.route("/events/csv", methods=["GET"])
def events_csv_report():
    """GET /api/reports/events/csv - CSV export of processed events + results."""
    scope, start_date, end_date, err = _parse_report_params(request.args)
    if err:
        return err

    report_data, err = _collect_or_error(scope, start_date, end_date)
    if err:
        return err

    try:
        csv_bytes = build_csv_report(report_data)
    except Exception:
        logger.exception("Failed to build CSV report")
        return error("REPORT_GENERATION_ERROR", "Could not generate the CSV report.", 500)

    filename = f"event_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return send_file(
        io.BytesIO(csv_bytes), mimetype="text/csv",
        as_attachment=True, download_name=filename,
    )


@reports_bp.route("/events/pdf", methods=["GET"])
def events_pdf_report():
    """GET /api/reports/events/pdf - PDF event-monitoring report."""
    scope, start_date, end_date, err = _parse_report_params(request.args)
    if err:
        return err

    report_data, err = _collect_or_error(scope, start_date, end_date)
    if err:
        return err

    try:
        pdf_bytes = build_pdf_report(report_data, generated_at=datetime.now())
    except Exception:
        logger.exception("Failed to build PDF report")
        return error("REPORT_GENERATION_ERROR", "Could not generate the PDF report.", 500)

    filename = f"event_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
    return send_file(
        io.BytesIO(pdf_bytes), mimetype="application/pdf",
        as_attachment=True, download_name=filename,
    )
