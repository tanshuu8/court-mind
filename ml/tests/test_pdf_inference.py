"""
CourtMind ML — tests/test_pdf_inference.py

12-test suite for the PDF-driven ML inference pipeline.
Tests cover: normal inputs, missing fields, unseen categories,
scanned PDFs, invalid dates, probability validity, SHAP, and more.

Run from project root:
    python -m pytest court-mind/ml/tests/test_pdf_inference.py -v

Or directly:
    cd court-mind && python -m pytest ml/tests/test_pdf_inference.py -v
"""

import sys
import os
import unittest
from datetime import date, timedelta
from unittest.mock import patch, MagicMock

# Ensure ml/ is importable
_ML_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

from inference.pdf_extractor import CourtPDFExtractor, ExtractedFields
from inference.category_mapper import map_court_type, map_case_type, TRAINING_COURT_TYPES, TRAINING_CASE_TYPES
from inference.pdf_pipeline import PDFInferencePipeline


# ------------------------------------------------------------------ #
# Shared fixture text strings
# ------------------------------------------------------------------ #

_COMPLETE_PETITION = """
IN THE DISTRICT & SESSIONS COURT, BENGALURU URBAN
Case No. OS/1234/2022

CASE TYPE: Original Suit (Civil Property)
Filed on: 15/03/2021
First Hearing Date: 20/04/2021

Before: Hon'ble Justice Ramesh Kumar
Petitioner: Sri Mahesh Reddy
Respondent: Smt. Priya Sharma

The case came up for hearing on:
15/06/2021, 20/08/2021, 10/10/2021, 15/12/2021,
18/02/2022, 20/04/2022, 15/06/2022, 10/08/2022

The matter was adjourned on 20/08/2021 on the request of the petitioner.
The matter stands over to 10/10/2021.
The matter was adjourned on 15/12/2021 due to absence of counsel.

Under: Code of Civil Procedure 1908
"""

_MISSING_FILING_DATE = """
IN THE DISTRICT & SESSIONS COURT
Case No. CS/555/2023
Case Type: Criminal Case (Warrant/Trial)

Hearings held: 01/06/2023, 15/07/2023, 20/08/2023

The matter stands over. Adjourned to next date.
Under IPC Section 302.
"""

_MISSING_HEARING_HISTORY = """
IN THE MAGISTRATE COURT
Case No. STC/999/2023
Filed on: 10/01/2023
Case Type: Summary Criminal Case

The accused has been charged under the Indian Penal Code.
Matter listed for hearing.
"""

_UNSEEN_CASE_TYPE = """
IN THE DISTRICT & SESSIONS COURT
Filed on: 01/01/2022
Hearings: 10/02/2022, 15/03/2022
Case type: Environmental Tribunal Case
Adjourned.
"""

_UNSEEN_COURT_TYPE = """
IN THE NATIONAL GREEN TRIBUNAL
Filed on: 15/06/2021
Case type: Original Suit (Civil Property)
Matter adjourned.
"""

_CONFLICTING_DATES = """
IN THE SUBORDINATE CIVIL COURT
Filed on: 15/09/2022
First Hearing Date: 10/08/2022
Case type: Land Acquisition Reference
Under land acquisition proceedings.
Adjourned to next date.
"""

_DISPOSED_CASE = """
IN THE MAGISTRATE COURT
Filed on: 01/01/2020
Case type: Summary Criminal Case
Hearings: 15/02/2020, 20/03/2020
The case has been disposed of on 20/03/2020.
Decree passed. Case closed.
"""


# ------------------------------------------------------------------ #
# Tests
# ------------------------------------------------------------------ #

