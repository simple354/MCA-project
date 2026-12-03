# API Reference

Read-only REST API served by the Flask application (`backend/app.py`,
`backend/api/`). All routes return JSON. Run the server from `backend/`:

```
python app.py
```

## Response format

Successful responses:

```json
{
    "success": true,
    "data": { },
    "pagination": { "page": 1, "limit": 20, "total": 42 }
}
```

`pagination` is only present on paginated list endpoints.

Error responses:

```json
{
    "success": false,
    "error": { "code": "EVENT_NOT_FOUND", "message": "Event not found." }
}
```

No response ever includes a database connection string, a stack trace,
or an internal filesystem path.

## Status codes

| Code | Meaning |
| --- | --- |
| 200 | Successful request |
| 400 | Invalid request parameters (`INVALID_PARAMETER`) |
| 404 | Resource or route not found (`EVENT_NOT_FOUND`, `NOT_FOUND`) |
| 500 | Unexpected server-side or database error (`DATABASE_ERROR`, `INTERNAL_ERROR`) |

## Pagination

List endpoints accept `page` (default `1`) and `limit` (default `20`,
maximum `100`) query parameters. Both must be positive integers;
`limit` above 100 is rejected with `400 INVALID_PARAMETER` rather than
silently capped, so a client always knows what it actually received.

---

### `GET /api/health`

Confirms the backend service is running.

**Response**

```json
{ "status": "ok", "service": "intelligent-event-log-system" }
```

### `GET /api/db-check`

Confirms Neon PostgreSQL connectivity. Returns HTTP `503` if the
database is unreachable.

---

### `GET /api/events`

Paginated raw event list (`Event` table, Phase 1). Messages are
truncated to 200 characters (`message_preview`) to avoid duplicating
large text across every row of a list response.

**Query parameters**: `page`, `limit`, `level` (one of `Information`,
`Warning`, `Error`, `Audit Success`, `Audit Failure`, `Unknown`),
`log_name`, `event_id` (integer).

**Example response**

```json
{
    "success": true,
    "data": [
        {
            "id": 42, "event_id": 7040, "timestamp": "2026-01-08T09:00:00",
            "provider": "Service Control Manager", "level": "Information",
            "log_name": "System", "computer_name": "HOST01",
            "message_preview": "The start type of the ... service was changed."
        }
    ],
    "pagination": { "page": 1, "limit": 20, "total": 178 }
}
```

**Errors**: `400 INVALID_PARAMETER` (bad `page`/`limit`/`level`/`event_id`).

### `GET /api/events/<id>`

Full detail for one event, including its complete `message`.

**Errors**: `400 INVALID_PARAMETER` (non-integer id), `404 EVENT_NOT_FOUND`.

### `GET /api/events/recent`

The most recent events, newest first (same fields as the list endpoint).
Accepts `limit` (no `page`).

---

### `GET /api/anomalies`

Paginated Isolation Forest results (`EventAnomalyResult`, Phase 3),
joined with the source `ProcessedEvent` for context.

**Query parameters**: `page`, `limit`, `severity` (matches
`ProcessedEvent.level`), `status` (`true`/`false`, matches `is_anomaly`).

**Important**: `is_anomaly` means the event's pattern was statistically
unusual to the trained model - it is **not** a confirmed cyberattack,
virus, or security incident. See `backend/ml/anomaly_detector.py`.

**Errors**: `400 INVALID_PARAMETER` (bad `page`/`limit`/`status`).

### `GET /api/anomalies/summary`

Aggregated statistics computed with database `COUNT`/`GROUP BY`, not by
loading the table into Python: `total_analysed`, `total_anomalies`,
`total_normal`, `anomaly_percentage`, `anomalies_by_severity`,
`anomalies_by_log_name`, plus a `note` reiterating the caveat above.

---

### `GET /api/classifications`

