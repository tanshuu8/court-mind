"""
CourtMind ML — inference/pipeline.py

Single-entry-point inference pipeline for both tasks:

  Priority 1 — Case Delay Risk (Low / Medium / High)
  Priority 2 — Remaining Case Duration (days + months)

Also returns SHAP local feature contributions for the prediction.

Usage (standalone)::

    from inference.pipeline import CourtMindInference

    engine = CourtMindInference()
    result = engine.predict({
        "court_type":             "District & Sessions Court",
        "case_type":              "Original Suit (Civil Property)",
        "number_of_hearings":     8,
        "number_of_adjournments": 4,
        "judge_transfer_count":   1,
        "filing_date":            "2023-01-15",
        "first_hearing_date":     "2023-02-28",
        "acts_sections":          "Code of Civil Procedure 1908",
    })
    print(result)

See inference/README.md for full documentation.
"""

import os
import sys
import warnings
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

# ------------------------------------------------------------------ #
# Path bootstrap (works when called from ml/ root or any sub-dir)
# ------------------------------------------------------------------ #

_ML_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

from inference.validators import InputValidator, ValidationError  # noqa: E402
from explainability.shap_explainer import CourtMindExplainer     # noqa: E402

_SAVED = os.path.join(_ML_DIR, "models", "saved_models")

# ------------------------------------------------------------------ #
# Result schema (plain dict — no external dependency)
# ------------------------------------------------------------------ #
#
# {
#   "risk_tier":          int           0=Low / 1=Medium / 2=High
#   "risk_label":         str           "Low" / "Medium" / "High"
#   "confidence_pct":     float         e.g. 88.3
#   "probabilities": {
#       "low": float, "medium": float, "high": float  (percentages, sum ~100)
#   }
#   "remaining_days":     int           >= 1
#   "remaining_months":   float
#   "expected_disposal_date": str       "YYYY-MM-DD"
#   "confidence_range_days": [int, int] +/- 18% interval (not a statistical CI)
#   "shap_contributions": {feature: float, ...}  sorted by |shap|
#   "classifier_model":   str           e.g. "XGBoost"
#   "regressor_model":    str
#   "warnings":           [str]         non-fatal issues
# }


