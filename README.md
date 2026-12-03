# Intelligent Systems for Event Log Generation and Reporting

## Purpose

This project collects Windows Event Log data, cleans it, engineers a
small set of explainable features, and applies two machine learning
models - Isolation Forest for anomaly detection and Random Forest for
event classification. Results are exposed through a REST API and a
glassmorphism-styled web dashboard, can be exported as CSV/PDF reports,
and can trigger email alerts when an anomaly is detected.

## Problem Statement

Windows systems continuously generate event log data (System and
Application logs) that records what happened on the machine - service
changes, driver issues, application failures, and routine operation
alike. In practice this data is rarely reviewed: there is a lot of it,
it is not aggregated anywhere queryable, and nothing on a typical
machine distinguishes a routine Warning from a pattern that is actually
unusual for that machine. This project addresses that gap by
collecting the data, storing it centrally, and applying statistical/
machine-learning analysis to surface events worth a closer look,
instead of leaving a human to scroll through the raw Event Viewer.

## Objectives

1. Collect real Windows Event Log data programmatically instead of
   relying on manual inspection of the Event Viewer.
2. Clean and validate that data, and derive a small set of explainable
   numeric features from it.
3. Store the raw data and every derived result centrally (Neon
   PostgreSQL), so later stages, the API, and reporting all read from
   one consistent source of truth.
4. Apply an unsupervised model (Isolation Forest) to flag statistically
   unusual events without needing manually labelled training data.
5. Apply a supervised model (Random Forest) to classify events into a
   simple, explainable severity grouping, and evaluate it honestly on a
   held-out test split.
6. Expose every stage's results through a documented REST API.
7. Present the results in a web dashboard that a non-technical viewer
   can read.
8. Allow the current state to be exported as CSV/PDF reports.
9. Optionally notify an administrator by email when an anomaly is
   detected, without spamming or duplicating alerts.

## Domain

This project sits at the intersection of **system/security event
monitoring** and **applied machine learning**. It is explicitly scoped
as a monitoring and triage aid, not an intrusion detection or antivirus
product: it never claims to detect "attacks," "viruses," or "hacks" -
see Limitations below and the caveats repeated throughout
`backend/ml/` and the API responses themselves.

## Methodology

The project follows one linear pipeline, built and verified phase by
phase (event collection -> preprocessing -> feature engineering ->
storage -> unsupervised anomaly detection -> supervised classification
-> API -> dashboard -> reporting -> notifications), with each phase's
automated tests written alongside it rather than after the fact. Every
stage persists its output to the database before the next stage reads
it, so each stage can be re-run independently and inspected on its own.
See Architecture below for the exact pipeline and the per-stage
sections further down for what each one actually does.

## Architecture

The system is a single linear pipeline, end to end:

```
Windows Event Viewer
        |
Event Collector            (backend/collector/)
        |
Preprocessing              (backend/preprocessing/)
        |
Feature Engineering         (backend/preprocessing/feature_engineering.py)
        |
Neon PostgreSQL              (backend/database/)
        |
Isolation Forest             (backend/ml/anomaly_detector.py)
        |
Random Forest                (backend/ml/event_classifier.py)
        |
Flask REST API                (backend/api/)
        |
Glassmorphism Dashboard        (frontend/)
        |
CSV/PDF Reports                 (backend/reports/)
        |
Email Alerts                     (backend/notifications/)
```

Each stage reads from the database and writes back to it; nothing is
passed between stages in memory only, so any stage can be re-run on its
own against whatever is currently stored.

## Technology Stack

- **Backend:** Python, Flask
- **Database:** PostgreSQL (hosted on Neon)
- **Database access:** SQLAlchemy
- **Data processing:** Pandas
- **Machine learning:** Scikit-learn (Isolation Forest for anomaly
  detection, Random Forest for event classification)
- **Frontend:** HTML, CSS, JavaScript, Chart.js
- **Event log collection:** pywin32 (Windows Event Log API)
- **PDF reports:** ReportLab
- **Email notifications:** SMTP (Python standard library)

## Database

SQLAlchemy models (`backend/database/models.py`) store each pipeline
stage's output in its own table:

| Table | Populated by | Contents |
| --- | --- | --- |
| `events` | Event Collector | Raw Windows event records |
| `processed_events` | Preprocessing | Cleaned fields + engineered features |
| `event_anomaly_results` | Isolation Forest | Anomaly score / flag per event |
| `event_classification_results` | Random Forest | Predicted severity category per event |
| `notification_logs` | Email Alerts | Alert delivery history |

