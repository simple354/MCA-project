"""
SQLAlchemy ORM models.

Event holds raw collected data (Phase 1). ProcessedEvent holds cleaned
data plus engineered features (Phase 2), one row per raw event.
EventAnomalyResult holds Isolation Forest anomaly detection output
(Phase 3), one row per (processed event, model version) pair.
EventClassificationResult holds Random Forest output (Phase 4).
NotificationLog holds email alert history (Phase 8) - see
backend/notifications/alert_processor.py for how rows are produced.
"""

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Event(Base):
    """A single Windows Event Log entry collected from this machine."""

    __tablename__ = "events"
    __table_args__ = (
        # Identifies a single real Windows event. Re-collecting overlapping
        # log entries will hit this constraint instead of creating duplicates.
        UniqueConstraint(
            "event_id", "timestamp", "provider", "computer_name",
            name="uq_events_identity",
        ),
    )

    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, nullable=False)
    timestamp = Column(DateTime, nullable=False)
    provider = Column(String(255), nullable=False)
    level = Column(String(50), nullable=False)
    message = Column(Text, nullable=False)
    log_name = Column(String(100), nullable=False)
    computer_name = Column(String(255), nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class ProcessedEvent(Base):
    """
    Cleaned event data enriched with basic engineered features.

    One row per raw Event (event_ref_id is unique), so re-running the
    Phase 2 preprocessor updates the existing row for an event instead
    of creating a duplicate one.
    """

    __tablename__ = "processed_events"

    id = Column(Integer, primary_key=True)
    event_ref_id = Column(
        Integer, ForeignKey("events.id"), nullable=False, unique=True
    )

    # Cleaned copies of the original fields, kept for convenience so this
    # table can be queried on its own without always joining back to events.
    event_id = Column(Integer, nullable=False)
    timestamp = Column(DateTime, nullable=False)
    provider = Column(String(255), nullable=False)
    level = Column(String(50), nullable=False)
    log_name = Column(String(100), nullable=False)
    computer_name = Column(String(255), nullable=True)

    # Engineered features (see backend/preprocessing/feature_engineering.py).
    severity_value = Column(Integer, nullable=False)
    hour_of_day = Column(Integer, nullable=False)
    day_of_week = Column(Integer, nullable=False)  # 0 = Monday ... 6 = Sunday
    is_weekend = Column(Boolean, nullable=False)
    message_length = Column(Integer, nullable=False)
    event_frequency = Column(Integer, nullable=False)
    provider_frequency = Column(Integer, nullable=False)

    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class EventAnomalyResult(Base):
    """
    Isolation Forest anomaly detection result for one processed event.

    One row per (processed_event_id, model_version) pair, so re-running
    the same model configuration over an event updates its existing
    result instead of creating a duplicate one. Running a different
    model_version later adds new rows alongside the old ones, so results
    from different model configurations are never silently overwritten.

    is_anomaly is a boolean convenience flag derived from Isolation
    Forest's raw prediction (1 = normal, -1 = anomalous). anomaly_score
    is the model's raw decision_function() output: lower (more negative)
    values mean the model isolated that record more easily, i.e. it is
    more unusual relative to the rest of the training data. An anomaly
    flag means the event's pattern was statistically unusual to the
    model - it is not, by itself, evidence of malicious activity.
    """

    __tablename__ = "event_anomaly_results"
    __table_args__ = (
        UniqueConstraint(
            "processed_event_id", "model_version",
            name="uq_anomaly_results_identity",
        ),
    )

    id = Column(Integer, primary_key=True)
    processed_event_id = Column(
        Integer, ForeignKey("processed_events.id"), nullable=False
    )
    anomaly_score = Column(Float, nullable=False)
    is_anomaly = Column(Boolean, nullable=False)
    model_version = Column(String(50), nullable=False)
    detected_at = Column(DateTime, server_default=func.now(), nullable=False)


class EventClassificationResult(Base):
    """
    Random Forest classification result for one processed event (Phase 4).

    One row per (processed_event_id, model_version) pair, mirroring
    EventAnomalyResult's upsert-by-identity pattern. actual_class is the
    rule-based category the record was given for training/evaluation
    (see backend/ml/label_strategy.py) - a deterministic grouping of the
    event's own severity, not a manually verified security ground truth.
    predicted_class is the model's output for the same category set.
    prediction_confidence is the model's estimated probability for its
    predicted class (predict_proba) - a model estimate, not a calibrated
    real-world probability, and is left null if not meaningfully
    available. Only held-out test-set records are stored here (see
    backend/ml/event_classifier.py), so not every processed event will
    have a row.
    """

    __tablename__ = "event_classification_results"
    __table_args__ = (
        UniqueConstraint(
            "processed_event_id", "model_version",
            name="uq_classification_results_identity",
        ),
    )

    id = Column(Integer, primary_key=True)
    processed_event_id = Column(
        Integer, ForeignKey("processed_events.id"), nullable=False
    )
    actual_class = Column(String(20), nullable=True)
    predicted_class = Column(String(20), nullable=False)
    prediction_confidence = Column(Float, nullable=True)
    model_version = Column(String(50), nullable=False)
    predicted_at = Column(DateTime, server_default=func.now(), nullable=False)


class NotificationLog(Base):
    """
    Email alert history for anomalous events (Phase 8).

    dedupe_key identifies "this specific anomaly result" - it is built
    from (processed_event_id, model_version), the same pair
    EventAnomalyResult's own unique constraint already uses, rather than
    the raw Windows event_id alone (many unrelated, legitimate events
    share the same event_id - see backend/notifications/alert_policy.py).
    The unique constraint on dedupe_key guarantees one anomaly result
    can produce at most one row here, ever, which is what makes
    re-running the alert workflow safe: an anomaly result that already
    has a row is never re-evaluated.

    status is the final outcome of that one evaluation: "sent",
    "failed", "skipped_due_to_cooldown", "skipped_duplicate", or
    "disabled". error_message, when present, is always a short, safe,
    human-readable description - never an SMTP password or connection
    string (see backend/notifications/email_sender.py).
    """

    __tablename__ = "notification_logs"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_notification_logs_dedupe_key"),
    )

    id = Column(Integer, primary_key=True)
    processed_event_id = Column(
        Integer, ForeignKey("processed_events.id"), nullable=False
    )
    dedupe_key = Column(String(255), nullable=False)
    alert_type = Column(String(50), nullable=False)
    recipient = Column(String(255), nullable=False)
    subject = Column(String(255), nullable=False)
    status = Column(String(30), nullable=False)
    model_version = Column(String(50), nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    sent_at = Column(DateTime, nullable=True)
