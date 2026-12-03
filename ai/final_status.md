# Final Project Status (Private Project Tracking)

Private project tracking only - not referenced by the application.
Written at the end of Phase 10 (final validation phase). Reflects the
actual state of the project in the development environment used for
Phases 9-10, where no `DATABASE_URL` was configured (no `.env` file
exists and the user chose, when asked in Phase 9, to proceed without
providing one). Every status below is phrased to make clear what was
actually run/observed vs. what is implemented-but-unverified-live, per
Phase 10's instruction never to mark something as working without
testing it.

## Final feature checklist

| Feature | Status | Basis |
| --- | --- | --- |
| Windows event collection | **Working** | Live-tested: `read_log()`/`collect_events()` called directly against the real local Windows System log, returned real event records; `tests/test_live_collection.py` (6 tests) passes against real data. |
| Event level extraction | **Working** | Covered by the same live test above plus `tests/test_collector.py` (fake-record unit tests); levels correctly normalized to the known Windows vocabulary. |
| Event preprocessing | **Partially working** | `tests/test_preprocessing.py`, `tests/test_validation.py` pass (cleaning, normalization, duplicate detection, missing-field handling, all unit-tested). Running `preprocessing.preprocessor` end-to-end against real stored events was not possible (no database). |
| Feature engineering | **Partially working** | `tests/test_feature_engineering.py` passes (feature values verified against hand-computed expectations). Not run against a real, full processed dataset (no database). |
| Database storage | **Partially working** | Schema, unique constraints, and upsert/insert logic reviewed in full and covered by `tests/test_database.py`'s non-live model tests. Live inserts/upserts against real Neon PostgreSQL were not exercised - `DATABASE_URL` is not configured in this environment. |
| Isolation Forest anomaly detection | **Partially working** | `tests/test_anomaly_detector.py` passes against synthetic feature data. `python -m ml.anomaly_detector` was run directly and confirmed to fail cleanly (clear message, exit code 1, no traceback) without a database. Full training/scoring/storage against real collected events was not run. |
| Random Forest classification | **Partially working** | `tests/test_event_classifier.py` passes against synthetic labelled data. `python -m ml.event_classifier` confirmed to fail cleanly without a database. Full training/evaluation/storage against real data was not run. |
| Flask API | **Working** | Live-tested: all 14 documented endpoints (`docs/api.md`) return the expected status/shape - `/api/health` 200, `/api/db-check` 503 with a safe message, every database-backed route returns a clean `DATABASE_ERROR`/500 JSON body with no stack trace. Live retrieval of real stored data was not tested (no database). |
| Dashboard | **Partially working** | Page and static assets confirmed served (200) live via HTTP; `tests/test_frontend.py` passes (structure, no `innerHTML`, no secrets, no AI/tool references). Visual rendering with real populated data was not observed - no browser automation tool was available in this environment, and no database exists to populate it with. |
| Charts | **Partially working** | Chart creation/update logic (`frontend/static/js/app.js`) reviewed in full (correctly reuses existing Chart.js instances rather than recreating them). Not visually confirmed - same constraints as Dashboard above. |
| Recent event display | **Partially working** | Table-rendering logic reviewed and covered by `test_frontend.py`'s structural checks. No real data was available to display. |
| Anomaly display | **Partially working** | Same as above. |
| Classification display | **Partially working** | Same as above. |
| CSV report | **Working** | Generated directly in this session from hand-built (clearly labelled DEMO DATA) report data; verified correct headers, UTF-8 BOM, and correct values. `tests/test_reports.py`'s CSV tests pass. |
| PDF report | **Working** | Generated directly in this session from the same DEMO DATA; verified with `pypdf` to be a valid 2-page PDF containing every expected section and the correct demo values. `tests/test_reports.py`'s PDF tests pass. |
| Email notification | **Partially working** | Full alert workflow (condition check, dedupe, cooldown, status recording, failure handling) is covered by `tests/test_notifications.py` (487 lines) with mocked SMTP - all passing. `notifications.test_notification`'s configuration check runs cleanly and confirms no secrets are printed. No real SMTP is configured in this environment, so actual email delivery was not attempted or verified. |
| Notification history | **Partially working** | API route and model reviewed and unit-tested; no real notification_logs rows exist to display (no database, no alerts have run against real data). |
| Error handling | **Working** | Live-verified: 404 (`NOT_FOUND`), 500 (`DATABASE_ERROR`/`INTERNAL_ERROR`), 503 (`db-check`) all return the standard safe JSON envelope with no stack trace, connection string, or filesystem path. All four pipeline CLI scripts exit cleanly with a clear message when the database is unavailable. |
| Security controls | **Working** | Full audit performed (Phase 9, reconfirmed Phase 10) - see Security results below. One real issue found and fixed (hardcoded `debug=True`). |

