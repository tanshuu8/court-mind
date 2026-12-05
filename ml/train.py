"""
CourtMind ML — train.py
Master end-to-end pipeline:

  Dataset (CSV)
      -> Pandas + NumPy cleaning
      -> Feature Engineering  (consistent naming: adjournment_rate)
      -> Scikit-learn baselines (Dummy / RF) + XGBoost production models
      -> Multi-seed experiment tracking (seeds: 42, 21, 100, 2026, 7)
      -> Chronological (temporal) validation
      -> Evaluation: accuracy, precision, recall, macro-F1, confusion matrix,
                     R2, MAE, RMSE, within-30d / 60d accuracy bands
      -> SHAP explainability with 200-row representative background saved
      -> Serialized .joblib artifacts

RESTRICTIONS: Works ONLY inside court-mind/ml/. Never touches frontend/backend/rag.
"""

import os
import sys

os.environ["LOKY_MAX_CPU_COUNT"] = "2"
os.environ["OMP_NUM_THREADS"] = "2"

ML_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ML_DIR)

import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split

from dataset.loader import load_dataset, dataset_summary
from preprocessing.cleaner import DataCleaner
from features.engineer import FeatureEngineer
from training.trainer import DelayRiskTrainer, DurationTrainer
from evaluation.metrics import evaluate_classifier, evaluate_regressor, print_report
from evaluation.experiment_tracker import run_multi_seed_experiment, run_chronological_validation
from explainability.shap_explainer import CourtMindExplainer


