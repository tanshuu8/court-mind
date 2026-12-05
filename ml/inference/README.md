# CourtMind ML — Inference Pipeline

## Overview

The inference pipeline provides predictions for two tasks from a single input dict:

| Task | Output |
|---|---|
| **Priority 1** — Case Delay Risk | LOW / MEDIUM / HIGH + class probabilities |
| **Priority 2** — Duration Estimation | Remaining days + months + expected disposal date |

It also returns SHAP-based feature contributions explaining which inputs drove the prediction.

---

## Quick Start

```python
import sys
sys.path.insert(0, "court-mind/ml")   # adjust path as needed

from inference.pipeline import CourtMindInference

engine = CourtMindInference()   # loads artifacts once

result = engine.predict({
    "court_type":             "District & Sessions Court",
    "case_type":              "Land Acquisition Reference",
    "elapsed_days":           400,
    "number_of_hearings":     12,
    "number_of_adjournments": 6,
    "judge_transfer_count":   2,
    "filing_date":            "2022-06-01",
    "first_hearing_date":     "2022-07-15",
    "acts_sections":          "Land Acquisition Act Arbitration",
})

print(result["risk_label"])         # "Medium"
print(result["confidence_pct"])     # 87.3
print(result["remaining_days"])     # 215
print(result["probabilities"])      # {"low": 5.1, "medium": 87.3, "high": 7.6}
```

---

## Run from Command Line

```powershell
# From the project root (court-mind/):
cd c:\Users\pragn\OneDrive\Documents\major_project

# Full pipeline demo (loads models + runs 3 demo cases):
python court-mind/ml/test_and_explain.py

# Run all tests:
python -m pytest court-mind/ml/tests/test_inference.py -v

# Or with unittest:
python -m unittest discover -s court-mind/ml/tests -p "test_*.py" -v
```

---

## Required Input Fields

| Field | Type | Required? | Notes |
|---|---|---|---|
| `court_type` | str | Recommended | e.g. `"District & Sessions Court"` |
| `case_type` | str | Recommended | e.g. `"Land Acquisition Reference"` |
| `elapsed_days` | int/float | Optional | Days since filing. Derived from `filing_date` if absent. |
| `number_of_hearings` | int | Optional | Default: 3 |
| `number_of_adjournments` | int | Optional | Default: 0 |
| `judge_transfer_count` | int | Optional | Default: 0 |
| `filing_date` | str (YYYY-MM-DD) | Optional | Used to derive `elapsed_days` if absent |
| `first_hearing_date` | str (YYYY-MM-DD) | Optional | Used for `days_to_first_hearing` |
| `acts_sections` | str | Optional | E.g. `"IPC Section 302"` |
| `female_petitioner` | 0/1 | Optional | Default: 0 |
| `female_defendant` | 0/1 | Optional | Default: 0 |

### FORBIDDEN Fields (Data Leakage Guard)

These fields **must NOT** be passed to the inference pipeline — they represent future/target information:

- `total_duration_days`
- `remaining_duration_days`
- `remaining_duration_months`
- `target_delay_risk`
- `target_delay_label`
- `disposal_date`

Passing any of these will raise a `ValidationError`.

---

## Output Schema

```python
{
    # Priority 1 — Classification
    "risk_tier":          int,    # 0=Low, 1=Medium, 2=High
    "risk_label":         str,    # "Low" / "Medium" / "High"
    "confidence_pct":     float,  # probability of predicted class (%)
    "probabilities": {
        "low":    float,          # % probability of Low risk
        "medium": float,          # % probability of Medium risk
        "high":   float,          # % probability of High risk
    },

    # Priority 2 — Regression
    "remaining_days":           int,    # >= 1 always
    "remaining_months":         float,
    "expected_disposal_date":   str,    # "YYYY-MM-DD"
    "confidence_range_days":    [int, int],  # +/-18% interval (not a stat CI)

    # Explainability
    "shap_contributions": {
        "feature_name": float,   # positive = pushes toward higher risk/longer duration
        ...                       # sorted by |SHAP| descending
    },

    # Metadata
    "classifier_model": str,     # e.g. "XGBoost"
    "regressor_model":  str,
    "warnings":         [str],   # non-fatal issues (clamped values, unseen categories)
}
```

---

## Interpreting SHAP Contributions

- **Positive SHAP value** → feature pushes prediction toward the **predicted class**
- **Negative SHAP value** → feature pushes prediction **away from** the predicted class
- Sorted by absolute value — the first entry is the most influential feature

**Example output:**
```
"shap_contributions": {
    "elapsed_days":        +0.812,   # long elapsed time -> higher risk
    "adjournment_rate":    +0.431,   # many adjournments relative to hearings -> higher risk
    "judge_transfer_count": +0.218,  # bench changes -> higher risk
    "acts_complexity":     +0.102,
    "hearing_cadence_days": -0.065,  # faster cadence -> lower risk
}
```

---

## Artifact Files

| File | Description |
|---|---|
| `models/saved_models/case_delay_classifier.joblib` | Trained XGBoost classifier (Priority 1) |
| `models/saved_models/case_duration_regressor.joblib` | Trained XGBoost regressor (Priority 2) |
| `models/saved_models/feature_engineer.joblib` | Fitted FeatureEngineer with column schema |
| `models/saved_models/shap_background.joblib` | 200-row representative sample for SHAP |
| `models/saved_models/shap_classifier_importance.csv` | Top-20 global SHAP features (classifier) |
| `models/saved_models/shap_regressor_importance.csv` | Top-20 global SHAP features (regressor) |
| `models/saved_models/experiment_report.csv` | Multi-seed experiment results |

---

## Known Limitations

> **IMPORTANT — This system uses SYNTHETIC data**

1. **Dataset is synthetic.** The 60,000 court cases were generated using authentic DDL eCourts metadata (court names, states, acts, case types) but **case outcomes are simulated**. Performance metrics (88% accuracy, R²=0.77) measure fit to this synthetic distribution, not real-world Indian court behaviour.

2. **Target definition caveat.** `remaining_duration_days = total_duration_days - elapsed_days` by construction. This means `elapsed_days` has a high correlation with both the classification target and regression target. In production, elapsed_days is legitimately available at prediction time, but the strong correlation inflates apparent model accuracy.

3. **Class imbalance.** Training data: 31.6% Low, 62.1% Medium, 6.3% High. The High risk class (F1≈0.78) is harder to predict due to low support. Use balanced_accuracy rather than raw accuracy for a fairer view.

4. **Temporal generalisation unknown.** The model was tested on a random 20% holdout. Temporal validation (chronological split) typically shows lower performance. See `experiment_report.csv` for temporal metrics.

5. **Confidence interval is approximate.** The ±18% confidence range on duration is a fixed margin, not a statistically calibrated prediction interval.

---

## Running Experiments

```powershell
# Full retrain + multi-seed experiment + temporal validation:
python court-mind/ml/train.py

# Results saved to:
#   models/saved_models/experiment_report.csv
```

The experiment report contains metrics across seeds [42, 21, 100, 2026, 7] and identifies:
- Unstable seeds (F1 std > 0.015 → model is fragile)
- Overfitting (train F1 >> test F1 by > 0.08)

