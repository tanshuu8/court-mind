"""
CourtMind ML — evaluation/experiment_tracker.py

Multi-seed repeated experiment tracking for robust model evaluation.

Runs both Priority 1 (Classifier) and Priority 2 (Regressor) with multiple
random seeds to quantify result stability, detect overfitting, and produce
a mean +/- std report.

Usage:
    python -m evaluation.experiment_tracker
    OR imported from train.py via run_multi_seed_experiment()
"""

import os
import sys
import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split, StratifiedKFold, KFold
from sklearn.metrics import f1_score, accuracy_score, r2_score, mean_absolute_error
import joblib

_ML_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

SEEDS = [42, 21, 100, 2026, 7]
SAVED_DIR = os.path.join(_ML_DIR, "models", "saved_models")


def run_multi_seed_experiment(
    X: pd.DataFrame,
    y_class: pd.Series,
    y_reg: pd.Series,
    seeds: list = None,
    output_csv: str = None,
) -> pd.DataFrame:
    """
    Run classifier + regressor experiments across multiple seeds.

    For each seed:
      - Stratified 80/20 train/test split
      - Load best saved model artifacts (no retraining) and evaluate
      - Also run 5-fold CV from scratch on the split to get CV stability

    Args:
        X       : Full feature DataFrame (from FeatureEngineer.fit_transform)
        y_class : Classification target series
        y_reg   : Regression target series
        seeds   : List of int seeds to use (default: SEEDS)
        output_csv: Path to save results CSV

    Returns:
        DataFrame with per-seed metrics + summary (mean/std) row.
    """
    import xgboost as xgb
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor

    seeds = seeds or SEEDS
    output_csv = output_csv or os.path.join(SAVED_DIR, "experiment_report.csv")

    rows = []

    print("\n" + "=" * 70)
    print("  MULTI-SEED EXPERIMENT TRACKING")
    print(f"  Seeds: {seeds}")
    print("=" * 70)

    for seed in seeds:
        print(f"\n--- Seed {seed} ---")

        idx = np.arange(len(X))
        idx_tr, idx_te = train_test_split(
            idx, test_size=0.20, random_state=seed, stratify=y_class
        )
        X_tr, X_te = X.iloc[idx_tr], X.iloc[idx_te]
        y_cls_tr, y_cls_te = y_class.iloc[idx_tr], y_class.iloc[idx_te]
        y_reg_tr, y_reg_te = y_reg.iloc[idx_tr], y_reg.iloc[idx_te]

        # --- Classifier (XGBoost, same hyperparams as production) ---
        clf = xgb.XGBClassifier(
            n_estimators=300, max_depth=8, learning_rate=0.07,
            subsample=0.85, colsample_bytree=0.85, min_child_weight=3,
            gamma=0.1, objective="multi:softprob", num_class=3,
            eval_metric="mlogloss", use_label_encoder=False,
            n_jobs=1, random_state=seed, verbosity=0,
        )
        clf.fit(X_tr, y_cls_tr)
        y_pred_cls = clf.predict(X_te)
        test_acc = float(accuracy_score(y_cls_te, y_pred_cls))
        test_f1  = float(f1_score(y_cls_te, y_pred_cls, average="macro"))

        # 5-fold stratified CV on training data
        cv_clf = StratifiedKFold(n_splits=5, shuffle=True, random_state=seed)
        cv_f1_scores = []
        for tr_idx, val_idx in cv_clf.split(X_tr, y_cls_tr):
            clf_cv = xgb.XGBClassifier(
                n_estimators=300, max_depth=8, learning_rate=0.07,
                subsample=0.85, colsample_bytree=0.85, min_child_weight=3,
                gamma=0.1, objective="multi:softprob", num_class=3,
                eval_metric="mlogloss", use_label_encoder=False,
                n_jobs=1, random_state=seed, verbosity=0,
            )
            clf_cv.fit(X_tr.iloc[tr_idx], y_cls_tr.iloc[tr_idx])
            preds = clf_cv.predict(X_tr.iloc[val_idx])
            cv_f1_scores.append(f1_score(y_cls_tr.iloc[val_idx], preds, average="macro"))
        cv_f1_mean = float(np.mean(cv_f1_scores))
        cv_f1_std  = float(np.std(cv_f1_scores))

        # --- Regressor (XGBoost) ---
        reg = xgb.XGBRegressor(
            n_estimators=300, max_depth=8, learning_rate=0.07,
            subsample=0.85, colsample_bytree=0.85, min_child_weight=3,
            gamma=0.1, objective="reg:squarederror",
            n_jobs=1, random_state=seed, verbosity=0,
        )
        reg.fit(X_tr, y_reg_tr)
        y_pred_reg = np.maximum(1.0, reg.predict(X_te))
        test_r2  = float(r2_score(y_reg_te, y_pred_reg))
        test_mae = float(mean_absolute_error(y_reg_te, y_pred_reg))

        # Overfitting check: train-set metrics
        train_f1 = float(f1_score(y_cls_tr, clf.predict(X_tr), average="macro"))
        train_r2 = float(r2_score(y_reg_tr, np.maximum(1.0, reg.predict(X_tr))))

        row = {
            "seed":          seed,
            "clf_test_acc":  round(test_acc * 100, 2),
            "clf_test_f1":   round(test_f1, 4),
            "clf_train_f1":  round(train_f1, 4),
            "clf_cv_f1_mean": round(cv_f1_mean, 4),
            "clf_cv_f1_std":  round(cv_f1_std, 4),
            "clf_overfit_gap": round(train_f1 - test_f1, 4),
            "reg_test_r2":   round(test_r2, 4),
            "reg_test_mae":  round(test_mae, 1),
            "reg_train_r2":  round(train_r2, 4),
            "reg_overfit_gap": round(train_r2 - test_r2, 4),
        }
        rows.append(row)

        print(
            f"  CLF: Acc={test_acc*100:.2f}%  F1={test_f1:.4f}  "
            f"CV-F1={cv_f1_mean:.4f}+/-{cv_f1_std:.4f}  Overfit={train_f1 - test_f1:+.4f}"
        )
        print(
            f"  REG: R2={test_r2:.4f}  MAE={test_mae:.1f}d  "
            f"TrainR2={train_r2:.4f}  Overfit={train_r2 - test_r2:+.4f}"
        )

    df_results = pd.DataFrame(rows)

    # Compute summary stats
    numeric_cols = [c for c in df_results.columns if c != "seed"]
    summary = df_results[numeric_cols].agg(["mean", "std"]).round(4)
    summary.index = ["MEAN", "STD"]
    summary.insert(0, "seed", summary.index)
    df_full = pd.concat([df_results, summary], ignore_index=True)

    # Save to CSV
    os.makedirs(os.path.dirname(output_csv), exist_ok=True)
    df_full.to_csv(output_csv, index=False)
    print(f"\n[ExperimentTracker] Results saved -> {output_csv}")

    # Print summary
    print("\n" + "=" * 70)
    print("  EXPERIMENT SUMMARY  (mean +/- std across seeds)")
    print("=" * 70)
    mean_row = df_results[numeric_cols].mean()
    std_row  = df_results[numeric_cols].std()
    print(f"  CLF Test Accuracy : {mean_row['clf_test_acc']:.2f}% +/- {std_row['clf_test_acc']:.2f}%")
    print(f"  CLF Test Macro F1 : {mean_row['clf_test_f1']:.4f} +/- {std_row['clf_test_f1']:.4f}")
    print(f"  CLF CV   Macro F1 : {mean_row['clf_cv_f1_mean']:.4f} +/- {std_row['clf_cv_f1_mean']:.4f}")
    print(f"  CLF Overfit Gap   : {mean_row['clf_overfit_gap']:.4f} (train F1 - test F1; <0.05 is good)")
    print(f"  REG Test R2       : {mean_row['reg_test_r2']:.4f} +/- {std_row['reg_test_r2']:.4f}")
    print(f"  REG Test MAE      : {mean_row['reg_test_mae']:.1f}d +/- {std_row['reg_test_mae']:.1f}d")
    print(f"  REG Overfit Gap   : {mean_row['reg_overfit_gap']:.4f} (train R2 - test R2)")

    # Stability warnings
    print("\n  STABILITY ANALYSIS:")
    if std_row["clf_test_f1"] > 0.015:
        print("  [WARN] Classifier F1 std > 0.015 — unstable across seeds.")
    else:
        print("  [OK]   Classifier is stable across seeds.")
    if std_row["reg_test_r2"] > 0.02:
        print("  [WARN] Regressor R2 std > 0.02 — unstable across seeds.")
    else:
        print("  [OK]   Regressor is stable across seeds.")
    if mean_row["clf_overfit_gap"] > 0.08:
        print("  [WARN] Classifier overfit gap > 0.08 — possible overfitting.")
    else:
        print("  [OK]   Classifier overfit gap is acceptable.")

    return df_full


