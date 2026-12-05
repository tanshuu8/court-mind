"""
Regression tests for High Court / PMLA / BNSS order PDF handling
(originating from CRM(SB)/13/2026 — Calcutta High Court PMLA bail order).

Verifies that:
1. High Court case number CRM (SB)/13/2026 and court name are extracted accurately.
2. BNSS Section 483 maps to "Bail Application (Section 483 BNSS, 2023)" for display.
3. Order date used as proxy anchor is flagged (filing_date_is_proxy=True).
4. Because High Court is outside training domain AND hearing history/filing date
   are unavailable, prediction_reliability is "insufficient" and no ML numbers
   (risk_label, probabilities, duration, SHAP) are emitted.
5. When prediction DOES run (supported court + hearings), predict_from_text sets
   actual_case_type_key so frontend SHAP filtering never shows unrelated categories.
"""

import os
import sys
import unittest

_ML_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

from inference.pdf_extractor import CourtPDFExtractor
from inference.pdf_pipeline import PDFInferencePipeline

CASE3_PDF = (
    r"C:/Users/pragn/.gemini/antigravity/brain/"
    r"bec5dd32-b3a4-4e7a-8c88-1cca6ff132f0/.user_uploaded/"
    r"media_1795862146025_96f7b03e.pdf"
)

_HC_BNSS_ORDER_TEXT = """
IN THE HIGH COURT AT CALCUTTA
[CIRCUIT BENCH AT PORT BLAIR]

CRM (SB)/13/2026
November 27, 2026

Kuldeep Rai Sharma
vs
Directorate of Enforcement

This is an application for bail under Section 483 of the Bharatiya Nagarik Suraksha Sanhita (BNSS), 2023
arising out of CR Case No. 1 of 2025 under Sections 3 and 4 of the Prevention of Money Laundering Act (PMLA).
ECIR dated 21/07/2025. Arrested on 17/09/2025. Next date fixed on 07/01/2027.
"""

_SUPPORTED_BNSS_TEXT = """
IN THE DISTRICT & SESSIONS COURT, PORT BLAIR
Case No. Bail/45/2025
Filed on: 10/01/2025
First Hearing Date: 25/01/2025
Hearings: 25/01/2025, 18/02/2025, 15/03/2025, 20/04/2025
Application under Section 483 BNSS, 2023 for grant of bail.
Matter adjourned on 18/02/2025.
"""


class TestHighCourtBNSSOrderRegression(unittest.TestCase):
    def setUp(self) -> None:
        self.extractor = CourtPDFExtractor()
        self.pipeline = PDFInferencePipeline()

    def test_text_order_high_court_insufficient(self) -> None:
        fields = self.extractor.extract_fields_from_text(_HC_BNSS_ORDER_TEXT)
        self.assertEqual(fields.case_id, "CRM (SB)/13/2026")
        self.assertIsNotNone(fields.court_type_raw)
        self.assertIn("HIGH COURT", fields.court_type_raw.upper())
        self.assertTrue(fields.filing_date_is_proxy)
        self.assertEqual(fields.hearing_dates, [])

        result = self.pipeline.predict_from_text(_HC_BNSS_ORDER_TEXT)
        self.assertEqual(result.prediction_reliability, "insufficient")
        self.assertIsNone(result.risk_label)
        self.assertIsNone(result.probabilities)
        self.assertIsNone(result.remaining_days)
        self.assertEqual(result.shap_contributions, {})
        self.assertIn("High Court", result.court_type_display or "")
        self.assertEqual(result.case_type_display, "Bail Application (Section 483 BNSS, 2023)")
        self.assertIn("court_type", result.approximated_features)

    def test_supported_court_bnss_sets_actual_case_type_key(self) -> None:
        result = self.pipeline.predict_from_text(_SUPPORTED_BNSS_TEXT)
        self.assertIn(result.prediction_reliability, ("high", "medium"))
        self.assertIsNotNone(result.risk_label)
        self.assertEqual(result.case_type_display, "Bail Application (Section 483 BNSS, 2023)")
        self.assertEqual(result.actual_case_type_key, "case_type_Bail Application (Crpc 439)")

    @unittest.skipUnless(os.path.exists(CASE3_PDF), "case_3.pdf fixture not present on disk")
    def test_case3_pdf_end_to_end_insufficient(self) -> None:
        fields = self.extractor.extract_fields(CASE3_PDF)
        self.assertEqual(fields.case_id, "CRM (SB)/13/2026")
        self.assertIsNotNone(fields.court_type_raw)
        self.assertIn("HIGH COURT", fields.court_type_raw.upper())
        self.assertTrue(fields.filing_date_is_proxy)

        result = self.pipeline.predict_from_pdf(CASE3_PDF)
        self.assertEqual(result.prediction_reliability, "insufficient")
        self.assertIsNone(result.risk_label)
        self.assertIsNone(result.probabilities)
        self.assertIsNone(result.remaining_days)
        self.assertEqual(result.shap_contributions, {})
        self.assertIn("High Court", result.court_type_display or "")
        self.assertEqual(result.case_type_display, "Bail Application (Section 483 BNSS, 2023)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
