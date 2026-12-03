# Viva Notes (Private Project Tracking)

This file is for personal project tracking and viva preparation only.
It is not referenced by the application and is not part of the
project's public documentation (see `README.md` and `docs/api.md` for
that). Nothing here should be read aloud verbatim in a viva - it is a
set of talking points to prepare from.

## 1. Why this project was selected

Windows machines generate a continuous stream of event log data that
almost nobody reviews in practice - the Event Viewer is hard to search,
there is no aggregation across time, and nothing on a stock machine
distinguishes a routine Warning from a pattern that is actually unusual
for that machine. This project turns that raw log data into something
queryable and analysed, combining a practical systems topic (log
collection and storage) with applied machine learning (anomaly
detection and classification) and a full presentation layer (API,
dashboard, reports, alerts) - broad enough to demonstrate an end-to-end
system, not just a model notebook.

## 2. Problem being solved

Manually reviewing Windows Event Logs does not scale: there is too much
data, no central store, and no automated way to flag events whose
pattern (severity, timing, frequency) is unusual relative to the rest
of the machine's activity. This project automates collection, cleaning,
feature extraction, unsupervised anomaly detection, supervised
classification, and presentation of that data, so a reviewer sees a
short, prioritised list instead of a raw log stream.

## 3. Existing system

Today, the "existing system" on a typical Windows machine is the
built-in Event Viewer: a per-machine, point-in-time, manually-searched
log viewer with no persistence beyond the local log files, no
statistical analysis, no dashboard, and no alerting.

## 4. Proposed system

A pipeline that collects events from the Event Viewer's own logs via
the Windows Event Log API, stores them centrally in PostgreSQL,
engineers a small set of explainable features, runs an unsupervised
Isolation Forest to flag statistically unusual events and a supervised
Random Forest to classify events into a rule-based severity grouping,
exposes all of it through a REST API, presents it on a dashboard, and
can export it as CSV/PDF or alert by email.

## 5. System architecture

```
Windows Event Viewer -> Event Collector -> Preprocessing ->
Feature Engineering -> Neon PostgreSQL -> Isolation Forest ->
Random Forest -> Flask REST API -> Dashboard -> CSV/PDF Reports ->
Email Alerts
```

Every stage reads from and writes back to the database - nothing is
passed between stages only in memory - so any stage can be re-run
independently against whatever is currently stored. See `README.md`
("Architecture") for the same diagram with each stage's source
location.

## 6. Event collection

`backend/collector/log_collector.py` uses the classic Windows Event Log
API (via `pywin32`: `win32evtlog`, `win32evtlogutil`) to read the most
recent entries from the `System` and `Application` logs. For each
record it extracts: event ID (masked to the real 16-bit ID, discarding
the qualifier bits Windows packs into the upper bits), timestamp,
provider (source), the original Windows Event Level, the log name, the
computer name, and a formatted message (falling back to a safe
placeholder if the message cannot be resolved, never left empty).
Access errors on a given log (e.g. a log that needs elevated
privileges) are caught and reported per-log, without stopping
collection of the other configured logs.

## 7. Windows Event Levels

The classic Event Log API only ever produces one of: Information,
Warning, Error, Audit Success, Audit Failure (there is no "Critical"
level at this API) - anything else is normalized to "Unknown". This is
the event's **own, original** severity as recorded by Windows, and it
is a completely separate concept from the ML results:

- Windows Event Level: what Windows itself recorded for this event.
- `is_anomaly`/`anomaly_score`: Isolation Forest's statistical
  unusualness judgement, learned only from this dataset's own patterns.
- `predicted_class` (Normal/Suspicious/Critical): Random Forest's
  prediction of a rule-based label *derived from* severity, not an
  independent judgement of the raw Windows level.

The project never silently maps a Windows level onto an ML conclusion
(e.g. "Warning -> Suspicious" is not an assumption baked into the
code) - the Random Forest actually predicts the category from the
*other* engineered features (time, frequency, message length), with
`severity_value` deliberately excluded as a feature because it is the
category label's own source.

## 8. Preprocessing

`backend/preprocessing/validation.py` and `clean_events.py` trim
whitespace, normalize event levels against the known vocabulary above,
fill a missing message with an explicit placeholder (never silently
dropped), standardize timestamps, and detect duplicates using the same
identity key as the database's own unique constraint
(`event_id` + `timestamp` + `provider` + `computer_name` - never
`event_id` alone, since the same event type legitimately repeats).
Records missing a genuinely required field are excluded and the reason
is written to `data/processed/excluded_events.csv`, never silently
dropped.

## 9. Feature engineering

`backend/preprocessing/feature_engineering.py` turns cleaned fields
into seven numeric features: `severity_value` (Information/Audit
Success=1, Warning=2, Error/Audit Failure=3, Unknown=0), `hour_of_day`,
`day_of_week`, `is_weekend`, `message_length`, and two cumulative,
timestamp-ordered counts - `event_frequency` (how many times this
exact event type has occurred so far) and `provider_frequency` (how
many times this provider has logged so far). The frequency features
are deliberately cumulative-to-date, not totals across the whole
dataset, so no feature depends on data that had not happened yet at
the time of that event (no data leakage into the future).

## 10. Isolation Forest

