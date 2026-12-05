# CourtMind ML — Technical Documentation

> **IMPORTANT:** This system is trained on **synthetic** Indian court case data. All performance metrics
> reflect fit to simulated distributions, not real-world Indian court outcomes. Never present
> these results as empirical proof of real-world performance.

---

## Dataset

### Source & Nature
| Property | Value |
|---|---|
| Origin | **Synthetic** — generated using DDL eCourts authentic metadata keys |
| Records | 60,000 court cases |
| Date range | 2018-01-01 to 2024-01-02 (filing dates) |
| Missing values | 0 (none) |
| Duplicate case IDs | 0 (none) |

### Columns
| Column | Type | Notes |
|---|---|---|
| `case_id` | str | Unique case identifier |
| `court_type` | str | 5 categories (High Court, District & Sessions, Magistrate, Commercial, Subordinate Civil) |
| `court_name` | str | Specific court name |
| `state_name` | str | Indian state |
| `district_name` | str | District |
| `case_type` | str | 12 categories (Land Acquisition, Bail Application, etc.) |
| `filing_date` | date | Date case was registered |
| `first_hearing_date` | date | Date of first court hearing |
| `elapsed_days` | int | Days since filing (snapshot at prediction time) |
| `number_of_hearings` | int | Hearings held so far |
| `number_of_adjournments` | int | Adjournments granted |
| `judge_transfer_count` | int | Number of judge/bench changes |
| `acts_sections` | str | Legal acts and sections cited |
| `total_duration_days` | int | **TARGET-ADJACENT** — total case lifespan (DO NOT USE in inference) |
| `remaining_duration_days` | float | **REGRESSION TARGET** — days remaining to disposal |
| `remaining_duration_months` | float | **DO NOT USE** — derived from remaining_duration_days |
| `target_delay_risk` | int | **CLASSIFICATION TARGET** — 0=Low, 1=Medium, 2=High |
| `target_delay_label` | str | **DO NOT USE** — string version of target |
| `female_petitioner` | int | 1 if petitioner is female |
| `female_defendant` | int | 1 if defendant is female |

### Class Imbalance
| Class | Count | Percentage |
|---|---|---|
| Low (0) | 18,968 | 31.6% |
| Medium (1) | 37,243 | 62.1% |
| High (2) | 3,789 | 6.3% |

Handled via `class_weight="balanced_subsample"` in Random Forest and XGBoost's `scale_pos_weight`.

### Target Leakage Analysis
| Column | Correlation with `target_delay_risk` | Status |
|---|---|---|
| `total_duration_days` | 0.84 | EXCLUDED from features — severe leakage |
| `remaining_duration_days` | 0.62 | EXCLUDED (it IS the regression target) |
| `elapsed_days` | 0.65 | INCLUDED — legitimately available at inference time |

**Key finding:** `elapsed_days + remaining_duration_days = total_duration_days` exactly.
This means the regressor learns to predict `total - elapsed`, which is correct behaviour
but means `elapsed_days` is a very strong predictor. This is legitimate (a case that has
been running 2 years is genuinely more delayed than one filed last week), not leakage.

---

## Feature Engineering

24 features total after one-hot expansion:

| Feature | Derivation | Notes |
|---|---|---|
| `elapsed_days` | Direct from dataset | Clipped [1, 36500] |
| `number_of_hearings` | Direct | Clipped >= 1 |
| `number_of_adjournments` | Direct | Clipped >= 0 |
| `adjournment_rate` | adj / hearings | Clipped [0, 1] |
| `hearing_cadence_days` | elapsed / hearings | Clipped [7, 180] |
| `days_to_first_hearing` | first_hearing_date - filing_date | Clipped >= 1 |
| `judge_transfer_count` | Direct | Clipped >= 0 |
| `female_petitioner` | Direct | Binary |
| `female_defendant` | Direct | Binary |
| `acts_complexity` | Keyword match on acts_sections | 1.0/2.0/3.0 |
| `court_type_*` | One-hot (drop_first=True) | 3 binary columns |
| `case_type_*` | One-hot (drop_first=True) | 11 binary columns |

