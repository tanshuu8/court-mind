"""
CourtMind ML — inference/validators.py

Input validation layer that runs BEFORE feature engineering.

Responsibilities:
- Coerce / fill missing fields to safe defaults
- Guard against target-leaking columns (total_duration_days etc.)
- Validate date formats and numeric ranges
- Flag (not crash) on unseen categorical values
"""

import warnings
from datetime import datetime
from typing import Any, Dict, List, Tuple

# ------------------------------------------------------------------ #
# Constants
# ------------------------------------------------------------------ #

# Fields that come from the FUTURE / ground-truth — must never be
# present at inference time (data-leakage guard).
LEAKING_FIELDS: List[str] = [
    "total_duration_days",
    "remaining_duration_days",
    "remaining_duration_months",
    "target_delay_risk",
    "target_delay_label",
    "disposal_date",
]

# Minimal set of fields that must be present (or will be safely defaulted).
REQUIRED_FIELDS: List[str] = [
    "court_type",
    "case_type",
    "number_of_hearings",
]

# Numeric fields with their (min_allowed, max_allowed, default_if_missing)
NUMERIC_GUARDS: Dict[str, Tuple[float, float, float]] = {
    "elapsed_days":           (1,   36500, 90.0),
    "number_of_hearings":     (1,   500,   3.0),
    "number_of_adjournments": (0,   500,   0.0),
    "judge_transfer_count":   (0,   20,    0.0),
    "female_petitioner":      (0,   1,     0.0),
    "female_defendant":       (0,   1,     0.0),
}

# Known categorical values seen during training (for warning, not crashing)
KNOWN_COURT_TYPES = {
    "High Court",
    "District & Sessions Court",
    "Magistrate Court",
    "Commercial Court",
    "Subordinate Civil Court",
}
KNOWN_CASE_TYPES = {
    "Original Suit (Civil Property)",
    "Criminal Case (Warrant/Trial)",
    "Bail Application (Crpc 439)",
    "Negotiable Instruments Act (Cheque Bounce S.138)",
    "Motor Accident Claims (Mact)",
    "Commercial Dispute (Commercial Courts Act)",
    "Family Court Matrimonial Petition",
    "Writ Petition (Constitutional / Hc)",
    "Arbitration Section 34 / 9",
    "Summary Criminal Case",
    "Execution Petition",
    "Land Acquisition Reference",
}


class ValidationError(ValueError):
    """Raised when input is unrecoverable (e.g., all required fields missing)."""


class InputValidator:
    """
    Validates and sanitises a raw inference input dict.

    Usage::

        validator = InputValidator()
        clean, warnings_list = validator.validate(raw_input_dict)
    """

    def validate(self, raw: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
        """
        Validate and coerce raw input.

        Args:
            raw: Dict of field -> value from caller.

        Returns:
            (clean_dict, warnings_list)
            clean_dict     : sanitised, safe dict ready for FeatureEngineer
            warnings_list  : non-fatal issues detected (unseen categories, clamped values, etc.)

        Raises:
            ValidationError: if the input is completely unrecoverable.
        """
        issues: List[str] = []
        out: Dict[str, Any] = {}

        # 1. Data-leakage guard: reject future / target columns
        leaking = [f for f in LEAKING_FIELDS if f in raw]
        if leaking:
            raise ValidationError(
                f"Input contains target / future columns that must NOT be present at "
                f"inference time (data leakage): {leaking}. "
                "Remove them before calling the inference pipeline."
            )

        # 2. Required fields check
        missing_required = [f for f in REQUIRED_FIELDS if not raw.get(f)]
        if len(missing_required) == len(REQUIRED_FIELDS):
            raise ValidationError(
                "Input is missing ALL required fields. "
                f"At minimum provide: {REQUIRED_FIELDS}"
            )
        for f in missing_required:
            issues.append(f"Required field '{f}' missing — will use default.")

        # 3. Categorical fields: title-case + unseen-category warning
        for field, known_set in [("court_type", KNOWN_COURT_TYPES),
                                   ("case_type", KNOWN_CASE_TYPES)]:
            val = str(raw.get(field, "")).strip().title()
            if not val:
                val = "District & Sessions Court" if field == "court_type" else "Original Suit (Civil Property)"
                issues.append(f"'{field}' missing — defaulting to '{val}'.")
            elif val not in known_set:
                issues.append(
                    f"'{field}' value '{val}' was not seen during training. "
                    "Prediction will proceed but may be less reliable."
                )
            out[field] = val

        # 4. Numeric fields: coerce, clip, default
        for field, (lo, hi, default) in NUMERIC_GUARDS.items():
            raw_val = raw.get(field)
            if raw_val is None or str(raw_val).strip() == "":
                out[field] = default
                issues.append(f"'{field}' missing — using default {default}.")
                continue
            try:
                v = float(raw_val)
            except (ValueError, TypeError):
                out[field] = default
                issues.append(f"'{field}' = '{raw_val}' is not numeric — using default {default}.")
                continue
            if v < lo or v > hi:
                clamped = max(lo, min(hi, v))
                issues.append(f"'{field}' = {v} out of range [{lo}, {hi}] — clamped to {clamped}.")
                v = clamped
            out[field] = v

        # Derived elapsed_days from filing_date if not supplied
        if out.get("elapsed_days", 90.0) == 90.0 and raw.get("filing_date"):
            try:
                fd = datetime.strptime(str(raw["filing_date"]).strip(), "%Y-%m-%d")
                computed = max(1, (datetime.now() - fd).days)
                out["elapsed_days"] = float(computed)
                issues.append(f"'elapsed_days' derived from 'filing_date': {computed} days.")
            except ValueError:
                issues.append("'filing_date' is not in YYYY-MM-DD format — using default elapsed_days=90.")

        # 5. Pass-through optional string fields (dates, acts, state, district)
        for pass_field in ["filing_date", "first_hearing_date", "acts_sections",
                            "state_name", "district_name", "court_name"]:
            if raw.get(pass_field):
                out[pass_field] = str(raw[pass_field]).strip()

        return out, issues