Duplicate protection is enforced with database-level unique constraints
(a real Windows event is identified by `event_id` + `timestamp` +
`provider` + `computer_name`, never by `event_id` alone), so re-running
any stage over overlapping data updates existing rows instead of
creating duplicates. See `backend/database/db.py` for the connection
setup and `--init`/`--verify` CLI helpers.

## Event Collection

`backend/collector/log_collector.py` reads the most recent entries from
the Windows `System` and `Application` logs via the classic Windows
Event Log API, extracting event ID, timestamp, provider, the original
Windows Event Level (Information/Warning/Error/Audit Success/Audit
Failure), the log name, the computer name, and the message text. Raw
events are saved to `data/raw/events.csv`, cleaned, saved again to
`data/processed/cleaned_events.csv`, and stored in the `events` table.

Run from `backend/`:

```
python -m collector.log_collector
```

## Preprocessing

`backend/preprocessing/` validates and cleans every raw event currently
in the database (`preprocessor.py`), normalizing event levels against a
known vocabulary, trimming text fields, and handling missing values
explicitly rather than silently - a record is only excluded when a
required field is genuinely missing, and excluded records are written
to `data/processed/excluded_events.csv` with the reason. Valid records
then get a small set of explainable features
(`feature_engineering.py`): a numeric severity value, hour of day, day
of week, weekend flag, message length, and cumulative event/provider
frequency counts (computed in timestamp order, so no feature depends on
data that had not happened yet).

Run from `backend/`:

```
python -m preprocessing.preprocessor
```

## Isolation Forest (Anomaly Detection)

`backend/ml/anomaly_detector.py` trains an unsupervised Isolation
Forest on the engineered features and scores every processed event.
Each event gets `is_anomaly` (a boolean flag) and `anomaly_score` (the
model's raw `decision_function()` output). An anomaly flag means the
event's pattern was statistically unusual relative to the rest of the
dataset the model trained on - it is not, by itself, evidence of an
attack or a confirmed security incident. Because there is no labelled
ground truth, only descriptive statistics are reported (counts, anomaly
percentage, score distribution), not supervised metrics.

Run from `backend/`:

```
python -m ml.anomaly_detector
```

## Random Forest (Event Classification)

`backend/ml/event_classifier.py` trains a supervised Random Forest
against a deterministic, rule-based target label derived only from each
event's own severity (`backend/ml/label_strategy.py`:
Normal/Suspicious/Critical). The label's source field (`severity_value`)
is excluded from the model's input features to avoid leaking the
answer into training. The model is evaluated on a held-out test split
and only the test-set predictions are stored, alongside the model's own
`predict_proba` confidence. Reported accuracy/precision/recall/F1
describe how well the model reproduces the rule-based label on this
dataset - not a claim of real-world detection accuracy.

Run from `backend/`:

```
python -m ml.event_classifier
```

## Flask REST API

A read-only JSON API (`backend/api/`) exposes every stage's results
behind a consistent response envelope
(`{"success": true, "data": ...}` / `{"success": false, "error": {...}}`).
See `docs/api.md` for the full endpoint reference, including
`/api/events`, `/api/anomalies`, `/api/classifications`,
`/api/dashboard/summary`, `/api/reports/events/csv`,
`/api/reports/events/pdf`, `/api/notifications/status`, and
`/api/notifications/history`.

## Dashboard

The frontend (`frontend/templates/index.html`,
`frontend/static/`) is a single-page dashboard served by the same Flask
application - summary cards, event/anomaly/classification charts
(Chart.js), recent-activity tables, report downloads, and notification
history, refreshed on load and on demand. All data from the backend is
rendered with `textContent`, never `innerHTML`, since event log content
is external, untrusted text.

## Reporting

`backend/reports/` builds CSV and PDF event-monitoring reports entirely
in memory (no file is ever written to or read from disk), using the
same database aggregation queries as the dashboard so the figures match
by construction unless a date range or scope filter is explicitly
applied. PDF generation uses ReportLab; both formats escape untrusted
event content before rendering it.

## Email Notifications

`backend/notifications/` evaluates every new anomaly result against a
configurable alert policy (`is_anomaly=True` is always required; the
raw Windows Event Level and the Random Forest predicted class can
optionally narrow the policy further). A qualifying anomaly gets exactly
one notification record, ever, with deduplication and a configurable
cooldown period enforced before another email is actually sent.
Alerting is disabled by default (`ALERT_ENABLED=false`) and SMTP
configuration is read only from environment variables - never
hardcoded, logged, or exposed through the API.

## Project Structure

