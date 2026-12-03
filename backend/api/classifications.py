"""
backend/api/classifications.py

Read-only API for Random Forest classification results
(backend/database/models.py: EventClassificationResult, joined with
ProcessedEvent for event context - see backend/ml/event_classifier.py
for how these are produced). See docs/api.md for the full endpoint
reference and backend/ml/label_strategy.py for what predicted_class
actually means (a rule-based severity grouping, not a verified security
ground truth).

prediction_confidence is only ever what the model itself produced
(predict_proba) - never fabricated - and is passed through as null when
not available.
"""

import logging

from flask import Blueprint, request
from sqlalchemy import func

from api.pagination import parse_pagination
from api.responses import error, success
from database.db import get_session
from database.models import EventClassificationResult, ProcessedEvent

logger = logging.getLogger(__name__)

classifications_bp = Blueprint(
    "classifications", __name__, url_prefix="/api/classifications"
)

VALID_CLASSES = {"Normal", "Suspicious", "Critical"}


def _serialize(result, processed_event):
    return {
        "id": result.id,
        "processed_event_id": result.processed_event_id,
        "event_id": processed_event.event_id,
        "timestamp": (
            processed_event.timestamp.isoformat() if processed_event.timestamp else None
        ),
        "provider": processed_event.provider,
        "actual_class": result.actual_class,
        "predicted_class": result.predicted_class,
        "prediction_confidence": result.prediction_confidence,
        "model_version": result.model_version,
        "predicted_at": result.predicted_at.isoformat() if result.predicted_at else None,
    }


@classifications_bp.route("", methods=["GET"])
def list_classifications():
    """GET /api/classifications - paginated list, filterable by predicted_class."""
    page, limit, err = parse_pagination(request.args)
    if err:
        return err

    predicted_class = request.args.get("predicted_class")
    if predicted_class is not None and predicted_class not in VALID_CLASSES:
        return error(
            "INVALID_PARAMETER",
            f"predicted_class must be one of {sorted(VALID_CLASSES)}.",
            400,
        )

    session = None
    try:
        session = get_session()
        query = session.query(EventClassificationResult, ProcessedEvent).join(
            ProcessedEvent, EventClassificationResult.processed_event_id == ProcessedEvent.id
        )
        if predicted_class is not None:
            query = query.filter(EventClassificationResult.predicted_class == predicted_class)

        total = query.count()
        rows = (
            query.order_by(
                EventClassificationResult.predicted_at.desc(),
                EventClassificationResult.id.desc(),
            )
            .offset((page - 1) * limit)
            .limit(limit)
            .all()
        )
    except Exception:
        logger.exception("Failed to list classifications")
        return error("DATABASE_ERROR", "Could not retrieve classification results.", 500)
    finally:
        if session is not None:
            session.close()

    data = [_serialize(result, processed_event) for result, processed_event in rows]
    pagination = {"page": page, "limit": limit, "total": total}
    return success(data, pagination=pagination)


@classifications_bp.route("/summary", methods=["GET"])
def classifications_summary():
    """GET /api/classifications/summary - aggregated classification statistics."""
    session = None
    try:
        session = get_session()
        total = session.query(func.count(EventClassificationResult.id)).scalar() or 0
        by_class_rows = (
            session.query(
                EventClassificationResult.predicted_class,
                func.count(EventClassificationResult.id),
            )
            .group_by(EventClassificationResult.predicted_class)
            .all()
        )
        model_versions = [
            row[0]
            for row in session.query(EventClassificationResult.model_version).distinct().all()
        ]
    except Exception:
        logger.exception("Failed to summarize classifications")
        return error("DATABASE_ERROR", "Could not summarize classification results.", 500)
    finally:
        if session is not None:
            session.close()

    counts = dict(by_class_rows)
    percentages = {
        predicted_class: round((count / total * 100), 2) if total else 0.0
        for predicted_class, count in counts.items()
    }

    data = {
        "total_classified": total,
        "counts_by_class": counts,
        "percentages_by_class": percentages,
        "model_versions": model_versions,
    }
    return success(data)
