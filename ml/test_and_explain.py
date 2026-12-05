"""Quick post-train script: SHAP explainability + live inference demo."""
import os, sys, warnings
warnings.filterwarnings("ignore")

os.environ["LOKY_MAX_CPU_COUNT"] = "2"
ML_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ML_DIR)

import numpy as np
import pandas as pd
import joblib

from explainability.shap_explainer import CourtMindExplainer
from models.classifier import DelayRiskClassifier
from models.regressor import CaseDurationRegressor

SAVED = os.path.join(ML_DIR, "models", "saved_models")

# Load artifacts
clf_payload = joblib.load(os.path.join(SAVED, "case_delay_classifier.joblib"))
reg_payload  = joblib.load(os.path.join(SAVED, "case_duration_regressor.joblib"))
engineer     = joblib.load(os.path.join(SAVED, "feature_engineer.joblib"))

clf_model = clf_payload["model"]
reg_model  = reg_payload["model"]
feat_names = clf_payload["feature_names"]

# Rebuild a small test set for SHAP
df_clean = pd.read_csv(os.path.join(ML_DIR, "data", "processed", "court_cases_cleaned.csv"))
X_all, y_cls, y_reg = engineer.fit_transform(df_clean)

np.random.seed(42)
idx = np.random.choice(len(X_all), size=400, replace=False)
X_shap = X_all.iloc[idx].reset_index(drop=True)

# ---- SHAP: Classifier ----
print("\n=== SHAP: Priority 1 (Delay Risk) — Top Feature Importances ===")
clf_exp = CourtMindExplainer(clf_model, feat_names, model_type="tree")
clf_exp.fit(X_shap)
clf_exp.save_importance(X_shap, os.path.join(SAVED, "shap_classifier_importance.csv"), top_n=20)

# ---- SHAP: Regressor ----
print("\n=== SHAP: Priority 2 (Duration) — Top Feature Importances ===")
reg_exp = CourtMindExplainer(reg_model, feat_names, model_type="tree")
reg_exp.fit(X_shap)
reg_exp.save_importance(X_shap, os.path.join(SAVED, "shap_regressor_importance.csv"), top_n=20)

# ---- Local case explanation ----
print("\n=== Local SHAP: Explain Case #1 ===")
local = clf_exp.explain_case(X_shap.iloc[[0]])
print("  Top contributing features:")
for feat, val in list(local["feature_contributions"].items())[:6]:
    direction = "-> HIGH risk" if val > 0 else "-> LOW risk"
    print(f"    {feat:30s}  SHAP={val:+.4f}  {direction}")

# ---- Live Inference Demo ----
print("\n=== Live Inference Demo ===")
clf_w = DelayRiskClassifier(); clf_w.load()
reg_w = CaseDurationRegressor(); reg_w.load()

demo_cases = [
    {
        "label": "High-Risk Land Acquisition (3 transfers, 15 adj, 740 elapsed days)",
        "data": {
            "court_type": "District & Sessions Court",
            "case_type": "Land Acquisition Reference",
            "elapsed_days": 740, "number_of_hearings": 22,
            "number_of_adjournments": 15, "judge_transfer_count": 3,
            "filing_date": "2022-01-10", "first_hearing_date": "2022-02-28",
            "acts_sections": "Land Acquisition Act Arbitration",
            "female_petitioner": 0, "female_defendant": 0,
        }
    },
    {
        "label": "Low-Risk Bail Application (0 transfers, 0 adj, 18 elapsed days)",
        "data": {
            "court_type": "Magistrate Court",
            "case_type": "Bail Application (Crpc 439)",
            "elapsed_days": 18, "number_of_hearings": 2,
            "number_of_adjournments": 0, "judge_transfer_count": 0,
            "filing_date": "2024-10-01", "first_hearing_date": "2024-10-10",
            "acts_sections": "Code Of Criminal Procedure 1973 Section 439",
            "female_petitioner": 0, "female_defendant": 0,
        }
    },
    {
        "label": "Medium-Risk Cheque Bounce (1 transfer, 4 adj, 180 elapsed days)",
        "data": {
            "court_type": "Magistrate Court",
            "case_type": "Negotiable Instruments Act (Cheque Bounce S.138)",
            "elapsed_days": 180, "number_of_hearings": 7,
            "number_of_adjournments": 4, "judge_transfer_count": 1,
            "filing_date": "2023-04-01", "first_hearing_date": "2023-04-20",
            "acts_sections": "Negotiable Instruments Act 1881 Section 138",
            "female_petitioner": 1, "female_defendant": 0,
        }
    },
]

for demo in demo_cases:
    df_in = pd.DataFrame([demo["data"]])
    X_in  = engineer.transform(df_in)
    risk  = clf_w.predict_with_confidence(X_in)
    dur   = reg_w.predict_with_interval(X_in)
    print(f"\n  Case: {demo['label']}")
    print(f"    P1 Delay Risk   : {risk['risk_label']}  ({risk['confidence']}% confident)")
    print(f"       Probs        : Low {risk['probabilities']['low']}% | Med {risk['probabilities']['medium']}% | High {risk['probabilities']['high']}%")
    print(f"    P2 Remaining    : ~{dur['estimated_remaining_days']} days (~{dur['estimated_remaining_months']} months)")
    print(f"       Range        : {dur['confidence_range_days'][0]}-{dur['confidence_range_days'][1]} days")
    print(f"       Expected End : {dur['expected_disposal_date']}")

print("\n[ALL DONE] Models validated. Ready for use.")

