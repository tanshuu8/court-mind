"""
CourtMind - backend/ml package
===============================

This package is a lightweight bridge that makes the CourtMind ML inference
engine accessible from within the backend service.

The authoritative ML code and trained model artifacts live in::

    court-mind/ml/

This module adds that directory to ``sys.path`` so ``backend/app/services/ml_service.py``
can import::

    from inference.pipeline import CourtMindInference

**No ML code is duplicated here.**  All training, feature engineering, preprocessing
and SHAP logic remains in ``court-mind/ml/``.

Saved model artifacts (joblib files) are at::

    court-mind/ml/models/saved_models/
      ├── case_delay_classifier.joblib
      ├── case_duration_regressor.joblib
      ├── feature_engineer.joblib
      └── shap_background.joblib

To regenerate artifacts::

    cd court-mind
    python ml/train.py

To run inference manually::

    cd court-mind
    python -c "
    import sys; sys.path.insert(0, 'ml')
    from inference.pipeline import CourtMindInference
    engine = CourtMindInference()
    result = engine.predict({
        'court_type': 'District & Sessions Court',
        'case_type':  'Original Suit (Civil Property)',
        'number_of_hearings': 8,
        'number_of_adjournments': 4,
        'judge_transfer_count': 1,
        'filing_date': '2023-01-15',
        'first_hearing_date': '2023-02-28',
    })
    print(result['risk_label'], result['remaining_days'])
    "
"""

import os
import sys

# Resolve the ML package directory (court-mind/ml/)
_THIS_DIR    = os.path.dirname(os.path.abspath(__file__))   # backend/ml/
_BACKEND_DIR = os.path.dirname(_THIS_DIR)                   # backend/
_ML_DIR      = os.path.join(os.path.dirname(_BACKEND_DIR), "ml")  # court-mind/ml/

if os.path.isdir(_ML_DIR) and _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

# Expose the ML directory path for use by ml_service.py
ML_DIR = _ML_DIR