---

## Training Methodology

### Candidates Evaluated
- Dummy (Stratified / Mean) — baseline
- Random Forest (200 trees, max_depth=16, balanced_subsample)
- **XGBoost** — winner for both tasks

### Selection Criterion
- Priority 1: 5-fold Stratified CV **Macro F1** (class-imbalance resistant)
- Priority 2: 5-fold KFold CV **R²**

### Train/Test Split
- **80/20 stratified split, seed=42**
- Test set is held-out and **not used for hyperparameter tuning**
- Multi-seed validation uses separate splits per seed

### Hyperparameters (XGBoost, both tasks)
```
n_estimators=300, max_depth=8, learning_rate=0.07
subsample=0.85, colsample_bytree=0.85
min_child_weight=3, gamma=0.1
```

---

## Evaluation Results

### Priority 1 — Delay Risk Classification (XGBoost, seed=42)

| Metric | Value |
|---|---|
| Test Accuracy | 88.48% |
| Balanced Accuracy | 83.53% |
| Macro F1 | 0.8486 |
| Weighted F1 | 0.8840 |
| Log-Loss | 0.2573 |

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| Low | 0.880 | 0.833 | 0.856 | 3,794 |
| Medium | 0.893 | 0.925 | 0.909 | 7,448 |
| High | 0.817 | 0.748 | 0.781 | 758 |

### Priority 2 — Duration Estimation (XGBoost, seed=42)

| Metric | Value |
|---|---|
| R² | 0.7708 |
| MAE | 69.6 days (~2.3 months) |
| Median AE | 49.5 days |
| RMSE | 96.1 days |
| Within 30 days | 33.7% |
| Within 60 days | 57.1% |

### Multi-Seed Stability (seeds: 42, 21, 100, 2026, 7)
See `models/saved_models/experiment_report.csv` for per-seed breakdown.

---

## SHAP Explainability

### Method
- **TreeExplainer** (fast, exact for XGBoost/RF)
- Global importance: mean |SHAP| per feature across 200 test samples
- Local explanation: SHAP values for the predicted class (multi-class: picks argmax class)

### Representative Background
A 200-row stratified sample from the test set is saved at `models/saved_models/shap_background.joblib`
and used for all inference SHAP explanations. This gives more stable local attributions than
using the 1-row input as background.

### Top SHAP Features (Priority 1 — Delay Risk)
1. `elapsed_days` — primary driver: longer-running cases = higher risk
2. `hearing_cadence_days` — slow hearings = higher risk
3. `adjournment_rate` — high adjournment ratio = higher risk
4. `judge_transfer_count` — bench changes = higher risk
5. `case_type_Land Acquisition Reference` — inherently long cases

---

## How to Run

### Retrain (do only if needed)
```powershell
cd c:\Users\pragn\OneDrive\Documents\major_project
python court-mind/ml/train.py
```

### Run Tests
```powershell
python -m pytest court-mind/ml/tests/test_inference.py -v
# OR
python -m unittest discover -s court-mind/ml/tests -p "test_*.py" -v
```

### Run Inference Demo
```powershell
python court-mind/ml/test_and_explain.py
```

---

## Known Limitations & Future Improvements

### Current Limitations
1. **Synthetic data** — results do not reflect real Indian court performance
2. **Fixed hyperparameters** — no Bayesian optimisation performed
3. **No calibration** — classifier probabilities not Platt-calibrated
4. **Confidence interval** — the ±18% duration range is a fixed heuristic, not a proper prediction interval
5. **High risk class** — only 6.3% of training data; F1=0.78 is acceptable but may not be reliable for rare edge cases
6. **acts_complexity** — crude keyword match; a proper NLP feature would be better

### Future Improvements
- Real DDL eCourts data integration (once accessible)
- Optuna hyperparameter search with temporal CV
- Isotonic / Platt calibration for classifier probabilities
- Quantile regression for proper duration prediction intervals
- NLP embedding for `acts_sections` text
- Judge-level features from `judges_clean.tar.gz`
- Online learning for model drift detection

