"""
CourtMind ML — models/classifier.py
Wrapper for the trained Priority 1 Delay Risk classifier.
"""

import os
import joblib
import numpy as np
import pandas as pd
from typing import Any, Dict, Optional


SAVED_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "saved_models"))
CLASS_LABELS = {0: "Low", 1: "Medium", 2: "High"}


class DelayRiskClassifier:
    """
    Wraps the best-performing trained classifier (RF or XGBoost).
    Loaded from: models/saved_models/case_delay_classifier.joblib
    """

    def __init__(self) -> None:
        self.model: Any = None
        self.feature_names: list = []
        self.model_name: str = ""

    def load(self, path: Optional[str] = None) -> None:
        path = path or os.path.join(SAVED_DIR, "case_delay_classifier.joblib")
        payload = joblib.load(path)
        self.model = payload["model"]
        self.feature_names = payload.get("feature_names", [])
        self.model_name = payload.get("model_name", "Unknown")
        print(f"[Classifier] Loaded '{self.model_name}' with {len(self.feature_names)} features.")

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return self.model.predict(X)

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        return self.model.predict_proba(X)

    def predict_with_confidence(self, X: pd.DataFrame) -> Dict[str, Any]:
        pred = int(self.predict(X)[0])
        probs = self.predict_proba(X)[0]
        return {
            "risk_tier":    pred,
            "risk_label":   CLASS_LABELS[pred],
            "confidence":   round(float(probs[pred]) * 100, 1),
            "probabilities": {
                "low":    round(float(probs[0]) * 100, 1),
                "medium": round(float(probs[1]) * 100, 1),
                "high":   round(float(probs[2]) * 100, 1),
            },
        }