def run():
    # ------------------------------------------------------------------ #
    # Paths
    # ------------------------------------------------------------------ #
    DATASET_CSV     = os.path.join(ML_DIR, "dataset", "court_cases_large.csv")
    PROCESSED_CSV   = os.path.join(ML_DIR, "data", "processed", "court_cases_cleaned.csv")
    SAVED_MODELS    = os.path.join(ML_DIR, "models", "saved_models")
    FEAT_ENG_PATH   = os.path.join(SAVED_MODELS, "feature_engineer.joblib")
    SHAP_CLASS_CSV  = os.path.join(SAVED_MODELS, "shap_classifier_importance.csv")
    SHAP_REG_CSV    = os.path.join(SAVED_MODELS, "shap_regressor_importance.csv")
    SHAP_BG_PATH    = os.path.join(SAVED_MODELS, "shap_background.joblib")
    EXPR_CSV        = os.path.join(SAVED_MODELS, "experiment_report.csv")

    # ------------------------------------------------------------------ #
    # 1. Load dataset
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 1 - Load Dataset")
    print("=" * 68)
    df_raw = load_dataset(DATASET_CSV)
    dataset_summary(df_raw)

    # ------------------------------------------------------------------ #
    # 2. Clean with Pandas + NumPy
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 2 - Preprocessing & Cleaning (Pandas + NumPy)")
    print("=" * 68)
    cleaner = DataCleaner()
    df = cleaner.clean(df_raw)
    cleaner.save(df, PROCESSED_CSV)

    # ------------------------------------------------------------------ #
    # 3. Feature Engineering
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 3 - Feature Engineering")
    print("=" * 68)
    engineer = FeatureEngineer()
    X, y_class, y_reg = engineer.fit_transform(df)

    # ------------------------------------------------------------------ #
    # 4. Stratified Train / Test Split  (seed=42, never re-used for tuning)
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 4 - Stratified Train / Test Split  (80 / 20, seed=42)")
    print("=" * 68)
    idx = np.arange(len(X))
    idx_tr, idx_te = train_test_split(
        idx, test_size=0.20, random_state=42, stratify=y_class
    )
    X_tr, X_te       = X.iloc[idx_tr], X.iloc[idx_te]
    y_cls_tr, y_cls_te = y_class.iloc[idx_tr], y_class.iloc[idx_te]
    y_reg_tr, y_reg_te = y_reg.iloc[idx_tr], y_reg.iloc[idx_te]
    print(f"  Train: {len(X_tr):,}   |   Test: {len(X_te):,}  (Test set is HELD-OUT, not used for tuning)")
    print(f"  Class distribution in test set: {dict(y_cls_te.value_counts().sort_index())}")

    # ------------------------------------------------------------------ #
    # 5. Train classifiers
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 5 - Priority 1  |  Delay Risk Classifiers")
    print("=" * 68)
    clf_trainer = DelayRiskTrainer()
    clf_results = clf_trainer.run(X_tr, y_cls_tr, X_te, y_cls_te)
    clf_path = clf_trainer.save()

    # ------------------------------------------------------------------ #
    # 6. Train regressors
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 6 - Priority 2  |  Duration Regressors")
    print("=" * 68)
    reg_trainer = DurationTrainer()
    reg_results = reg_trainer.run(X_tr, y_reg_tr, X_te, y_reg_te)
    reg_path = reg_trainer.save()

    # ------------------------------------------------------------------ #
    # 7. Full evaluation on held-out test set
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 7 - Full Evaluation on Held-Out Test Set")
    print("=" * 68)
    y_pred_cls = clf_trainer.best_model.predict(X_te)
    y_prob_cls = clf_trainer.best_model.predict_proba(X_te)
    y_pred_reg = reg_trainer.best_model.predict(X_te)
    y_pred_reg = np.maximum(1.0, y_pred_reg)   # guarantee non-negative

    class_metrics = evaluate_classifier(y_cls_te, y_pred_cls, y_prob_cls)
    reg_metrics   = evaluate_regressor(y_reg_te, y_pred_reg)
    print_report(class_metrics, reg_metrics, clf_trainer.best_name, reg_trainer.best_name)

    # ------------------------------------------------------------------ #
    # 8. SHAP Explainability  (save 200-row background for inference)
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 8 - SHAP Explainability")
    print("=" * 68)
    np.random.seed(42)
    sample_idx = np.random.choice(len(X_te), size=min(200, len(X_te)), replace=False)
    X_shap = X_te.iloc[sample_idx].reset_index(drop=True)

    # Save background dataset for use in inference pipeline
    joblib.dump(X_shap, SHAP_BG_PATH)
    print(f"[SHAP] Background dataset ({len(X_shap)} rows) saved -> {SHAP_BG_PATH}")

    # Classifier SHAP
    clf_exp = CourtMindExplainer(
        clf_trainer.best_model, engineer.columns_, model_type="tree"
    )
    clf_exp.fit(X_shap)
    clf_exp.save_importance(X_shap, SHAP_CLASS_CSV, top_n=20)

    # Regressor SHAP
    reg_exp = CourtMindExplainer(
        reg_trainer.best_model, engineer.columns_, model_type="tree"
    )
    reg_exp.fit(X_shap)
    reg_exp.save_importance(X_shap, SHAP_REG_CSV, top_n=20)

    # Local case explanation
    print("\n[SHAP] Local explanation - Case #1:")
    local = clf_exp.explain_case(X_shap.iloc[[0]])
    pred_class_idx = int(np.argmax(clf_trainer.best_model.predict_proba(X_shap.iloc[[0]])[0]))
    class_labels = {0: "Low", 1: "Medium", 2: "High"}
    pred_label = class_labels.get(pred_class_idx, str(pred_class_idx))
    print(f"  Predicted class: {pred_label} (index {pred_class_idx})")
    print(f"  SHAP values explain WHY this case is predicted as '{pred_label}':")
    print("  Positive SHAP → pushes prediction TOWARD this class")
    print("  Negative SHAP → pushes prediction AWAY FROM this class")
    print("  Top contributing features:")
    for feat, val in list(local["feature_contributions"].items())[:6]:
        direction = f"TOWARD {pred_label}" if val > 0 else f"AWAY from {pred_label}"
        print(f"    {feat:35s}  SHAP={val:+.4f}  ({direction})")

    # ------------------------------------------------------------------ #
    # 9. Save feature engineer
    # ------------------------------------------------------------------ #
    joblib.dump(engineer, FEAT_ENG_PATH)
    print(f"\n[Pipeline] Feature engineer saved -> {FEAT_ENG_PATH}")
    print(f"[Pipeline] Feature columns ({len(engineer.columns_)}): {engineer.columns_}")

    # ------------------------------------------------------------------ #
    # 10. Multi-seed experiment tracking
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 10 - Multi-Seed Experiment Tracking")
    print("=" * 68)
    experiment_df = run_multi_seed_experiment(
        X, y_class, y_reg,
        seeds=[42, 21, 100, 2026, 7],
        output_csv=EXPR_CSV,
    )

    # ------------------------------------------------------------------ #
    # 11. Chronological (Temporal) Validation
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 11 - Chronological Validation")
    print("=" * 68)
    if "filing_date" in df.columns:
        date_series = pd.to_datetime(df["filing_date"], errors="coerce")
        date_numeric = date_series.astype(np.int64)
        chrono_metrics = run_chronological_validation(X, y_class, y_reg, date_numeric)
    else:
        print("  [SKIP] filing_date not available for temporal split.")
        chrono_metrics = {}

    # ------------------------------------------------------------------ #
    # 12. Live Inference Demo
    # ------------------------------------------------------------------ #
    print("\n" + "=" * 68)
    print("  STEP 12 - Live Inference Demo")
    print("=" * 68)

    demo_cases = [
        {
            "description": "High-Risk Land Acquisition (3 transfers, 15 adj, 740 elapsed)",
            "data": {
                "court_type": "District & Sessions Court",
                "case_type": "Land Acquisition Reference",
                "elapsed_days": 740,
                "number_of_hearings": 22,
                "number_of_adjournments": 15,
                "judge_transfer_count": 3,
                "filing_date": "2022-01-10",
                "first_hearing_date": "2022-02-28",
                "acts_sections": "Land Acquisition Act Arbitration",
                "female_petitioner": 0,
                "female_defendant": 0,
            },
        },
        {
            "description": "Low-Risk Bail Application (0 transfers, 0 adj, 18 elapsed)",
            "data": {
                "court_type": "Magistrate Court",
                "case_type": "Bail Application (CrPC 439)",
                "elapsed_days": 18,
                "number_of_hearings": 2,
                "number_of_adjournments": 0,
                "judge_transfer_count": 0,
                "filing_date": "2024-10-01",
                "first_hearing_date": "2024-10-10",
                "acts_sections": "Code Of Criminal Procedure 1973 Section 439",
                "female_petitioner": 0,
                "female_defendant": 0,
            },
        },
        {
            "description": "Medium-Risk Cheque Bounce (1 transfer, 4 adj, 180 elapsed)",
            "data": {
                "court_type": "Magistrate Court",
                "case_type": "Negotiable Instruments Act (Cheque Bounce s.138)",
                "elapsed_days": 180,
                "number_of_hearings": 7,
                "number_of_adjournments": 4,
                "judge_transfer_count": 1,
                "filing_date": "2023-04-01",
                "first_hearing_date": "2023-04-20",
                "acts_sections": "Negotiable Instruments Act 1881 Section 138",
                "female_petitioner": 1,
                "female_defendant": 0,
            },
        },
    ]

    from models.classifier import DelayRiskClassifier
    from models.regressor import CaseDurationRegressor

    clf_wrapper = DelayRiskClassifier()
    clf_wrapper.load()
    reg_wrapper = CaseDurationRegressor()
    reg_wrapper.load()
    eng = joblib.load(FEAT_ENG_PATH)

    for demo in demo_cases:
        df_in = pd.DataFrame([demo["data"]])
        X_in  = eng.transform(df_in)
        risk  = clf_wrapper.predict_with_confidence(X_in)
        dur   = reg_wrapper.predict_with_interval(X_in)
        print(f"\n  Case: {demo['description']}")
        print(f"    P1 Delay Risk   : {risk['risk_label']}  ({risk['confidence']}% confident)")
        print(f"       Probs        : Low {risk['probabilities']['low']}% | "
              f"Med {risk['probabilities']['medium']}% | High {risk['probabilities']['high']}%")
        print(f"    P2 Remaining    : ~{dur['estimated_remaining_days']} days "
              f"(~{dur['estimated_remaining_months']} months)")
        print(f"       Range        : {dur['confidence_range_days'][0]}-{dur['confidence_range_days'][1]} days")
        print(f"       Expected End : {dur['expected_disposal_date']}")

    print("\n[SUCCESS] CourtMind ML pipeline complete!")
    print(f"\nSaved artifacts:")
    print(f"  {clf_path}")
    print(f"  {reg_path}")
    print(f"  {FEAT_ENG_PATH}")
    print(f"  {SHAP_BG_PATH}")
    print(f"  {SHAP_CLASS_CSV}")
    print(f"  {SHAP_REG_CSV}")
    print(f"  {EXPR_CSV}")


if __name__ == "__main__":
    run()