def run_chronological_validation(
    X: pd.DataFrame,
    y_class: pd.Series,
    y_reg: pd.Series,
    df_dates: pd.Series,
) -> dict:
    """
    Validates models using a chronological (time-based) train/test split.

    Training: oldest 80% of cases by filing_date
    Testing:  newest 20% of cases

    This simulates real deployment where models predict on future cases.
    Returns metrics dict for both tasks.
    """
    import xgboost as xgb
    from sklearn.metrics import f1_score, accuracy_score, r2_score, mean_absolute_error

    print("\n" + "=" * 70)
    print("  CHRONOLOGICAL (TEMPORAL) VALIDATION")
    print("=" * 70)

    # Sort by date
    sort_idx = df_dates.argsort()
    split_pt = int(len(sort_idx) * 0.80)
    tr_idx   = sort_idx[:split_pt]
    te_idx   = sort_idx[split_pt:]

    X_tr, X_te       = X.iloc[tr_idx], X.iloc[te_idx]
    y_cls_tr, y_cls_te = y_class.iloc[tr_idx], y_class.iloc[te_idx]
    y_reg_tr, y_reg_te = y_reg.iloc[tr_idx], y_reg.iloc[te_idx]

    print(f"  Train: {len(X_tr):,} cases  |  Test: {len(X_te):,} cases")
    try:
        # Use positional indexing (iloc with position, not label)
        tr_last = int(tr_idx[-1])
        te_first = int(te_idx[0])
        sorted_dates = df_dates.reset_index(drop=True)
        print(f"  Train dates: up to {sorted_dates.iloc[tr_last]}")
        print(f"  Test  dates: from {sorted_dates.iloc[te_first]}")
    except Exception:
        pass  # date display is optional

    # Classifier
    clf = xgb.XGBClassifier(
        n_estimators=300, max_depth=8, learning_rate=0.07,
        subsample=0.85, colsample_bytree=0.85, min_child_weight=3,
        gamma=0.1, objective="multi:softprob", num_class=3,
        eval_metric="mlogloss", use_label_encoder=False,
        n_jobs=1, random_state=42, verbosity=0,
    )
    clf.fit(X_tr, y_cls_tr)
    preds_cls = clf.predict(X_te)
    chrono_acc = float(accuracy_score(y_cls_te, preds_cls))
    chrono_f1  = float(f1_score(y_cls_te, preds_cls, average="macro"))

    # Regressor
    reg = xgb.XGBRegressor(
        n_estimators=300, max_depth=8, learning_rate=0.07,
        subsample=0.85, colsample_bytree=0.85, min_child_weight=3,
        gamma=0.1, objective="reg:squarederror",
        n_jobs=1, random_state=42, verbosity=0,
    )
    reg.fit(X_tr, y_reg_tr)
    preds_reg = np.maximum(1.0, reg.predict(X_te))
    chrono_r2  = float(r2_score(y_reg_te, preds_reg))
    chrono_mae = float(mean_absolute_error(y_reg_te, preds_reg))

    print(f"\n  CLF Temporal: Acc={chrono_acc*100:.2f}%  Macro-F1={chrono_f1:.4f}")
    print(f"  REG Temporal: R2={chrono_r2:.4f}  MAE={chrono_mae:.1f} days")
    print("\n  NOTE: Temporal performance is typically lower than random-split.")
    print("  A large gap indicates the model may not generalise well to future cases.")
    print("  Since this is synthetic data, interpret temporal results with caution.")

    return {
        "clf_temporal_acc": round(chrono_acc * 100, 2),
        "clf_temporal_f1":  round(chrono_f1, 4),
        "reg_temporal_r2":  round(chrono_r2, 4),
        "reg_temporal_mae": round(chrono_mae, 1),
    }

