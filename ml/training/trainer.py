"""
CourtMind ML — training/trainer.py

Trains Priority 1 (Delay Risk Classifier) and Priority 2 (Duration Regressor).
Candidates: Dummy (baseline) | Random Forest | XGBoost
Best model is selected by 5-fold CV score, then saved.
"""

import os
import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import joblib
from typing import Any, Dict, Tuple

from sklearn.dummy import DummyClassifier, DummyRegressor
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.model_selection import cross_val_score, StratifiedKFold, KFold
import xgboost as xgb

SAVED_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "models", "saved_models")
)


# ======================================================================= #
# Priority 1 — Classifier
# ======================================================================= #

class DelayRiskTrainer:
    """
    Trains baseline + production classifiers for 3-class Delay Risk prediction.
    Candidates: Dummy | Random Forest | XGBoost
    Winner selected by 5-fold Macro-F1.
    """

    LABELS = {0: "Low", 1: "Medium", 2: "High"}

    def __init__(self) -> None:
        self.best_model: Any = None
        self.best_name: str = ""
        self.feature_names: list = []

    def run(
        self,
        X_train: pd.DataFrame, y_train: pd.Series,
        X_test: pd.DataFrame,  y_test: pd.Series,
    ) -> Dict[str, Any]:
        self.feature_names = list(X_train.columns)

        candidates = {
            "Dummy (Stratified)": DummyClassifier(strategy="stratified", random_state=42),
            "Random Forest": RandomForestClassifier(
                n_estimators=200,
                max_depth=16,
                min_samples_leaf=2,
                class_weight="balanced_subsample",
                n_jobs=1,
                random_state=42,
            ),
            "XGBoost": xgb.XGBClassifier(
                n_estimators=300,
                max_depth=8,
                learning_rate=0.07,
                subsample=0.85,
                colsample_bytree=0.85,
                min_child_weight=3,
                gamma=0.1,
                objective="multi:softprob",
                num_class=3,
                eval_metric="mlogloss",
                use_label_encoder=False,
                n_jobs=1,
                random_state=42,
                verbosity=0,
            ),
        }

        cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
        results: Dict[str, Any] = {}
        best_f1 = -1.0

        print("\n[Priority 1] Classifier Comparison (5-fold CV macro-F1):")
        for name, clf in candidates.items():
            clf.fit(X_train, y_train)
            scores = cross_val_score(clf, X_train, y_train, cv=cv,
                                     scoring="f1_macro", n_jobs=1)
            cv_f1   = float(np.mean(scores))
            test_acc = float(clf.score(X_test, y_test))
            results[name] = {
                "cv_f1_macro":   round(cv_f1, 4),
                "test_accuracy": round(test_acc * 100, 2),
            }
            print(f"  {name:28s} | CV F1: {cv_f1:.4f} | Test Acc: {test_acc*100:.2f}%")
            if cv_f1 > best_f1:
                best_f1 = cv_f1
                self.best_model = clf
                self.best_name  = name

        print(f"  => Best Classifier: [{self.best_name}]  CV F1 = {best_f1:.4f}")
        return results

    def save(self, path: str = None) -> str:
        path = path or os.path.join(SAVED_DIR, "case_delay_classifier.joblib")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        joblib.dump({
            "model":         self.best_model,
            "feature_names": self.feature_names,
            "model_name":    self.best_name,
            "class_labels":  self.LABELS,
        }, path)
        print(f"[Priority 1] Saved [{self.best_name}] -> {path}")
        return path


# ======================================================================= #
# Priority 2 — Regressor
# ======================================================================= #

class DurationTrainer:
    """
    Trains baseline + production regressors for Remaining Duration in Days.
    Candidates: Dummy | Random Forest | XGBoost
    Winner selected by 5-fold CV R².
    """

    def __init__(self) -> None:
        self.best_model: Any = None
        self.best_name: str = ""
        self.feature_names: list = []

    def run(
        self,
        X_train: pd.DataFrame, y_train: pd.Series,
        X_test: pd.DataFrame,  y_test: pd.Series,
    ) -> Dict[str, Any]:
        self.feature_names = list(X_train.columns)

        candidates = {
            "Dummy (Mean)": DummyRegressor(strategy="mean"),
            "Random Forest": RandomForestRegressor(
                n_estimators=200,
                max_depth=16,
                min_samples_leaf=3,
                n_jobs=1,
                random_state=42,
            ),
            "XGBoost": xgb.XGBRegressor(
                n_estimators=300,
                max_depth=8,
                learning_rate=0.07,
                subsample=0.85,
                colsample_bytree=0.85,
                min_child_weight=3,
                gamma=0.1,
                objective="reg:squarederror",
                n_jobs=1,
                random_state=42,
                verbosity=0,
            ),
        }

        cv = KFold(n_splits=5, shuffle=True, random_state=42)
        results: Dict[str, Any] = {}
        best_r2 = -np.inf

        print("\n[Priority 2] Regressor Comparison (5-fold CV R2):")
        for name, reg in candidates.items():
            reg.fit(X_train, y_train)
            scores = cross_val_score(reg, X_train, y_train, cv=cv,
                                     scoring="r2", n_jobs=1)
            cv_r2 = float(np.mean(scores))
            preds = reg.predict(X_test)
            mae   = float(np.mean(np.abs(y_test.values - preds)))
            results[name] = {
                "cv_r2":          round(cv_r2, 4),
                "test_mae_days":  round(mae, 1),
                "test_mae_months": round(mae / 30.4, 1),
            }
            print(f"  {name:28s} | CV R2: {cv_r2:.4f} | Test MAE: {mae:.1f} days "
                  f"(~{mae/30.4:.1f} months)")
            if cv_r2 > best_r2:
                best_r2 = cv_r2
                self.best_model = reg
                self.best_name  = name

        print(f"  => Best Regressor: [{self.best_name}]  CV R2 = {best_r2:.4f}")
        return results

    def save(self, path: str = None) -> str:
        path = path or os.path.join(SAVED_DIR, "case_duration_regressor.joblib")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        joblib.dump({
            "model":         self.best_model,
            "feature_names": self.feature_names,
            "model_name":    self.best_name,
        }, path)
        print(f"[Priority 2] Saved [{self.best_name}] -> {path}")
        return path
