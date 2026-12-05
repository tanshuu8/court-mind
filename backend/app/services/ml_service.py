"""
CourtMind — ML Inference Service (backend/app/services/ml_service.py)

Loads the CourtMind ML inference engine once at startup and provides
a singleton for use across all API requests.

The ML models live in court-mind/ml/ and are imported here via sys.path.
The path is bootstrapped by the backend/ml bridge package (__init__.py),
which ensures court-mind/ml/ is on sys.path before the first import.
This keeps ML code self-contained in /ml with no duplication.
"""

import os
import sys
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ #
# Path bootstrap — use the backend/ml bridge package
# ------------------------------------------------------------------ #

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # backend/app/
_PROJECT_DIR = os.path.dirname(_BACKEND_DIR)                                 # backend/
_ML_DIR      = os.path.join(os.path.dirname(_PROJECT_DIR), "ml")            # court-mind/ml/

if os.path.isdir(_ML_DIR) and _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

# ------------------------------------------------------------------ #
# Singleton engine
# ------------------------------------------------------------------ #

_engine: Optional[object] = None
_load_error: Optional[str] = None


def get_ml_engine():
    """
    Returns the loaded CourtMindInference singleton.
    Raises RuntimeError if models failed to load at startup.
    """
    global _engine, _load_error
    if _load_error:
        raise RuntimeError(
            f"ML engine failed to load at startup: {_load_error}. "
            "Run court-mind/ml/train.py to regenerate model artifacts."
        )
    if _engine is None:
        raise RuntimeError("ML engine has not been initialised yet. Check startup logs.")
    return _engine


def load_ml_engine() -> dict:
    """
    Loads the ML inference engine at application startup.
    Called once from app lifespan. Returns status dict.
    """
    global _engine, _load_error

    try:
        from inference.pipeline import CourtMindInference  # type: ignore
        _engine = CourtMindInference()

        # Gather status info
        feature_count      = len(getattr(_engine._engineer, "columns_", []))
        shap_bg_rows       = len(_engine._shap_background) if _engine._shap_background is not None else 0
        saved_path         = os.path.join(_ML_DIR, "models", "saved_models")

        logger.info(
            "[MLService] Engine loaded. Classifier=%s  Regressor=%s  Features=%d  SHAP-BG=%d",
            _engine._clf_name, _engine._reg_name, feature_count, shap_bg_rows,
        )
        return {
            "status": "ready",
            "classifier_model": _engine._clf_name,
            "regressor_model":  _engine._reg_name,
            "feature_count":    feature_count,
            "shap_background_rows": shap_bg_rows,
            "artifacts_path":   saved_path,
            "message": "",
        }

    except FileNotFoundError as exc:
        msg = str(exc)
        _load_error = msg
        logger.error("[MLService] Artifact missing: %s", msg)
        return {
            "status": "unavailable",
            "classifier_model": "",
            "regressor_model": "",
            "feature_count": 0,
            "shap_background_rows": 0,
            "artifacts_path": "",
            "message": msg,
        }
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        _load_error = msg
        logger.error("[MLService] Unexpected load error: %s", msg)
        return {
            "status": "unavailable",
            "classifier_model": "",
            "regressor_model": "",
            "feature_count": 0,
            "shap_background_rows": 0,
            "artifacts_path": "",
            "message": msg,
        }


def run_prediction(raw_input: dict) -> dict:
    """
    Runs the full ML inference pipeline for a single case.

    Args:
        raw_input: dict matching MLPredictRequest fields.

    Returns:
        dict matching MLPredictResponse structure.

    Raises:
        RuntimeError: if the engine is not loaded.
        ValidationError: if input contains leaking/target columns.
    """
    engine = get_ml_engine()
    return engine.predict(raw_input)


def get_ml_status() -> dict:
    """Returns current ML engine status (for the /ml/status endpoint)."""
    global _engine, _load_error

    if _load_error:
        return {
            "status": "unavailable",
            "classifier_model": "",
            "regressor_model": "",
            "feature_count": 0,
            "shap_background_rows": 0,
            "artifacts_path": "",
            "message": _load_error,
        }
    if _engine is None:
        return {
            "status": "unavailable",
            "classifier_model": "",
            "regressor_model": "",
            "feature_count": 0,
            "shap_background_rows": 0,
            "artifacts_path": "",
            "message": "Engine not yet initialised.",
        }

    feature_count  = len(getattr(_engine._engineer, "columns_", []))
    shap_bg_rows   = len(_engine._shap_background) if _engine._shap_background is not None else 0
    saved_path     = os.path.join(_ML_DIR, "models", "saved_models")

    return {
        "status": "ready",
        "classifier_model": _engine._clf_name,
        "regressor_model":  _engine._reg_name,
        "feature_count":    feature_count,
        "shap_background_rows": shap_bg_rows,
        "artifacts_path":   saved_path,
        "message": "",
    }