## Modules verified

Event Collector, Preprocessing, Feature Engineering, Database models/
constraints, Flask API layer, Dashboard frontend, CSV/PDF Reporting,
Email Notifications - all inspected in full (every source file read),
and tested to the extent possible without a live database connection
(see table above for the exact basis per module).

## Actual ML results

No ML metrics were generated against real collected data in this
environment (no `DATABASE_URL`, so `ml.anomaly_detector`/
`ml.event_classifier` could not run their real training pass - both
confirmed to fail cleanly and immediately on the database connection
check, never reaching model training). The only ML output produced in
this environment is from the automated unit tests
(`tests/test_anomaly_detector.py`, `tests/test_event_classifier.py`),
which exercise the same training/evaluation functions against small
synthetic feature matrices to confirm the code paths work - those are
**not** meaningful accuracy/precision/recall/F1 numbers and are not
reported here as if they were. No metric is invented or estimated.

## Database verification

Not independently verified against a live Neon instance - no
`DATABASE_URL` configured. `backend/api/db-check` correctly reports
`{"connected": false, "message": "DATABASE_URL is not configured."}`
(HTTP 503) rather than crashing, confirming the degradation path works.
Schema (5 tables: `events`, `processed_events`,
`event_anomaly_results`, `event_classification_results`,
`notification_logs`), their columns, and their unique constraints were
reviewed directly from `backend/database/models.py`. No table/row
counts can be reported since no data has been stored. No credential
value is recorded anywhere in this file or elsewhere in the repository.

## API verification

| Endpoint | Purpose | Result |
| --- | --- | --- |
| `GET /api/health` | Liveness check | 200, correct body |
| `GET /api/db-check` | DB connectivity check | 503, safe message (DB not configured) |
| `GET /api/events` | Paginated raw events | 500 `DATABASE_ERROR`, safe body |
| `GET /api/events/recent` | Most recent events | 500 `DATABASE_ERROR`, safe body |
| `GET /api/events/<id>` | Single event detail | 500 `DATABASE_ERROR`, safe body |
| `GET /api/anomalies` | Paginated anomaly results | 500 `DATABASE_ERROR`, safe body |
| `GET /api/anomalies/summary` | Anomaly aggregate stats | 500 `DATABASE_ERROR`, safe body |
| `GET /api/classifications` | Paginated classification results | 500 `DATABASE_ERROR`, safe body |
| `GET /api/classifications/summary` | Classification aggregate stats | 500 `DATABASE_ERROR`, safe body |
| `GET /api/dashboard/summary` | Combined dashboard figures | 500 `DATABASE_ERROR`, safe body |
| `GET /api/notifications/status` | Alert config/activity | 500 `DATABASE_ERROR`, safe body |
| `GET /api/notifications/history` | Paginated alert history | 500 `DATABASE_ERROR`, safe body |
| `GET /api/reports/events/csv` | CSV export | 500 `DATABASE_ERROR`, safe body |
| `GET /api/reports/events/pdf` | PDF export | 500 `DATABASE_ERROR`, safe body |

