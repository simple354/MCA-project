"""
alert_policy.py
Phase 8 - alert condition policy and deduplication identity.

Deliberately separate from how an alert is delivered (see
email_sender.py) and how delivery is sequenced (see alert_processor.py),
so the "should this fire an alert at all" decision is one small,
independently testable piece.

Alert condition
----------------
Windows Event Level (Information/Warning/Error/Critical/...) and the
ML anomaly result (is_anomaly/anomaly_score/predicted_class) are
different concepts: a Warning or Error event is not automatically
anomalous, and a statistically unusual event is not automatically a
Warning or Error one. This project's alert policy is therefore based
primarily on the ML result - is_anomaly=True (see
backend/ml/anomaly_detector.py) is always required and is never
inferred from the raw Windows Event Level alone.

Config.ALERT_LEVELS/Config.ALERT_CLASSES (backend/config.py,
.env.example) let an administrator OPTIONALLY combine the ML result
with the Windows Event Level and/or the Random Forest predicted class,
e.g. "only alert on anomalies that are also Warning/Error/Critical, or
also predicted Suspicious/Critical". Left unset (the default, empty
sets), is_anomaly alone is sufficient - the policy never requires
level="Warning"/"Critical" on its own, matching the project's alert
policy requirements.
"""

from config import Config


def alert_condition_met(processed_event, anomaly_result, predicted_class=None):
    """
    Decide whether one anomaly result qualifies for an email alert.

    processed_event: a ProcessedEvent row (for its Windows Event Level).
    anomaly_result: the EventAnomalyResult row being evaluated.
    predicted_class: the latest EventClassificationResult.predicted_class
    for the same processed event, if one exists - only consulted when
    Config.ALERT_CLASSES is configured.
    """
    if not anomaly_result.is_anomaly:
        return False

    if Config.ALERT_LEVELS and processed_event.level not in Config.ALERT_LEVELS:
        return False

    if Config.ALERT_CLASSES:
        if predicted_class is None or predicted_class not in Config.ALERT_CLASSES:
            return False

    return True


def build_dedupe_key(anomaly_result):
    """
    A stable identity for "this specific anomaly result".

    Deliberately NOT based on the raw Windows event_id alone - many
    unrelated, legitimate events share the same event_id. Uses the
    anomaly result's own identity instead: (processed_event_id,
    model_version) is the same pair EventAnomalyResult's own unique
    constraint is built on (see backend/database/models.py), so it
    already identifies exactly one real anomaly detection result.
    """
    return f"anomaly:{anomaly_result.processed_event_id}:{anomaly_result.model_version}"