Paginated Random Forest results (`EventClassificationResult`, Phase 4),
joined with the source `ProcessedEvent`. `predicted_class` is one of
`Normal`/`Suspicious`/`Critical` - a rule-based severity grouping, not a
verified security ground truth (see `backend/ml/label_strategy.py`).
`prediction_confidence` is only ever the model's own `predict_proba`
output, passed through as `null` when not available - never invented.

**Query parameters**: `page`, `limit`, `predicted_class`.

**Errors**: `400 INVALID_PARAMETER` (bad `page`/`limit`/`predicted_class`).

### `GET /api/classifications/summary`

`total_classified`, `counts_by_class`, `percentages_by_class`,
`model_versions` (distinct model versions found).

---

### `GET /api/dashboard/summary`

One lightweight endpoint combining the figures above for an initial
dashboard load: `total_events`, `total_processed_events`,
`total_anomalies`, `anomaly_percentage`, `total_classified_events`,
`classification_counts`, `event_level_counts`, `recent_event_count_24h`,
`latest_anomaly` (or `null` if none exists yet).

---

### `GET /api/reports/events/csv`

CSV export of processed events with their latest anomaly/classification
results (join of `ProcessedEvent`, `EventAnomalyResult`,
`EventClassificationResult`). Generated entirely in memory - no file is
ever written to or read from disk - and returned as a file download
(`Content-Type: text/csv`, UTF-8 with BOM for Excel compatibility).

**Query parameters**:
- `scope` - `all` (default; every processed event - matches the
  dashboard's own totals exactly) or `recent` (the 100 most recently
  processed events only).
- `start_date` / `end_date` - optional `YYYY-MM-DD` dates (inclusive);
  when given, they override `scope` for which events are included.

Only up to 50 individual rows are included in the file (see
`DETAIL_ROW_LIMIT` in `backend/reports/report_data.py`) to keep exports
fast and readable even as the underlying tables grow.

**Errors**: `400 INVALID_PARAMETER` (bad `scope`/date, or `start_date`
after `end_date`), `500 DATABASE_ERROR`, `500 REPORT_GENERATION_ERROR`.

### `GET /api/reports/events/pdf`

The same underlying data as the CSV export, formatted as a PDF report:
title/metadata, summary statistics, event severity summary,
classification summary, up to 50 recent anomalous events, up to 50
recent classified events, and model information (model version(s) and
how many events each model analysed). Same `scope`/`start_date`/
`end_date` parameters and error codes as the CSV endpoint above.

`is_anomaly`/`predicted_class` are always described as model output
("anomalous" = statistically unusual to the trained model; a predicted
class is a Random Forest prediction) - never as a confirmed attack or
verified ground truth.

### `GET /api/notifications/status`

Email alert configuration state and recent activity (Phase 8,
`NotificationLog`): `alerts_enabled`, `cooldown_minutes`,
`total_notifications`, `status_counts` (counts grouped by status),
`last_alert_sent_at`, `last_attempt_status`, `last_attempt_at`.

Never includes SMTP host/username/password or the configured recipient
address - this endpoint is read-only and parameter-free, and there is
no endpoint anywhere in this project that accepts an arbitrary
recipient address and sends an email.

### `GET /api/notifications/history`

Paginated alert history. Each row: `id`, `processed_event_id`,
`alert_type`, `subject`, `status` (one of `sent`, `failed`,
`skipped_due_to_cooldown`, `skipped_duplicate`, `disabled`),
`model_version`, `error_message` (a short, safe description only -
never an SMTP password or connection string), `created_at`, `sent_at`.

**Query parameters**: `page`, `limit`, `status`.

**Errors**: `400 INVALID_PARAMETER` (bad `page`/`limit`/`status`).

## Notes for the dashboard

- Same-origin only: the frontend is served by this same Flask app, so no
  CORS configuration is needed unless a separately-hosted frontend is
  introduced later.
- List endpoints never return more than `limit` (max 100) rows; use the
  summary endpoints for aggregate/chart data instead of paging through
  everything client-side.
