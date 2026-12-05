"""
CourtMind ML — explainability/shap_explainer.py

Uses SHAP (SHapley Additive exPlanations) to explain predictions from both
Priority 1 (Delay Risk Classifier) and Priority 2 (Duration Regressor).
"""

import os
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import shap


class CourtMindExplainer:
    """
    SHAP-based explainability for CourtMind ML predictions.

    For tree-based models (Random Forest, XGBoost):
        Uses TreeExplainer — fast, exact SHAP values.

    For linear/other models:
        Uses LinearExplainer or KernelExplainer fallback.
    """

    def __init__(self, model: Any, feature_names: List[str], model_type: str = "tree") -> None:
        """
        Args:
            model       : Trained sklearn/XGBoost model.
            feature_names : List of feature column names (must match training order).
            model_type  : 'tree' (default) | 'linear' | 'kernel'
        """
        self.model = model
        self.feature_names = feature_names
        self.model_type = model_type
        self.explainer: Any = None

    # ------------------------------------------------------------------ #
    # Fit explainer
    # ------------------------------------------------------------------ #

    def fit(self, X_background: pd.DataFrame) -> None:
        """
        Fits the SHAP explainer on a background sample (100–500 rows recommended).
        Call once after model training.
        """
        X_arr = X_background[self.feature_names].values.astype(float)

        if self.model_type == "tree":
            self.explainer = shap.TreeExplainer(self.model)
            print(f"[SHAP] TreeExplainer fitted on {len(X_arr)} background samples.")
        elif self.model_type == "linear":
            self.explainer = shap.LinearExplainer(self.model, X_arr)
            print(f"[SHAP] LinearExplainer fitted.")
        else:
            bg = shap.sample(X_arr, 100)
            self.explainer = shap.KernelExplainer(self.model.predict_proba, bg)
            print(f"[SHAP] KernelExplainer fitted (slow — only use for non-tree models).")

    # ------------------------------------------------------------------ #
    # Global explanation
    # ------------------------------------------------------------------ #

    def global_feature_importance(
        self, X: pd.DataFrame, task: str = "classification"
    ) -> pd.DataFrame:
        """
        Computes mean |SHAP| per feature across all rows — global feature importance.

        Args:
            X    : Feature DataFrame (must use the same column order as training).
            task : 'classification' or 'regression'

        Returns:
            DataFrame with 'feature' and 'mean_abs_shap' sorted descending.
        """
        if self.explainer is None:
            raise RuntimeError("Call fit() before computing explanations.")

        X_arr = X[self.feature_names].values.astype(float)
        shap_values = self.explainer.shap_values(X_arr)

        # For multi-class classifiers shap_values is list[n_classes] of (n,f)
        # or a single (n, f, n_classes) array depending on SHAP version
        if isinstance(shap_values, list):
            # list of arrays shape (n_samples, n_features) — one per class
            stacked = np.stack([np.abs(sv) for sv in shap_values], axis=0)  # (k, n, f)
            abs_mean = stacked.mean(axis=0).mean(axis=0)                      # (f,)
        elif shap_values.ndim == 3:
            # (n_samples, n_features, n_classes)
            abs_mean = np.abs(shap_values).mean(axis=(0, 2))                  # (f,)
        else:
            abs_mean = np.abs(shap_values).mean(axis=0)                       # (f,)

        importance_df = pd.DataFrame({
            "feature": self.feature_names,
            "mean_abs_shap": abs_mean,
        }).sort_values("mean_abs_shap", ascending=False).reset_index(drop=True)

        return importance_df

    # ------------------------------------------------------------------ #
    # Local (per-case) explanation
    # ------------------------------------------------------------------ #

    def explain_case(
        self, case_df: pd.DataFrame, task: str = "classification"
    ) -> Dict[str, Any]:
        """
        Explains a single court case prediction.

        For multiclass XGBoost (multi:softprob):
        - SHAP values are per-class, explaining the log-odds of each class.
        - We select values for the PREDICTED class (highest probability class).
        - Positive SHAP = pushes prediction TOWARD the predicted class.
        - Negative SHAP = pushes prediction AWAY from the predicted class.

        Returns:
            dict with:
            - 'feature_contributions': sorted feature→shap for PREDICTED class
            - 'base_value': model's expected log-odds for predicted class
            - 'predicted_value': base + sum(shap) ≈ model's log-odds output
            - 'predicted_class_index': int (0=Low, 1=Medium, 2=High)
            - 'predicted_class_label': str
        """
        if self.explainer is None:
            raise RuntimeError("Call fit() before explaining cases.")

        X_arr = case_df[self.feature_names].values.astype(float)
        shap_vals = self.explainer.shap_values(X_arr)

        # Get predicted class index from model probabilities
        probs = self.model.predict_proba(X_arr)[0]
        pred_class = int(np.argmax(probs))

        # Map class index to label
        class_labels = {0: "Low", 1: "Medium", 2: "High"}

        # Extract SHAP values for the predicted class
        # Older SHAP: list[n_classes] of (n_samples, n_features)
        # Newer SHAP: ndarray of shape (n_samples, n_features, n_classes)
        if isinstance(shap_vals, list):
            sv = np.array(shap_vals[pred_class][0], dtype=float).ravel()
            ev = self.explainer.expected_value
            base = float(ev[pred_class]) if hasattr(ev, "__len__") else float(ev)
        elif np.array(shap_vals).ndim == 3:
            sv = np.array(shap_vals)[0, :, pred_class].ravel()
            ev = self.explainer.expected_value
            base = float(ev[pred_class]) if hasattr(ev, "__len__") else float(ev)
        else:
            sv = np.array(shap_vals[0], dtype=float).ravel()
            ev = self.explainer.expected_value
            base = float(ev) if not hasattr(ev, "__len__") else float(ev[0])

        contribs = dict(zip(self.feature_names, sv.tolist()))
        contribs_sorted = dict(
            sorted(contribs.items(), key=lambda x: abs(x[1]), reverse=True)
        )

        return {
            "feature_contributions":  contribs_sorted,
            "base_value":             float(base),
            "predicted_value":        float(base + sv.sum()),
            "predicted_class_index":  pred_class,
            "predicted_class_label":  class_labels.get(pred_class, str(pred_class)),
        }

    # ------------------------------------------------------------------ #
    # Save top-N importance to CSV
    # ------------------------------------------------------------------ #

    def save_importance(
        self, X: pd.DataFrame, output_path: str, top_n: int = 20
    ) -> None:
        """Saves top-N global feature importance to CSV."""
        df_imp = self.global_feature_importance(X).head(top_n)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        df_imp.to_csv(output_path, index=False)
        print(f"[SHAP] Top-{top_n} feature importance saved -> {output_path}")
        print(df_imp.head(10).to_string(index=False))