All endpoint names above are taken directly from `backend/api/` and
match `docs/api.md`; none are invented. Every one responds; none crash
or return an unhandled exception. 400-path validation (bad `page`,
`limit`, `level`, `status`, `scope`, etc.) is covered by
`tests/test_api.py` and `tests/test_reports.py`, both passing.

## Dashboard verification

Index page and all three static assets (`style.css`, `api.js`,
`app.js`) serve with HTTP 200. Rendered HTML scanned for placeholder/
fake/debug text (`lorem ipsum`, `TODO`, `test data`, `sample data`,
etc.) - none found. All `<script>`/`<link>` sources resolve to real,
served files or the pinned Chart.js CDN - no broken links. No visual
walkthrough was possible (no connected browser automation tool in this
environment), so chart rendering and real-data table/summary display
were not visually confirmed.

## Reporting verification

CSV and PDF reports were generated in this session from explicitly
labelled DEMO DATA (synthetic, not real Windows events) and verified:
CSV has the correct header row, UTF-8 BOM, and correctly formatted
values; PDF is a valid 2-page document (verified with `pypdf`)
containing every expected section (Summary Statistics, Event Severity
Summary, Classification Summary, Recent Anomalous Events, Recent
Classified Events, Model Information, Email Alert Summary) with the
correct demo values present. The generated demo files were deleted
after verification (scratchpad only - never written into the project
repository). Report values matching the real dashboard/database could
not be confirmed, since no real database exists in this environment.

## Notification verification

Verified via `tests/test_notifications.py` with mocked SMTP (no real
network call): alert condition logic, deduplication (one notification
row per anomaly result, ever), cooldown enforcement, and failure
handling (a failed send is recorded with a safe error message and does
not crash the workflow) all pass. `python -m
notifications.test_notification` (configuration-check mode) was run
live and confirmed it prints only booleans for every SMTP/alert
setting - never a credential value - and performs no database write and
sends no email. Real SMTP delivery was not configured or attempted in
this environment.

## Security results

- No hardcoded passwords, API keys, or database credentials anywhere
  in source (project-wide search).
- `.env` is gitignored; `.env.example` documents variable names only.
- No raw/string-built SQL anywhere - every query goes through
  SQLAlchemy's ORM/parameter binding.
- No endpoint returns a stack trace, connection string, or filesystem
  path - confirmed live for 404/500/503 responses.
- Every list/detail endpoint validates its input parameters (400
  `INVALID_PARAMETER` on bad `page`/`limit`/`level`/`status`/`scope`/
  dates/etc.).
- Reports are generated entirely in memory - no filesystem path is
  ever derived from a request parameter (no path traversal surface for
  this feature).
- Event message content (external, untrusted) is HTML-escaped before
  entering emails/PDFs, and rendered with `textContent` (never
  `innerHTML`) on the dashboard.
- No code path ever loads a model file (`joblib.load`) - models are
  only ever written by the process that just trained them.
- No CORS headers present (same-origin by design); confirmed live.
- The notification API is read-only - no endpoint can be used to send
  an arbitrary email.
- **Fixed in Phase 9**: `backend/app.py` previously hardcoded
  `debug=True`; now reads `FLASK_DEBUG` (default `false`).

## Automated test results

```
python -m unittest discover -s tests -v
Ran 141 tests in 1.493s
OK (skipped=16)
```
141 total, 125 passed, 16 skipped (all 16 are live-database tests,
auto-skipped via `DATABASE_URL` check - not failures, and not weakened
to pass), 0 failed.

## Known limitations

See `README.md`'s "Limitations" section for the user-facing list.
Specific to this validation environment: no `DATABASE_URL` is
configured, so database writes, full ML training/storage, live
dashboard rendering with real data, live report generation against real
data, and real email delivery were not independently verified end to
end in this environment - each was verified as far as possible without
a database (unit tests, graceful-failure behavior, and/or synthetic
DEMO DATA where applicable) and is reported above exactly as such, per
the Phase 9/10 instruction never to claim a result that was not
actually observed.
