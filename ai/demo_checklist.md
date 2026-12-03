# Screenshot / Evidence Checklist (Private Project Tracking)

Private project tracking only - not referenced by the application.
List of useful screenshots/evidence to capture for the final project
presentation, once a real `DATABASE_URL` is configured and the full
pipeline has been run at least once against real collected data.

Do **not** include passwords, tokens, SMTP credentials, or the raw
`DATABASE_URL` connection string in any screenshot. If a terminal or
`.env` file is visible in a screenshot, crop or redact the credential
value before sharing it.

1. **Project structure** - the repository's folder layout
   (`backend/`, `frontend/`, `data/`, `tests/`, `docs/`), e.g. a file
   explorer or `tree`/`ls -R` output.
2. **Windows Event Viewer input** - the native Windows Event Viewer
   showing a few real System/Application log entries, to demonstrate
   the real source the collector reads from.
3. **Collected event data** - `data/raw/events.csv` and/or
   `data/processed/cleaned_events.csv` open in a spreadsheet, or the
   `events` table queried directly, showing real collected rows.
4. **Neon database** - the Neon console (or a `psql`/SQL client)
   showing the project's tables and row counts. Crop out the
   connection string/credentials shown in the Neon dashboard.
5. **ML processing** - terminal output of `python -m ml.anomaly_detector`
   and `python -m ml.event_classifier` showing real training/evaluation
   output (feature list, counts, metrics as actually printed - not
   edited).
6. **Anomaly results** - `GET /api/anomalies` and
   `/api/anomalies/summary` responses, or the corresponding dashboard
   section, with real data.
7. **Classification results** - `GET /api/classifications` and
   `/api/classifications/summary` responses, or the corresponding
   dashboard section, with real data.
8. **API response** - a browser or `curl`/Postman screenshot of a
   representative endpoint (e.g. `/api/dashboard/summary`) showing the
   actual JSON response envelope.
9. **Dashboard** - the full dashboard page with real summary cards,
   charts, and tables populated (not the empty/error state shown when
   no database is configured).
10. **CSV report** - the downloaded CSV opened in a spreadsheet
    application, matching the dashboard's figures.
11. **PDF report** - the downloaded PDF opened in a viewer, showing its
    summary/table sections.
12. **Email alert** - a real received alert email in an inbox (only
    once real SMTP delivery has actually been verified - do not stage
    or fabricate this).
13. **Notification history** - `GET /api/notifications/history` or the
    dashboard's notification table, showing real alert outcomes
    (`sent`/`failed`/`skipped_due_to_cooldown`/etc.).

## Status at the time this checklist was written

No `DATABASE_URL` was configured in the development environment used
for the Phase 9/10 validation passes, so none of the above have real
data behind them yet in this environment. Items 1, 2, and 5 (project
structure, the real Windows Event Viewer, and ML script terminal output
on a connection failure) can be captured without a database; items 3,
4, 6-13 need the pipeline to be run once against a configured Neon
database first. See `ai/final_status.md` for exactly what was and
was not independently verified in this environment.
