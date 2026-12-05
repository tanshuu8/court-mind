"""
CourtMind ML — models/regressor.py
Wrapper for the trained Priority 2 Remaining Duration regressor.
"""

import os
import joblib
import numpy as np
import pandas as pd
from datetime import datetime, timedelta
from typing import Any, Dict, Optional


SAVED_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "saved_models"))


class CaseDurationRegressor:
    """
    Wraps the best-performing trained regressor (RF or XGBoost).
    Loaded from: models/saved_models/case_duration_regressor.joblib
    """

    def __init__(self) -> None:
        self.model: Any = None
        self.feature_names: list = []
        self.model_name: str = ""

    def load(self, path: Optional[str] = None) -> None:
        path = path or os.path.join(SAVED_DIR, "case_duration_regressor.joblib")
        payload = joblib.load(path)
        self.model = payload["model"]
        self.feature_names = payload.get("feature_names", [])
        self.model_name = payload.get("model_name", "Unknown")
        print(f"[Regressor]  Loaded '{self.model_name}' with {len(self.feature_names)} features.")

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.maximum(10.0, self.model.predict(X))

    def predict_with_interval(self, X: pd.DataFrame, margin: float = 0.18) -> Dict[str, Any]:
        days = float(self.predict(X)[0])
        months = round(days / 30.4, 1)
        lo = max(7, int(days * (1 - margin)))
        hi = int(days * (1 + margin))
        disposal = datetime.now() + timedelta(days=int(round(days)))
        return {
            "estimated_remaining_days":   int(round(days)),
            "estimated_remaining_months": months,
            "confidence_range_days":      [lo, hi],
            "confidence_range_months":    [round(lo / 30.4, 1), round(hi / 30.4, 1)],
            "expected_disposal_date":     disposal.strftime("%Y-%m-%d"),
        }
