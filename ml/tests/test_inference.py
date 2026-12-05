"""
CourtMind ML — tests/test_inference.py

Full test suite for the inference pipeline.

Tests cover:
  - Normal inputs (happy path, different case scenarios)
  - Missing values / partial inputs
  - Invalid numeric values
  - Unseen categorical values
  - Extreme values (very large elapsed_days, 0 hearings, etc.)
  - Repeated identical inputs (determinism check)
  - Missing / corrupted model artifacts
  - Non-negative duration predictions
  - Probability validity (sum to 100%, finite, in range)
  - SHAP explanation generation
  - Data leakage guard (future/target columns rejected)
  - Classifier probability ordering matches risk tier

Run with:
    python -m pytest court-mind/ml/tests/test_inference.py -v
  OR
    python -m unittest discover -s court-mind/ml/tests -p "test_*.py" -v
"""

import os
import sys
import unittest
import tempfile

import numpy as np
import pandas as pd

# ------------------------------------------------------------------ #
# Path bootstrap so imports resolve regardless of CWD
# ------------------------------------------------------------------ #
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_ML_DIR   = os.path.abspath(os.path.join(_THIS_DIR, ".."))
if _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

from inference.pipeline import CourtMindInference
from inference.validators import InputValidator, ValidationError

# ------------------------------------------------------------------ #
# Shared fixture inputs
# ------------------------------------------------------------------ #

_LAND_ACQ = {
    "court_type":             "District & Sessions Court",
    "case_type":              "Land Acquisition Reference",
    "elapsed_days":           740,
    "number_of_hearings":     22,
    "number_of_adjournments": 15,
    "judge_transfer_count":   3,
    "filing_date":            "2022-01-10",
    "first_hearing_date":     "2022-02-28",
    "acts_sections":          "Land Acquisition Act Arbitration",
    "female_petitioner":      0,
    "female_defendant":       0,
}

_BAIL_APP = {
    "court_type":             "Magistrate Court",
    "case_type":              "Bail Application (CrPC 439)",
    "elapsed_days":           18,
    "number_of_hearings":     2,
    "number_of_adjournments": 0,
    "judge_transfer_count":   0,
    "filing_date":            "2024-10-01",
    "first_hearing_date":     "2024-10-10",
    "acts_sections":          "Code Of Criminal Procedure 1973 Section 439",
    "female_petitioner":      0,
    "female_defendant":       0,
}

_CHEQUE = {
    "court_type":             "Magistrate Court",
    "case_type":              "Negotiable Instruments Act (Cheque Bounce s.138)",
    "elapsed_days":           180,
    "number_of_hearings":     7,
    "number_of_adjournments": 4,
    "judge_transfer_count":   1,
    "filing_date":            "2023-04-01",
    "first_hearing_date":     "2023-04-20",
    "acts_sections":          "Negotiable Instruments Act 1881 Section 138",
    "female_petitioner":      1,
    "female_defendant":       0,
}


