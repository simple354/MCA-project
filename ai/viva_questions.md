# Viva Questions & Concise Answers (Private Project Tracking)

Private project tracking only - not referenced by the application.
Answers are kept concise for a viva; see `ai/viva_notes.md` and
`README.md` for the fuller explanation behind each one.

**Q: Why this project?**
A: Windows event logs are generated constantly but almost never
reviewed in practice - there's no aggregation, search, or automated
flagging of unusual activity. This project builds that: collection,
storage, ML-based anomaly detection and classification, an API, a
dashboard, reports, and email alerts, as one working pipeline.

**Q: Why cybersecurity?**
A: Event log monitoring is a practical, well-scoped slice of the
broader security-monitoring domain - it has real data to work with
(the local machine's own logs), a clear use case (surface unusual
activity), and room to apply both unsupervised and supervised ML
honestly, without needing a labelled attack dataset that doesn't exist
for this project.

**Q: Why machine learning?**
A: Rule-based thresholds alone can't capture "this combination of
timing, frequency, and severity is unusual for this machine." Isolation
Forest learns that pattern directly from the data's own structure
without needing labels, and Random Forest demonstrates a second,
supervised approach to the same event data for classification.

**Q: Why Isolation Forest?**
A: No manually labelled anomaly dataset exists for this project, so a
supervised detector isn't honestly possible. Isolation Forest is a
standard unsupervised choice for exactly this situation - no labels
needed, handles a numeric feature set well, gives both a binary flag
and a continuous score to rank by.

**Q: Why Random Forest?**
A: It is a well-understood, robust supervised classifier for a small
numeric feature set, resists overfitting by averaging many trees, and
exposes feature importances - useful for explaining which features
drove a prediction, which matters for keeping the system explainable.

**Q: What is an anomaly?**
A: In this project, an event whose Isolation Forest result is
`is_anomaly=True` - its combination of severity, timing, and frequency
features was statistically unusual relative to the rest of the dataset
the model trained on. It is *not*, by itself, a confirmed attack or
security incident.

**Q: What is a Windows Event Level?**
A: The severity Windows itself recorded for the event at the time it
was logged - Information, Warning, Error, Audit Success, or Audit
Failure (via the classic Event Log API this project uses). It is
collected and stored exactly as Windows reported it.

**Q: Is Critical the same as a cyber threat?**
A: No. "Critical" here is the Random Forest's predicted category name
(from `Normal`/`Suspicious`/`Critical`), itself derived from a
deterministic, rule-based grouping of the event's own severity - not a
manually verified security ground truth and not a claim that an attack
occurred. It's also worth noting the classic Windows Event Log API this
project reads from has no native "Critical" level at all; "Critical" is
only ever a classification output here, never a raw Windows level.

**Q: How are features generated?**
A: `backend/preprocessing/feature_engineering.py` derives seven numeric
features from each cleaned event: a numeric severity value, hour of
day, day of week, a weekend flag, message length, and two cumulative,
timestamp-ordered frequency counts (how often this event type, and this
provider, have occurred so far). The frequency counts are strictly
up-to-and-including each event's own timestamp, so no feature depends
on data that hadn't happened yet.

**Q: How is the model trained?**
A: Isolation Forest is trained unsupervised on the full engineered
feature matrix. Random Forest is trained supervised, on a train/test
split of the same features (minus `severity_value`, which is excluded
because it's the label's own source) against the rule-based category
label, then evaluated only on the held-out test split.

**Q: What is train/test split?**
A: Splitting the labelled dataset into a portion the model learns from
(training) and a separate portion it never sees during training
(testing), so evaluation metrics reflect how well the model generalizes
rather than how well it memorized its own training data. This project
uses an 80/20 split, stratified by class when every class has at least
2 samples.

**Q: What is accuracy?**
A: The fraction of test-set predictions that exactly matched the actual
label.

**Q: What is precision?**
A: Of everything the model predicted as a given class, the fraction
that was actually that class.

**Q: What is recall?**
A: Of everything that actually was a given class, the fraction the
model correctly predicted as that class.

**Q: What is F1-score?**
A: The harmonic mean of precision and recall - a single number that
balances both, used here with macro-averaging so each of the three
classes counts equally regardless of how many samples it has.

**Q: Why PostgreSQL?**
A: A mature relational database with strong constraint and transaction
guarantees, which this project relies on directly - duplicate
prevention is enforced with real database unique constraints, not just
application-level checks.

**Q: Why Neon?**
A: A managed, serverless PostgreSQL provider - avoids needing to
install and operate a local database server for an academic project
while still using real PostgreSQL, not a lighter substitute.

**Q: Why Flask?**
A: A lightweight Python web framework that fits naturally alongside the
rest of the stack (pandas, scikit-learn, SQLAlchemy are already
Python), serving both the REST API and the dashboard's HTML/static
files from one process.

**Q: How does frontend communicate with backend?**
A: The dashboard's JavaScript (`frontend/static/js/api.js`) calls the
Flask REST API with `fetch()` over same-origin HTTP (the frontend is
served by the same Flask app, so no CORS is needed), reading the
response envelope (`{"success": true, "data": ...}` or
`{"success": false, "error": {...}}`) and rendering results with
`textContent`.

**Q: How are reports generated?**
A: `backend/reports/report_data.py` runs the same database aggregation
queries the dashboard uses, then `csv_report.py`/`pdf_report.py` build
the file entirely in memory (no file is ever written to or read from
disk) and the Flask route streams it back as a download.

**Q: How are email alerts triggered?**
A: Every new Isolation Forest anomaly result is evaluated once against
the alert policy (`is_anomaly=True` always required). If it qualifies,
a notification record is created (unique per anomaly result, so it's
evaluated at most once ever), then - if alerting is enabled, SMTP is
configured, and the cooldown period has passed - an email is actually
sent over SMTP with STARTTLS.

**Q: What happens if the database is unavailable?**
A: Every API route catches the failure and returns the standard JSON
error envelope (`DATABASE_ERROR`, HTTP 500) - never a stack trace or
raw exception. The CLI pipeline scripts (collector, preprocessor, both
ML scripts) check the connection up front and exit cleanly with a clear
message instead of crashing partway through.

**Q: What are the limitations?**
A: Windows-only collection; no manually verified security ground truth
(the classification label is rule-based, not human-annotated); an
anomaly flag is not a confirmed security incident; an academic-scale
dataset; email alerts need real SMTP configuration to actually deliver;
no authentication layer on the API/dashboard. Full list in `README.md`.

**Q: What is the future scope?**
A: Authentication if ever exposed beyond a trusted machine, collecting
from additional Windows logs, building a genuinely human-labelled
evaluation set over time to measure the classifier against real ground
truth, and historical trend views once enough real data has
accumulated. Full list in `README.md`.