class TestPDFExtractor(unittest.TestCase):

    def setUp(self):
        self.extractor = CourtPDFExtractor()

    # ── Test 1 ───────────────────────────────────────────────────────
    def test_valid_petition_complete_info(self):
        """All key fields extracted from a well-formed petition text."""
        fields = self.extractor.extract_fields_from_text(_COMPLETE_PETITION)

        self.assertFalse(fields.is_scanned, "Complete text PDF should not be flagged as scanned")
        self.assertIsNotNone(fields.court_type_raw, "court_type_raw should be extracted")
        self.assertIsNotNone(fields.case_type_raw,  "case_type_raw should be extracted")
        self.assertIsNotNone(fields.filing_date,    "filing_date should be parsed")
        self.assertEqual(fields.filing_date, date(2021, 3, 15))
        self.assertGreater(len(fields.hearing_dates), 0, "hearing_dates should be non-empty")
        self.assertIsNotNone(fields.adjournment_count, "adjournment_count should be found")
        self.assertGreater(fields.adjournment_count, 0)
        # Confidence should be high with all fields present
        self.assertIn(fields.extraction_confidence, ("high", "medium"))

    # ── Test 2 ───────────────────────────────────────────────────────
    def test_pdf_missing_filing_date(self):
        """When filing_date is absent, elapsed_days is marked unavailable."""
        fields = self.extractor.extract_fields_from_text(_MISSING_FILING_DATE)
        self.assertIsNone(fields.filing_date, "filing_date should be None when absent")

        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_MISSING_FILING_DATE)

        self.assertNotIn("elapsed_days", result.derived_features,
                         "elapsed_days must not be derived without filing_date")
        self.assertIn("elapsed_days", result.unavailable_features,
                      "elapsed_days should be listed as unavailable")
        # Warning must be present
        any_warning = any("filing_date" in w.lower() or "elapsed" in w.lower()
                          for w in result.validation_warnings)
        self.assertTrue(any_warning, "Should warn about missing filing_date / elapsed_days")

    # ── Test 3 ───────────────────────────────────────────────────────
    def test_pdf_missing_hearing_history(self):
        """When hearing dates are absent, number_of_hearings is unavailable."""
        fields = self.extractor.extract_fields_from_text(_MISSING_HEARING_HISTORY)
        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_MISSING_HEARING_HISTORY)

        # number_of_hearings should NOT appear in extracted or derived
        self.assertNotIn("number_of_hearings", result.extracted_features)
        self.assertIn("number_of_hearings", result.unavailable_features,
                      "number_of_hearings should be listed unavailable when no hearing dates found")

    # ── Test 4 ───────────────────────────────────────────────────────
    def test_pdf_unseen_case_type(self):
        """Genuinely unseen case type maps to unknown and triggers warning."""
        mapped, method, confident = map_case_type("Environmental Tribunal Case")
        # Should not map confidently to any training type
        self.assertFalse(confident,
                         "Environmental Tribunal should not map confidently to any training type")

        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_UNSEEN_CASE_TYPE)
        # prediction_reliability should NOT be "high" with unmapped case_type
        self.assertNotEqual(result.prediction_reliability, "high",
                             "Reliability must not be high with unmapped case type")

    # ── Test 5 ───────────────────────────────────────────────────────
    def test_pdf_unseen_court_type(self):
        """National Green Tribunal is not in training data — warning issued."""
        mapped, method, confident = map_court_type("National Green Tribunal")
        # Should either be unmapped or return not-confident
        # (confident=False or mapped='unknown')
        self.assertTrue(
            mapped == "unknown" or not confident,
            "National Green Tribunal should not map confidently"
        )

        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_UNSEEN_COURT_TYPE)
        # A warning about court_type approximation / unmapped should exist
        any_court_warn = any(
            "court" in w.lower() or "not in training" in w.lower() or "approximated" in w.lower()
            for w in result.validation_warnings + result.extraction_warnings
        )
        self.assertTrue(any_court_warn,
                        "Should produce a warning about unseen/approximated court_type")

    # ── Test 6 ───────────────────────────────────────────────────────
    def test_pdf_conflicting_dates(self):
        """First-hearing date before filing date triggers a conflict warning."""
        fields = self.extractor.extract_fields_from_text(_CONFLICTING_DATES)
        # first_hearing_date (Aug 2022) < filing_date (Sep 2022) → conflict
        any_conflict_warn = any(
            "before" in w.lower() or "conflict" in w.lower() or "earlier" in w.lower()
            for w in fields.extraction_warnings
        )
        self.assertTrue(any_conflict_warn,
                        "Should warn when first_hearing_date is before filing_date")
        # first_hearing_date must be nullified
        self.assertIsNone(fields.first_hearing_date,
                          "first_hearing_date should be cleared when it precedes filing_date")

    # ── Test 7 ───────────────────────────────────────────────────────
    def test_pdf_empty_text(self):
        """Empty/scanned PDF returns is_scanned=True and reliability=insufficient."""
        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text("")   # simulate empty extraction

        self.assertTrue(result.is_scanned or result.prediction_reliability == "insufficient",
                        "Empty text should produce scanned=True or reliability=insufficient")
        self.assertIsNone(result.risk_label,
                          "risk_label must be None when prediction is not run")
        self.assertIsNone(result.probabilities,
                          "probabilities must be None when prediction is not run")

    # ── Test 8 ───────────────────────────────────────────────────────
    def test_pdf_invalid_numeric_dates(self):
        """Garbage date strings do not cause crashes; they are silently skipped."""
        garbage_text = """
        IN THE DISTRICT & SESSIONS COURT
        Filed on: 99/99/9999
        Case type: Original Suit (Civil Property)
        Hearing on: not-a-date, 00/00/0000, abc123
        Adjourned.
        """
        fields = self.extractor.extract_fields_from_text(garbage_text)
        # Should not crash; filing_date remains None (unparseable)
        self.assertIsNone(fields.filing_date,
                          "Unparseable date should result in None, not crash")
        # Hearing dates list should not contain invalid dates
        for d in fields.hearing_dates:
            self.assertIsInstance(d, date, "All hearing_dates must be valid date objects")

    # ── Test 9 ───────────────────────────────────────────────────────
    def test_probabilities_sum_to_100(self):
        """When a prediction is returned, probabilities must sum to ~100%."""
        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_COMPLETE_PETITION)

        # This text has enough info for a prediction
        if result.probabilities is not None:
            total = sum(result.probabilities.values())
            self.assertAlmostEqual(total, 100.0, delta=1.0,
                                   msg=f"Probabilities must sum to ~100, got {total}")
            for label, pct in result.probabilities.items():
                self.assertGreaterEqual(pct, 0.0,
                                        f"Probability for {label} must be >= 0")
                self.assertLessEqual(pct, 100.0,
                                     f"Probability for {label} must be <= 100")

    # ── Test 10 ──────────────────────────────────────────────────────
    def test_remaining_duration_non_negative(self):
        """Regressor output must be >= 1 day."""
        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_COMPLETE_PETITION)

        if result.remaining_days is not None:
            self.assertGreaterEqual(result.remaining_days, 1,
                                    "remaining_days must be >= 1")

    # ── Test 11 ──────────────────────────────────────────────────────
    def test_shap_matches_prediction(self):
        """SHAP contributions are returned when prediction succeeds."""
        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_text(_COMPLETE_PETITION)

        if result.risk_label is not None:   # prediction ran
            # SHAP should be present and not contain the internal error key
            self.assertNotIn("_shap_error", result.shap_contributions,
                             "SHAP should not contain _shap_error on a successful prediction")
            self.assertGreater(len(result.shap_contributions), 0,
                               "SHAP contributions dict should be non-empty")
            # All SHAP values should be finite numbers
            for feat, val in result.shap_contributions.items():
                self.assertIsInstance(val, float,
                                      f"SHAP value for {feat} must be a float")
                import math
                self.assertTrue(math.isfinite(val),
                                f"SHAP value for {feat} must be finite, got {val}")

    # ── Test 12 ──────────────────────────────────────────────────────
    def test_preprocessing_consistency(self):
        """
        PDF pipeline and direct CourtMindInference.predict() must agree
        when given identical feature inputs.
        """
        from inference.pipeline import CourtMindInference
        engine = CourtMindInference()

        # Build manual input matching what pdf_pipeline would produce for _COMPLETE_PETITION
        today = date.today()
        filing = date(2021, 3, 15)
        elapsed = (today - filing).days

        direct_input = {
            "court_type":             "District & Sessions Court",
            "case_type":              "Original Suit (Civil Property)",
            "elapsed_days":           float(elapsed),
            "number_of_hearings":     8,     # 8 dates in the fixture
            "number_of_adjournments": 3,     # 3 adjournment mentions in fixture
            "filing_date":            "2021-03-15",
            "first_hearing_date":     "2021-04-20",
        }
        direct_result = engine.predict(direct_input)

        pdf_result = PDFInferencePipeline().predict_from_text(_COMPLETE_PETITION)

        # Both must produce the same risk label (same model, same feature space)
        if pdf_result.risk_label is not None:
            self.assertEqual(
                direct_result["risk_label"],
                pdf_result.risk_label,
                f"Direct ({direct_result['risk_label']}) and PDF ({pdf_result.risk_label}) "
                "predictions must agree for identical inputs",
            )