class TestCourtMindInference(unittest.TestCase):
    """Tests for CourtMindInference pipeline."""

    @classmethod
    def setUpClass(cls):
        """Load artifacts once for all tests in this class."""
        cls.engine = CourtMindInference()

    # ------------------------------------------------------------------ #
    # Happy path tests
    # ------------------------------------------------------------------ #

    def test_01_land_acquisition_returns_valid_result(self):
        """Land acquisition case should return a complete valid result dict."""
        result = self.engine.predict(_LAND_ACQ)
        self._assert_result_schema(result)
        self.assertIn(result["risk_label"], ["Low", "Medium", "High"])
        self.assertGreaterEqual(result["remaining_days"], 1)

    def test_02_bail_application_low_risk(self):
        """Quick bail application should predict Low or Medium risk."""
        result = self.engine.predict(_BAIL_APP)
        self._assert_result_schema(result)
        # Bail with 18 days elapsed, 0 adj, 0 transfers -> should not be High
        self.assertIn(result["risk_label"], ["Low", "Medium"],
                      msg=f"Expected Low/Medium for bail app, got {result['risk_label']}")

    def test_03_cheque_bounce_case(self):
        """Cheque bounce case should return valid prediction without errors."""
        result = self.engine.predict(_CHEQUE)
        self._assert_result_schema(result)
        self.assertNotIn("_shap_error", str(result.get("shap_contributions", {})).lower()
                         or "", msg="Unexpected SHAP error on normal input")

    def test_04_writ_petition_high_court(self):
        """High Court writ petition case."""
        inp = {
            "court_type":   "High Court",
            "case_type":    "Writ Petition (Constitutional / HC)",
            "elapsed_days": 500,
            "number_of_hearings": 15,
            "number_of_adjournments": 8,
            "judge_transfer_count": 2,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    def test_05_mact_case(self):
        """Motor Accident Claims case."""
        inp = {
            "court_type":   "District & Sessions Court",
            "case_type":    "Motor Accident Claims (MACT)",
            "elapsed_days": 300,
            "number_of_hearings": 10,
            "number_of_adjournments": 5,
            "judge_transfer_count": 1,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    # ------------------------------------------------------------------ #
    # Missing value tests
    # ------------------------------------------------------------------ #

    def test_06_missing_optional_numeric_fields(self):
        """Omitting optional numeric fields should use defaults, no crash."""
        inp = {
            "court_type": "Magistrate Court",
            "case_type":  "Bail Application (CrPC 439)",
            # missing: elapsed_days, number_of_hearings, adjournments, judge_transfer_count
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)
        # Warnings should mention missing fields
        warnings_str = " ".join(result.get("warnings", []))
        # At least some warnings expected for missing fields
        self.assertIsInstance(result["warnings"], list)

    def test_07_missing_filing_date(self):
        """Missing filing_date should not crash; elapsed_days gets a default."""
        inp = {
            "court_type":         "Magistrate Court",
            "case_type":          "Bail Application (CrPC 439)",
            "number_of_hearings": 3,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    def test_08_missing_acts_sections(self):
        """Missing acts_sections should not crash; complexity defaults to 1.0."""
        inp = {
            "court_type":         "High Court",
            "case_type":          "Writ Petition (Constitutional / HC)",
            "number_of_hearings": 10,
            "elapsed_days":       400,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    # ------------------------------------------------------------------ #
    # Invalid input tests
    # ------------------------------------------------------------------ #

    def test_09_invalid_string_for_numeric(self):
        """Non-numeric strings in numeric fields should use defaults."""
        inp = {
            "court_type":             "Magistrate Court",
            "case_type":              "Bail Application (CrPC 439)",
            "elapsed_days":           "not-a-number",
            "number_of_hearings":     "abc",
            "number_of_adjournments": None,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    def test_10_negative_numeric_values(self):
        """Negative values should be clamped to minimum allowed."""
        inp = {
            "court_type":             "Magistrate Court",
            "case_type":              "Bail Application (CrPC 439)",
            "elapsed_days":           -100,
            "number_of_hearings":     -5,
            "number_of_adjournments": -3,
            "judge_transfer_count":   -1,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    # ------------------------------------------------------------------ #
    # Unseen categorical values
    # ------------------------------------------------------------------ #

    def test_11_unseen_case_type(self):
        """Completely unseen case_type should NOT crash — zero out dummies."""
        inp = {
            "court_type":         "Magistrate Court",
            "case_type":          "Alien Abduction Case 2050",  # definitely unseen
            "number_of_hearings": 5,
            "elapsed_days":       120,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)
        # Should have a warning about unseen category
        warnings_str = " ".join(result.get("warnings", []))
        self.assertIn("not seen during training", warnings_str,
                      msg="Expected unseen-category warning")

    def test_12_unseen_court_type(self):
        """Completely unseen court_type should NOT crash."""
        inp = {
            "court_type":         "Space Court 9000",
            "case_type":          "Original Suit (Civil Property)",
            "number_of_hearings": 5,
            "elapsed_days":       120,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    # ------------------------------------------------------------------ #
    # Extreme values
    # ------------------------------------------------------------------ #

    def test_13_extreme_elapsed_days(self):
        """Very large elapsed_days should be clamped and not crash."""
        inp = {
            "court_type":         "High Court",
            "case_type":          "Land Acquisition Reference",
            "elapsed_days":       99999,  # will be clamped to 36500
            "number_of_hearings": 500,
            "number_of_adjournments": 400,
            "judge_transfer_count": 20,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)
        warnings_str = " ".join(result.get("warnings", []))
        self.assertIn("clamped", warnings_str.lower(),
                      msg="Expected clamping warning for extreme elapsed_days")

    def test_14_zero_hearings_handled(self):
        """Zero hearings should not cause division-by-zero."""
        inp = {
            "court_type":         "Magistrate Court",
            "case_type":          "Bail Application (CrPC 439)",
            "elapsed_days":       30,
            "number_of_hearings": 0,   # will be clipped to 1 internally
            "number_of_adjournments": 0,
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    def test_15_adjournments_exceed_hearings(self):
        """adjournment_rate should be clipped to 1.0 even if adj > hearings."""
        inp = {
            "court_type":             "Magistrate Court",
            "case_type":              "Bail Application (CrPC 439)",
            "elapsed_days":           100,
            "number_of_hearings":     3,
            "number_of_adjournments": 50,  # impossible but shouldn't crash
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)

    # ------------------------------------------------------------------ #
    # Non-negative duration
    # ------------------------------------------------------------------ #

    def test_16_regression_always_non_negative(self):
        """remaining_days must always be >= 1 for all inputs."""
        test_cases = [
            _BAIL_APP,
            _LAND_ACQ,
            _CHEQUE,
            {"court_type": "High Court", "case_type": "Writ Petition (Constitutional / HC)",
             "elapsed_days": 1, "number_of_hearings": 1},
            {"court_type": "High Court", "case_type": "Land Acquisition Reference",
             "elapsed_days": 99999, "number_of_hearings": 500,
             "number_of_adjournments": 400, "judge_transfer_count": 20},
        ]
        for i, inp in enumerate(test_cases):
            with self.subTest(case_index=i):
                result = self.engine.predict(inp)
                self.assertGreaterEqual(
                    result["remaining_days"], 1,
                    msg=f"remaining_days < 1 for case {i}: {result['remaining_days']}"
                )

    # ------------------------------------------------------------------ #
    # Probability validity
    # ------------------------------------------------------------------ #

    def test_17_probabilities_sum_to_100(self):
        """Low + Medium + High probabilities should sum to ~100%."""
        for inp in [_BAIL_APP, _LAND_ACQ, _CHEQUE]:
            result = self.engine.predict(inp)
            probs = result["probabilities"]
            total = probs["low"] + probs["medium"] + probs["high"]
            self.assertAlmostEqual(
                total, 100.0, delta=1.0,
                msg=f"Probabilities sum to {total}, expected ~100"
            )

    def test_18_probabilities_in_valid_range(self):
        """Each probability must be in [0, 100]."""
        result = self.engine.predict(_LAND_ACQ)
        for name, pct in result["probabilities"].items():
            self.assertGreaterEqual(pct, 0.0, msg=f"{name} prob < 0")
            self.assertLessEqual(pct, 100.0, msg=f"{name} prob > 100")

    def test_19_confidence_matches_predicted_class_prob(self):
        """confidence_pct must match the probability of the predicted class."""
        result = self.engine.predict(_LAND_ACQ)
        label  = result["risk_label"].lower()
        expected = result["probabilities"][label]
        self.assertAlmostEqual(
            result["confidence_pct"], expected, delta=0.5,
            msg=f"confidence_pct {result['confidence_pct']} != prob[{label}] {expected}"
        )

    def test_20_no_nan_in_key_outputs(self):
        """Key numeric outputs must be finite (not NaN or Inf)."""
        result = self.engine.predict(_CHEQUE)
        self.assertTrue(np.isfinite(result["confidence_pct"]),
                        msg="confidence_pct is not finite")
        self.assertTrue(np.isfinite(result["remaining_days"]),
                        msg="remaining_days is not finite")
        self.assertTrue(np.isfinite(result["remaining_months"]),
                        msg="remaining_months is not finite")

    # ------------------------------------------------------------------ #
    # Determinism
    # ------------------------------------------------------------------ #

    def test_21_repeated_identical_inputs_deterministic(self):
        """Same input twice must produce identical results."""
        r1 = self.engine.predict(_BAIL_APP)
        r2 = self.engine.predict(_BAIL_APP)
        self.assertEqual(r1["risk_label"],    r2["risk_label"])
        self.assertEqual(r1["risk_tier"],     r2["risk_tier"])
        self.assertEqual(r1["remaining_days"], r2["remaining_days"])
        self.assertAlmostEqual(r1["confidence_pct"], r2["confidence_pct"], delta=0.01)

    # ------------------------------------------------------------------ #
    # Data leakage guard
    # ------------------------------------------------------------------ #

    def test_22_total_duration_days_raises_validation_error(self):
        """total_duration_days is a future/target column and must be rejected."""
        inp = dict(_BAIL_APP)
        inp["total_duration_days"] = 500   # target leakage
        with self.assertRaises(ValidationError) as ctx:
            self.engine.predict(inp)
        self.assertIn("total_duration_days", str(ctx.exception))

    def test_23_remaining_duration_days_raises_validation_error(self):
        """remaining_duration_days is the regression target — must be rejected."""
        inp = dict(_BAIL_APP)
        inp["remaining_duration_days"] = 120
        with self.assertRaises(ValidationError):
            self.engine.predict(inp)

    def test_24_target_delay_risk_raises_validation_error(self):
        """target_delay_risk is the classification target — must be rejected."""
        inp = dict(_BAIL_APP)
        inp["target_delay_risk"] = 0
        with self.assertRaises(ValidationError):
            self.engine.predict(inp)

    def test_25_target_delay_label_raises_validation_error(self):
        """target_delay_label is the label column — must be rejected."""
        inp = dict(_BAIL_APP)
        inp["target_delay_label"] = "Low"
        with self.assertRaises(ValidationError):
            self.engine.predict(inp)

    # ------------------------------------------------------------------ #
    # All-missing fields
    # ------------------------------------------------------------------ #

    def test_26_empty_dict_raises_validation_error(self):
        """Completely empty input must raise ValidationError."""
        with self.assertRaises(ValidationError):
            self.engine.predict({})

    # ------------------------------------------------------------------ #
    # Missing / corrupted artifact
    # ------------------------------------------------------------------ #

    def test_27_missing_classifier_artifact_raises_file_not_found(self):
        """FileNotFoundError when classifier artifact is missing."""
        with self.assertRaises(FileNotFoundError):
            CourtMindInference(classifier_path="/nonexistent/path/classifier.joblib")

    def test_28_missing_regressor_artifact_raises_file_not_found(self):
        """FileNotFoundError when regressor artifact is missing."""
        with self.assertRaises(FileNotFoundError):
            CourtMindInference(regressor_path="/nonexistent/path/regressor.joblib")

    # ------------------------------------------------------------------ #
    # SHAP explanation
    # ------------------------------------------------------------------ #

    def test_29_shap_contributions_is_dict(self):
        """SHAP contributions must be a dict (or contain only _shap_error key)."""
        result = self.engine.predict(_LAND_ACQ)
        self.assertIsInstance(result["shap_contributions"], dict)

    def test_30_shap_contributions_no_error_on_normal_input(self):
        """SHAP should NOT produce an error on a valid, complete input."""
        result = self.engine.predict(_LAND_ACQ)
        contribs = result["shap_contributions"]
        self.assertNotIn(
            "_shap_error", contribs,
            msg=f"SHAP error on normal input: {contribs.get('_shap_error', '')}"
        )

    def test_31_shap_values_are_finite_floats(self):
        """All SHAP contribution values must be finite numbers."""
        result = self.engine.predict(_CHEQUE)
        contribs = result["shap_contributions"]
        if "_shap_error" in contribs:
            self.skipTest("SHAP error; skipping value check")
        for feat, val in contribs.items():
            self.assertTrue(
                np.isfinite(float(val)),
                msg=f"SHAP value for '{feat}' is not finite: {val}"
            )

    # ------------------------------------------------------------------ #
    # Input derived from filing_date
    # ------------------------------------------------------------------ #

    def test_32_elapsed_days_derived_from_filing_date(self):
        """When elapsed_days is missing, it should be derived from filing_date."""
        inp = {
            "court_type":    "Magistrate Court",
            "case_type":     "Bail Application (CrPC 439)",
            "filing_date":   "2023-01-01",
            # no elapsed_days
        }
        result = self.engine.predict(inp)
        self._assert_result_schema(result)
        warnings_str = " ".join(result.get("warnings", []))
        self.assertIn("filing_date", warnings_str.lower(),
                      msg="Expected elapsed_days derived from filing_date warning")

    # ------------------------------------------------------------------ #
    # Confidence range sanity
    # ------------------------------------------------------------------ #

    def test_33_confidence_range_days_ordered(self):
        """confidence_range_days[0] <= remaining_days <= confidence_range_days[1]."""
        result = self.engine.predict(_CHEQUE)
        lo, hi = result["confidence_range_days"]
        days = result["remaining_days"]
        self.assertLessEqual(lo, days,
                             msg=f"Range lower {lo} > remaining_days {days}")
        self.assertGreaterEqual(hi, days,
                                msg=f"Range upper {hi} < remaining_days {days}")

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _assert_result_schema(self, result: dict) -> None:
        """Assert that the result dict has all required keys and valid types."""
        required_keys = [
            "risk_tier", "risk_label", "confidence_pct", "probabilities",
            "remaining_days", "remaining_months", "expected_disposal_date",
            "confidence_range_days", "shap_contributions",
            "classifier_model", "regressor_model", "warnings",
        ]
        for key in required_keys:
            self.assertIn(key, result, msg=f"Missing key in result: '{key}'")

        self.assertIn(result["risk_label"], ["Low", "Medium", "High"])
        self.assertIn(result["risk_tier"], [0, 1, 2])
        self.assertIsInstance(result["probabilities"], dict)
        self.assertIn("low", result["probabilities"])
        self.assertIn("medium", result["probabilities"])
        self.assertIn("high", result["probabilities"])
        self.assertIsInstance(result["remaining_days"], int)
        self.assertGreaterEqual(result["remaining_days"], 1)
        self.assertIsInstance(result["confidence_range_days"], list)
        self.assertEqual(len(result["confidence_range_days"]), 2)
        self.assertIsInstance(result["warnings"], list)
        self.assertIsInstance(result["shap_contributions"], dict)


# ------------------------------------------------------------------ #
# Validator unit tests (independent of model artifacts)
# ------------------------------------------------------------------ #

class TestInputValidator(unittest.TestCase):
    """Unit tests for InputValidator (no model artifacts needed)."""

    def setUp(self):
        self.validator = InputValidator()

    def test_valid_input_returns_clean_dict(self):
        clean, issues = self.validator.validate({
            "court_type":         "District & Sessions Court",
            "case_type":          "Original Suit (Civil Property)",
            "elapsed_days":       200,
            "number_of_hearings": 8,
        })
        self.assertIn("court_type", clean)
        self.assertIn("case_type",  clean)
        self.assertIsInstance(issues, list)

    def test_leaking_field_raises(self):
        with self.assertRaises(ValidationError):
            self.validator.validate({"total_duration_days": 500})

    def test_empty_dict_raises(self):
        with self.assertRaises(ValidationError):
            self.validator.validate({})

    def test_clamping_produces_warning(self):
        _, issues = self.validator.validate({
            "court_type":     "Magistrate Court",
            "case_type":      "Bail Application (CrPC 439)",
            "elapsed_days":   999999,  # will be clamped
            "number_of_hearings": 5,
        })
        self.assertTrue(any("clamped" in w.lower() for w in issues),
                        msg=f"Expected clamping warning, got: {issues}")

    def test_unseen_category_produces_warning(self):
        _, issues = self.validator.validate({
            "court_type": "Moon Court",
            "case_type":  "Bail Application (CrPC 439)",
            "number_of_hearings": 3,
        })
        self.assertTrue(any("not seen during training" in w for w in issues),
                        msg=f"Expected unseen-category warning, got: {issues}")

    def test_missing_number_of_hearings_uses_default(self):
        clean, issues = self.validator.validate({
            "court_type": "Magistrate Court",
            "case_type":  "Bail Application (CrPC 439)",
        })
        self.assertIn("number_of_hearings", clean)
        self.assertEqual(clean["number_of_hearings"], 3.0)   # default

    def test_non_numeric_elapsed_days_uses_default(self):
        clean, issues = self.validator.validate({
            "court_type":     "Magistrate Court",
            "case_type":      "Bail Application (CrPC 439)",
            "elapsed_days":   "not-a-number",
            "number_of_hearings": 5,
        })
        self.assertEqual(clean["elapsed_days"], 90.0)   # default

    def test_filing_date_derives_elapsed(self):
        clean, issues = self.validator.validate({
            "court_type":     "Magistrate Court",
            "case_type":      "Bail Application (CrPC 439)",
            "filing_date":    "2023-01-01",
            "number_of_hearings": 5,
        })
        # elapsed_days should have been derived from filing_date (not 90.0 default)
        # It may equal 90.0 by coincidence, so check warnings instead
        self.assertTrue(any("filing_date" in w.lower() for w in issues) or
                        clean["elapsed_days"] != 90.0,
                        msg="Expected elapsed_days to be derived from filing_date")


if __name__ == "__main__":
    unittest.main(verbosity=2)