An unsupervised anomaly detector (`sklearn.ensemble.IsolationForest`,
`backend/ml/anomaly_detector.py`). It builds a forest of random
partition trees; records that get isolated in fewer splits are
considered more unusual. Output per event: `is_anomaly` (boolean,
derived from the raw -1/1 prediction) and `anomaly_score` (the raw
`decision_function()` value - lower/more negative is more unusual).

## 11. Why Isolation Forest is used

There is no manually labelled "this event was/was not anomalous"
dataset for this project, and inventing one would be dishonest.
Isolation Forest is one of the standard unsupervised choices for this
exact situation: it needs no labels, scales well to a numeric feature
set like this one, and gives both a binary flag and a continuous score
to rank results by.

## 12. Random Forest

A supervised classifier (`sklearn.ensemble.RandomForestClassifier`,
`backend/ml/event_classifier.py`) trained against a deterministic,
rule-based target label derived only from `severity_value`
(`backend/ml/label_strategy.py`: 1->Normal, 2->Suspicious,
3->Critical; Unknown excluded). `severity_value` itself is excluded
from the model's input features (it is the label's own source -
including it would leak the answer). Trained on a stratified
train/test split (plain random split if a class has fewer than 2
samples), evaluated on the held-out test split only, with
cross-validation reported separately when the smallest class has at
least 5 samples. Only test-set predictions, with the model's own
`predict_proba` confidence, are stored.

## 13. Why Random Forest is used

Random Forest is a standard, well-understood supervised classifier
that handles a small, mixed-scale numeric feature set well, is
reasonably robust to overfitting via averaging many trees, and exposes
feature importances - useful for explaining *which* engineered
features actually drove a prediction, which matters for a project that
is explicitly trying to stay explainable rather than being a black box.

## 14. Difference between anomaly detection and classification

Anomaly detection (Isolation Forest) is **unsupervised**: it has no
target label and only judges "how statistically unusual is this record
relative to the rest of the data." Classification (Random Forest) is
**supervised**: it is trained against an explicit target label (here,
the rule-based severity grouping) and learns to predict that specific
label for new records. The two models are also kept functionally
independent in this project - the classifier never uses the anomaly
detector's output as a feature or label, and the anomaly detector never
uses the classifier's category.

## 15. PostgreSQL/Neon

PostgreSQL is a mature, free, standard relational database with strong
constraint/transaction guarantees - exactly what is needed here to
enforce the project's duplicate-prevention identity keys at the
database level, not just in application code. Neon provides a managed,
serverless Postgres instance, removing the need to install/operate a
local database server for an academic project.

## 16. Flask

Flask is a lightweight Python web framework, a natural fit here since
the rest of the pipeline (pandas, scikit-learn, SQLAlchemy) is already
Python - no second language/runtime is needed to serve the API and the
dashboard's templates/static files from the same process.

## 17. Dashboard

A single HTML page (`frontend/templates/index.html`) with Chart.js
charts and plain JavaScript (`frontend/static/js/api.js`, `app.js`)
calling the REST API. Every dynamic value is inserted with
`textContent`, never `innerHTML`, because Windows event message text is
external, untrusted data.

## 18. Reporting

CSV and PDF exports (`backend/reports/`) are built entirely in memory
(`io.StringIO`/`io.BytesIO`) from the exact same database aggregation
queries the dashboard's summary endpoints use, so the numbers match by
construction unless a date range/scope filter is deliberately applied.
PDF generation uses ReportLab; both formats escape untrusted event
content before including it.

## 19. Email alerts

`backend/notifications/` evaluates every new anomaly result against a
policy that always requires `is_anomaly=True` (never inferred from the
raw Windows level alone), can optionally be narrowed further by level
or predicted class, and is deduplicated so each anomaly result produces
at most one notification record ever, plus a configurable cooldown so
at most one email actually goes out within that window regardless of
how many anomalies qualify. Disabled by default; SMTP configuration is
environment-only.

## 20. Security considerations

- No hardcoded credentials anywhere; `DATABASE_URL`/SMTP come only from
  environment variables, and `.env` is gitignored.
- SQL goes only through SQLAlchemy's ORM/parameter binding - no raw
  string-built queries.
- All API error responses use a fixed, safe envelope - no stack traces,
  connection strings, or filesystem paths are ever returned to a client.
- Reports are generated entirely in memory - no filesystem path is ever
  derived from a request parameter, which removes path traversal as a
  concern for that feature entirely.
- Event message text (external, untrusted) is HTML-escaped before
  being placed into emails or PDFs, and inserted with `textContent`
  (never `innerHTML`) on the dashboard.
- The notification API is read-only; there is no endpoint anywhere in
  the project that accepts an arbitrary recipient and sends an email.
- The Flask app's debug mode is off by default (`FLASK_DEBUG`,
  defaulting to `false`) so the interactive debugger is never active
  unless explicitly enabled.

## 21. Limitations

See `README.md`'s "Limitations" section - summarized: Windows-only
collection, no manually verified security ground truth (the
classification label is rule-based), an anomaly flag is not a confirmed
incident, academic-scale dataset, email alerts need real SMTP
configuration to actually deliver, and there is no authentication layer
on the API/dashboard.

## 22. Future scope

See `README.md`'s "Future Scope" section - summarized: authentication
if ever exposed beyond a trusted machine, collecting from additional
Windows logs, building a genuinely labelled evaluation set over time,
and historical trend views once enough real data accumulates.