class TestCategoryMapper(unittest.TestCase):

    def test_court_exact_match(self):
        mapped, method, confident = map_court_type("District & Sessions Court")
        self.assertEqual(mapped, "District & Sessions Court")
        self.assertEqual(method, "exact")
        self.assertTrue(confident)

    def test_case_exact_match(self):
        mapped, method, confident = map_case_type("Original Suit (Civil Property)")
        self.assertEqual(mapped, "Original Suit (Civil Property)")
        self.assertEqual(method, "exact")
        self.assertTrue(confident)

    def test_court_alias(self):
        mapped, method, confident = map_court_type("sessions court")
        self.assertEqual(mapped, "District & Sessions Court")

    def test_case_alias_cheque_bounce(self):
        mapped, method, confident = map_case_type("cheque bounce")
        self.assertEqual(mapped, "Negotiable Instruments Act (Cheque Bounce S.138)")
        self.assertTrue(confident)

    def test_all_training_court_types_map_exactly(self):
        for ct in TRAINING_COURT_TYPES:
            mapped, method, confident = map_court_type(ct)
            self.assertEqual(mapped, ct, f"Training court type '{ct}' should map to itself")
            self.assertEqual(method, "exact")

    def test_all_training_case_types_map_exactly(self):
        for ct in TRAINING_CASE_TYPES:
            mapped, method, confident = map_case_type(ct)
            self.assertEqual(mapped, ct, f"Training case type '{ct}' should map to itself")
            self.assertEqual(method, "exact")

    def test_empty_court_type(self):
        mapped, method, confident = map_court_type("")
        self.assertEqual(mapped, "unknown")
        self.assertFalse(confident)

    def test_empty_case_type(self):
        mapped, method, confident = map_case_type("")
        self.assertEqual(mapped, "unknown")
        self.assertFalse(confident)


class TestDisposedCaseWarning(unittest.TestCase):

    def test_disposed_case_issues_warning(self):
        """Disposal mention in document triggers leakage warning (not crash)."""
        extractor = CourtPDFExtractor()
        fields = extractor.extract_fields_from_text(_DISPOSED_CASE)
        any_disposal_warn = any(
            "dispos" in w.lower() for w in fields.extraction_warnings
        )
        self.assertTrue(any_disposal_warn,
                        "Should warn when disposal is mentioned in PDF")


if __name__ == "__main__":
    unittest.main(verbosity=2)

