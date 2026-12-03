"""
Application configuration.

Values are read from environment variables (see .env.example) so that
no credentials are ever hardcoded in the source code.
"""

import os

from dotenv import load_dotenv

load_dotenv()


class Config:
    """Configuration values used by the Flask application."""

    DATABASE_URL = os.environ.get("DATABASE_URL")

    # Isolation Forest configuration (Phase 3 anomaly detection).
    # Defaults are standard, widely-used starting points for an
    # unsupervised anomaly detection prototype, not arbitrary guesses:
    #   - MODEL_CONTAMINATION: expected proportion of anomalous records
    #     in the data. 0.1 (10%) is scikit-learn's own historical default
    #     for IsolationForest and a reasonable starting assumption when
    #     no labelled data exists to estimate the true anomaly rate.
    #   - MODEL_ESTIMATORS: number of isolation trees in the forest.
    #     100 is scikit-learn's default and is enough for stable scores
    #     on a dataset of this size without excessive training time.
    #   - MODEL_RANDOM_STATE: fixed seed so training/predictions are
    #     reproducible between runs.
    MODEL_CONTAMINATION = float(os.environ.get("MODEL_CONTAMINATION", 0.1))
    MODEL_ESTIMATORS = int(os.environ.get("MODEL_ESTIMATORS", 100))
    MODEL_RANDOM_STATE = int(os.environ.get("MODEL_RANDOM_STATE", 42))

    # Random Forest configuration (Phase 4 event classification).
    # MODEL_RANDOM_STATE (above) is reused for the split and the forest,
    # so both phases' models are reproducible from one seed.
    #   - RF_ESTIMATORS: number of trees; 100 matches scikit-learn's own
    #     default and Phase 3's forest size - stable predictions without
    #     long training times on a small academic dataset.
    #   - RF_MAX_DEPTH: capping tree depth reduces overfitting risk on a
    #     small dataset while keeping trees shallow enough to stay
    #     explainable. Set RF_MAX_DEPTH="" to remove the cap (scikit-
    #     learn's own default of unlimited depth).
    #   - RF_CLASS_WEIGHT: "balanced" reweights classes inversely to
    #     their frequency, a standard scikit-learn option, so a dominant
    #     class does not dominate training. Set RF_CLASS_WEIGHT="none"
    #     to disable.
    RF_ESTIMATORS = int(os.environ.get("RF_ESTIMATORS", 100))
    _rf_max_depth = os.environ.get("RF_MAX_DEPTH", "10")
    RF_MAX_DEPTH = int(_rf_max_depth) if _rf_max_depth else None
    _rf_class_weight = os.environ.get("RF_CLASS_WEIGHT", "balanced")
    RF_CLASS_WEIGHT = None if _rf_class_weight.lower() in ("none", "") else _rf_class_weight

    # Email alert/notification configuration (Phase 8).
    # Every value here comes only from environment variables - never
    # hardcoded - so SMTP_PASSWORD in particular is never committed to
    # source control (see .env.example). SMTP_USERNAME/SMTP_PASSWORD
    # have no default, so a deployment that never configured them simply
    # fails smtp_configured() checks (alerts cannot be sent) instead of
    # silently using a guessed value.
    SMTP_HOST = os.environ.get("SMTP_HOST")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
    SMTP_USERNAME = os.environ.get("SMTP_USERNAME")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD")
    ALERT_FROM_EMAIL = os.environ.get("ALERT_FROM_EMAIL")
    ALERT_TO_EMAIL = os.environ.get("ALERT_TO_EMAIL")

    # ALERT_ENABLED defaults to "false" - alerts must be explicitly
    # turned on by an administrator rather than firing the first time
    # SMTP settings happen to be present.
    ALERT_ENABLED = os.environ.get("ALERT_ENABLED", "false").strip().lower() in (
        "1", "true", "yes",
    )

    # How long to wait after one successfully sent alert before another
    # is allowed to go out, regardless of how many anomalies qualify in
    # that window - the project's deliberately simple rate limit (see
    # backend/notifications/alert_processor.py).
    ALERT_COOLDOWN_MINUTES = int(os.environ.get("ALERT_COOLDOWN_MINUTES", 30))

    # Alert condition policy (see backend/notifications/alert_policy.py).
    # is_anomaly=True (the Isolation Forest result) is always required
    # and is never inferred from the Windows Event Level - the two are
    # different concepts. ALERT_LEVELS/ALERT_CLASSES let an
    # administrator OPTIONALLY narrow the policy further with a
    # comma-separated list (e.g. ALERT_LEVELS="Warning,Error,Critical").
    # Left unset (the default, empty set), is_anomaly alone triggers an
    # alert - no extra restriction is applied.
    _alert_levels = os.environ.get("ALERT_LEVELS", "")
    ALERT_LEVELS = {level.strip() for level in _alert_levels.split(",") if level.strip()}
    _alert_classes = os.environ.get("ALERT_CLASSES", "")
    ALERT_CLASSES = {cls.strip() for cls in _alert_classes.split(",") if cls.strip()}

    # Dynamic/live monitoring: how often (in seconds) the standalone
    # continuous scheduler (backend/scheduler.py) runs the collector and
    # checks for new events. This does NOT control how often Isolation
    # Forest/Random Forest retrain - see backend/scheduler.py, which only
    # re-runs those two (expensive) stages when new events were actually
    # found, never unconditionally on every cycle.
    PIPELINE_INTERVAL_SECONDS = int(os.environ.get("PIPELINE_INTERVAL_SECONDS", 60))