```
backend/
    app.py              Flask application entry point
    config.py           Configuration loaded from environment variables
    api/                 Read-only REST API blueprints
    collector/           Windows Event Log collection
    preprocessing/        Data cleaning and feature engineering
    database/             SQLAlchemy engine, session and models
    ml/                   Isolation Forest and Random Forest models
    reports/               CSV/PDF report generation
    notifications/          Email alert workflow
frontend/
    templates/            HTML templates
    static/                CSS and JavaScript
data/
    raw/                   Raw collected event data
    processed/              Cleaned/processed event data
tests/                      Automated tests
docs/                       Project documentation
```

## Setup

### 1. Create a virtual environment

```
python -m venv venv
venv\Scripts\activate
```

### 2. Install dependencies

```
pip install -r requirements.txt
```

### 3. Configure environment variables

Copy `.env.example` to `.env` and fill in your Neon PostgreSQL connection
string:

```
copy .env.example .env
```

Edit `.env` and set at minimum:

```
DATABASE_URL=postgresql+psycopg://username:password@host/database?sslmode=require
```

All other variables (Isolation Forest/Random Forest tuning, SMTP/email
alert configuration, `FLASK_DEBUG`) are optional and documented with
their defaults in `.env.example`. Never commit `.env` or a real
database password/SMTP credential to the repository.

### 4. Run the pipeline

From `backend/`, in order (each stage reads from the database, so later
stages need earlier ones to have run at least once):

```
python -m collector.log_collector
python -m preprocessing.preprocessor
python -m ml.anomaly_detector
python -m ml.event_classifier
```

### 5. Run the Flask application

```
cd backend
python app.py
```

The server starts at `http://127.0.0.1:5000/` and serves both the
dashboard (`/`) and the API (`/api/...`).

### 6. Test the health endpoint

```
http://127.0.0.1:5000/api/health
```

Expected response:

```json
{
    "status": "ok",
    "service": "intelligent-event-log-system"
}
```

A database connectivity check is available at
`http://127.0.0.1:5000/api/db-check` once `DATABASE_URL` is configured.

## Testing

Run the full automated test suite from the project root:

```
python -m unittest discover -s tests -v
```

Tests covering database-backed behavior are skipped automatically (and
reported as skipped, not failed) when `DATABASE_URL` is not configured,
so the suite always runs. To exercise the notification system without
risking a real email, use:

```
python -m notifications.test_notification            # configuration check only
python -m notifications.test_notification --dry-run    # preview pending alerts
python -m notifications.test_notification --send-real-email  # sends one real test email
```

## Limitations

- **Windows-only collection**: the collector uses the Windows Event Log
  API (`pywin32`); it cannot run on Linux/macOS and does not collect
  from any other log source.
- **No manually verified ground truth**: there is no human-labelled
  "this event really was malicious" dataset. The Random Forest target
  is a deterministic, rule-based grouping of the event's own severity
  (`backend/ml/label_strategy.py`), not a security verdict, and its
  accuracy/precision/recall/F1 describe only how well the model
  reproduces that rule-based label on this dataset's held-out test
  split - not real-world detection accuracy.
- **An anomaly is not a confirmed incident**: Isolation Forest flags an
  event as statistically unusual relative to the rest of the dataset it
  was trained on. This is never, by itself, evidence of an attack, a
  virus, or a confirmed security incident - a human still has to review
  it. The Windows Event Level (Information/Warning/Error/...) and the
  ML anomaly/classification results are deliberately kept as two
  separate concepts throughout this project; a Warning or Error event
  is not automatically anomalous, and an anomalous event is not
  automatically a Warning, Error, or "Critical" classification.
- **Academic-scale dataset**: this project is developed and evaluated
  against the event volume one development machine produces, not a
  production fleet. Model behavior (especially Random Forest's
  cross-validation, which needs at least 5 samples in the smallest
  class) depends on having enough data in each category; with very
  little data some evaluation steps are skipped and clearly reported as
  skipped rather than faked.
- **Email alerts require configuration**: notifications are disabled
  by default and need a real SMTP account (`.env.example`) to actually
  send; without it the system still runs the full alert decision logic
  and records the outcome, it simply cannot deliver the email.
- **No authentication**: the API and dashboard have no login - they
  are built to run on a single trusted machine/network, not to be
  exposed on the public internet as-is.

## Future Scope

- Add a proper user authentication layer if the dashboard/API ever need
  to be exposed beyond a single trusted machine.
- Collect from additional Windows logs (e.g. Security, Setup) once
  the corresponding access/permission handling is designed and tested.
- Build a small manually-labelled evaluation set over time to measure
  the classifier against genuine ground truth, not only the rule-based
  label used today.
- Add historical trend views (e.g. anomaly rate over weeks/months) once
  enough real data has accumulated to make that meaningful.