class CourtMindInference:
    """
    Reusable inference engine for CourtMind ML.

    Loads all three artifacts once at construction time and keeps them
    in memory for fast repeated predictions.

    Artifact paths (relative to ml/)::

        models/saved_models/case_delay_classifier.joblib
        models/saved_models/case_duration_regressor.joblib
        models/saved_models/feature_engineer.joblib
        models/saved_models/shap_background.joblib   (optional, used for SHAP)
    """

    _CONFIDENCE_MARGIN = 0.18   # +/- 18% for duration interval (not a stat CI)

    def __init__(
        self,
        classifier_path:  Optional[str] = None,
        regressor_path:   Optional[str] = None,
        engineer_path:    Optional[str] = None,
        shap_bg_path:     Optional[str] = None,
    ) -> None:
        clf_path = classifier_path or os.path.join(_SAVED, "case_delay_classifier.joblib")
        reg_path = regressor_path  or os.path.join(_SAVED, "case_duration_regressor.joblib")
        eng_path = engineer_path   or os.path.join(_SAVED, "feature_engineer.joblib")
        bg_path  = shap_bg_path    or os.path.join(_SAVED, "shap_background.joblib")

        for label, path in [
            ("Classifier",      clf_path),
            ("Regressor",       reg_path),
            ("FeatureEngineer", eng_path),
        ]:
            if not os.path.exists(path):
                raise FileNotFoundError(
                    f"[CourtMindInference] {label} artifact not found: {path}\n"
                    "Run ml/train.py first to generate model files."
                )

        clf_payload = joblib.load(clf_path)
        reg_payload = joblib.load(reg_path)

        self._clf_model      = clf_payload["model"]
        self._clf_name       = clf_payload.get("model_name", "unknown")
        self._class_labels   = clf_payload.get("class_labels", {0: "Low", 1: "Medium", 2: "High"})
        self._feature_names: List[str] = clf_payload.get("feature_names", [])

        # Verify class ordering via model's own classes_ attribute
        self._clf_classes: np.ndarray = getattr(
            self._clf_model, "classes_", np.array([0, 1, 2])
        )

        self._reg_model = reg_payload["model"]
        self._reg_name  = reg_payload.get("model_name", "unknown")

        self._engineer = joblib.load(eng_path)

        # Load saved SHAP background dataset (200-row representative sample)
        # Falls back to None; SHAP will use the input row itself in that case
        self._shap_background: Optional[pd.DataFrame] = None
        if os.path.exists(bg_path):
            try:
                self._shap_background = joblib.load(bg_path)
            except Exception:
                pass  # background is optional

        # Lazy SHAP explainer (fitted once on first predict call)
        self._clf_explainer: Optional[CourtMindExplainer] = None

        self._validator = InputValidator()

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def predict(self, raw_input: Dict[str, Any]) -> Dict[str, Any]:
        """
        Run the full inference pipeline for a single court case.

        Args:
            raw_input: Dict of field -> value. See module docstring for fields.

        Returns:
            InferenceResult dict (see schema above).

        Raises:
            ValidationError: if the input is completely unrecoverable.
        """
        # 1. Validate & sanitise input
        clean, issues = self._validator.validate(raw_input)

        # 2. Build feature vector (matches training schema exactly)
        X = self._build_features(clean)

        # 3. Priority 1 — Delay Risk Classification
        risk = self._classify(X)

        # 4. Priority 2 — Duration Regression (guaranteed non-negative)
        duration = self._regress(X)

        # 5. SHAP local explanation (best-effort, never crashes prediction)
        shap_contribs = self._explain(X)

        return {
            # --- Priority 1 ---
            "risk_tier":      risk["tier"],
            "risk_label":     risk["label"],
            "confidence_pct": risk["confidence"],
            "probabilities":  risk["probabilities"],

            # --- Priority 2 ---
            "remaining_days":         duration["days"],
            "remaining_months":       duration["months"],
            "expected_disposal_date": duration["disposal_date"],
            "confidence_range_days":  duration["range_days"],

            # --- Explainability ---
            "shap_contributions": shap_contribs,

            # --- Meta ---
            "classifier_model": self._clf_name,
            "regressor_model":  self._reg_name,
            "warnings":         issues,
        }

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _build_features(self, clean: Dict[str, Any]) -> pd.DataFrame:
        """Convert clean dict -> feature DataFrame using the fitted engineer."""
        df = pd.DataFrame([clean])
        X = self._engineer.transform(df)
        # Safety: replace any NaN or Inf that may have slipped through
        X = X.replace([np.inf, -np.inf], 0.0).fillna(0.0)
        return X

    def _classify(self, X: pd.DataFrame) -> Dict[str, Any]:
        """
        Run classifier and map probabilities using model.classes_ ordering.
        This guards against label encoding mismatches.
        """
        raw_pred = int(self._clf_model.predict(X)[0])
        probs_arr = self._clf_model.predict_proba(X)[0]  # len == len(classes_)

        # Build class -> probability mapping using actual classes_ ordering
        class_prob = {
            int(cls): float(probs_arr[i])
            for i, cls in enumerate(self._clf_classes)
        }

        prob_low    = round(class_prob.get(0, 0.0) * 100, 1)
        prob_medium = round(class_prob.get(1, 0.0) * 100, 1)
        prob_high   = round(class_prob.get(2, 0.0) * 100, 1)

        confidence = round(class_prob.get(raw_pred, 0.0) * 100, 1)

        return {
            "tier":       raw_pred,
            "label":      self._class_labels.get(raw_pred, "Unknown"),
            "confidence": confidence,
            "probabilities": {
                "low":    prob_low,
                "medium": prob_medium,
                "high":   prob_high,
            },
        }

    def _regress(self, X: pd.DataFrame) -> Dict[str, Any]:
        """Predict remaining duration, guaranteed non-negative (>= 1 day)."""
        raw_days = float(self._reg_model.predict(X)[0])
        days   = max(1.0, raw_days)   # enforce non-negative requirement
        months = round(days / 30.4, 1)
        lo     = max(1, int(days * (1 - self._CONFIDENCE_MARGIN)))
        hi     = int(days * (1 + self._CONFIDENCE_MARGIN))
        disposal = (datetime.now() + timedelta(days=int(round(days)))).strftime("%Y-%m-%d")
        return {
            "days":          int(round(days)),
            "months":        months,
            "disposal_date": disposal,
            "range_days":    [lo, hi],
        }

    def _explain(self, X: pd.DataFrame) -> Dict[str, float]:
        """
        Returns SHAP feature contributions for the predicted class.
        Uses the saved 200-row background dataset when available (better than
        using the 1-row input as background, which was the previous approach).
        Fits the explainer lazily (once per engine lifetime).
        """
        try:
            if self._clf_explainer is None:
                # Use representative background if available, else fall back to X
                bg = self._shap_background if self._shap_background is not None else X
                self._clf_explainer = CourtMindExplainer(
                    self._clf_model, self._feature_names, model_type="tree"
                )
                self._clf_explainer.fit(bg)

            local = self._clf_explainer.explain_case(X, task="classification")
            return local["feature_contributions"]
        except Exception as exc:
            # SHAP is best-effort — never crash the main prediction
            return {"_shap_error": str(exc)[:120]}
