"""
label_strategy.py
Rule-based classification target for Phase 4 (backend/ml/event_classifier.py).

Random Forest is a supervised algorithm - it needs a target label for
every training record. This project has no manually verified, human-
annotated ground truth ("this specific event really was malicious"), so
inventing one would be dishonest. Instead, this module defines a small,
fully deterministic, rule-based label derived from a field the project
already collects and validates: the Windows event level, already encoded
as severity_value in Phase 2 (see
backend/preprocessing/feature_engineering.py).

Label definition
-------------------
CATEGORY_LABELS = ["Normal", "Suspicious", "Critical"]

    severity_value 1 (Information, Audit Success) -> "Normal"
    severity_value 2 (Warning)                     -> "Suspicious"
    severity_value 3 (Error, Audit Failure)        -> "Critical"
    severity_value 0 (Unknown level)                -> excluded (see below)

This is:
  - understandable: the same severity distinction already visible on the
    event's level field, grouped into three buckets.
  - explainable: a fixed, published mapping - not a black box and not
    manually curated per-record.
  - reproducible: a pure function of severity_value; no randomness and
    no case-by-case manual judgement that could vary between runs.

What this label is NOT
--------------------------
This is a rule-based grouping of an event's own recorded severity - it
is not a manually verified security ground truth, and "Suspicious" /
"Critical" do not mean an event was actually malicious, an attack, or a
confirmed security incident. No such verified ground truth exists in
this project. A prediction against this label should be read the same
way: the model reproducing an explainable severity grouping from other
event characteristics, not a cybersecurity verdict.

Independent from Phase 3 (Isolation Forest)
------------------------------------------------
This label is derived only from severity_value - it never uses Phase
3's anomaly output. That keeps this classifier independent of Isolation
Forest, avoiding the circularity of training a supervised model to
reproduce an unsupervised model's own guesses (or the false step of
treating an "anomaly" as automatically "malicious"/"Critical").

Why severity_value itself must not be a classifier input feature
---------------------------------------------------------------------
Because the label is a deterministic function of severity_value, using
severity_value as a Random Forest input feature would leak the answer
directly into the model - it could reach near-perfect accuracy by simply
re-deriving this mapping instead of learning anything from the other
event characteristics. backend/ml/event_classifier.py therefore excludes
severity_value from RF_FEATURES.

Records with severity_value 0 (level did not match any known Windows
event level - see backend/preprocessing/validation.py) are excluded
from the labelled dataset entirely rather than force-assigned a
category, since their true severity is genuinely unknown.
"""

import pandas as pd

CATEGORY_LABELS = ["Normal", "Suspicious", "Critical"]

_SEVERITY_TO_CATEGORY = {
    1: "Normal",
    2: "Suspicious",
    3: "Critical",
}


def assign_category(df: pd.DataFrame):
    """
    Add a rule-based 'category' column derived from severity_value.

    Returns (labelled_df, excluded_count): labelled_df contains only
    rows with a known severity_value (1-3), with the new 'category'
    column added; excluded_count is how many rows were dropped because
    severity_value was 0 (Unknown level).
    """
    working = df.copy()
    excluded_mask = working["severity_value"] == 0
    excluded_count = int(excluded_mask.sum())

    working = working.loc[~excluded_mask].reset_index(drop=True)
    working["category"] = working["severity_value"].map(_SEVERITY_TO_CATEGORY)

    return working, excluded_count
