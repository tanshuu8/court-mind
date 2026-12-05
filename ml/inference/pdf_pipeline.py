"""
CourtMind ML — inference/pdf_pipeline.py

Main entry point for PDF-driven ML inference.

Workflow:
  Uploaded PDF
    → CourtPDFExtractor.extract_fields()          (pdf_extractor.py)
    → CategoryMapper.map_*()                       (category_mapper.py)
    → _build_ml_input() with provenance tracking
    → InputValidator.validate()                    (validators.py)
    → CourtMindInference.predict()                 (pipeline.py)
    → PDFPredictionResult

Key design rules (from spec):
- Never invent extracted values
- Never silently use arbitrary defaults
- Always distinguish: extracted / derived / imputed / unavailable
- If scanned PDF or critical fields all missing → reliability = "insufficient"
- disposal_date MUST NOT be used as a feature (data leakage guard)
- Probabilities come from predict_proba() via model.classes_
- Regressor predicts remaining_duration_days (not total)
"""

import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

# Path bootstrap — works from ml/ root or any sub-dir
_ML_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

from inference.pdf_extractor import CourtPDFExtractor, ExtractedFields
from inference.category_mapper import map_court_type, map_case_type
from inference.pipeline import CourtMindInference


# ------------------------------------------------------------------ #
# Result dataclass
# ------------------------------------------------------------------ #

@dataclass
class FeatureProvenance:
    """
    Tracks the origin of every ML feature value.
    """
    extracted:          Dict[str, Any]  = field(default_factory=dict)   # from PDF directly
    derived:            Dict[str, Any]  = field(default_factory=dict)   # computed from extracted
    imputed:            Dict[str, Any]  = field(default_factory=dict)   # training-time default applied
    unavailable:        List[str]       = field(default_factory=list)   # could not determine at all
    warnings:           List[str]       = field(default_factory=list)
    unsupported:        Dict[str, str]  = field(default_factory=dict)   # category not in training data
    approximated:       Dict[str, str]  = field(default_factory=dict)   # mapped with low confidence


@dataclass
class PDFPredictionResult:
    """
    Full result from a PDF-driven ML prediction.
    Mirrors the JSON contract used by the backend /api/ml/predict-pdf endpoint.
    """
    # Document metadata
    pdf_path:   str  = ""
    is_scanned: bool = False
    page_count: int  = 0

    # Extracted case info (raw, for display)
    case_id:        Optional[str] = None
    court_name_raw: Optional[str] = None   # raw from PDF e.g. "HIGH COURT"
    court_type_display: Optional[str] = None  # human-readable for UI e.g. "High Court at Calcutta"
    case_type_raw:  Optional[str] = None   # mapped training category e.g. "Bail Application (Crpc 439)"
    case_type_display: Optional[str] = None  # user-facing label e.g. "Bail Application (BNSS S.483)"
    filing_date_str: Optional[str] = None
    hearing_count:  Optional[int] = None
    adjournment_count: Optional[int] = None
    judge_transfer_count: Optional[int] = None
    extraction_confidence: str = "low"

    # ML prediction (None when reliability = "insufficient")
    risk_label:   Optional[str]              = None   # "Low"/"Medium"/"High"
    risk_tier:    Optional[int]              = None
    confidence_pct: Optional[float]         = None
    probabilities: Optional[Dict[str, float]] = None  # already percentages
    remaining_days:   Optional[int]          = None
    remaining_months: Optional[float]        = None
    expected_disposal_date: Optional[str]    = None
    confidence_range_days:  Optional[List[int]] = None
    shap_contributions: Dict[str, float]     = field(default_factory=dict)
    actual_case_type_key: Optional[str]      = None   # the SHAP key for the mapped case type
    classifier_model: str = ""
    regressor_model:  str = ""

    # Feature provenance
    extracted_features:   Dict[str, Any] = field(default_factory=dict)
    derived_features:     Dict[str, Any] = field(default_factory=dict)
    imputed_features:     Dict[str, Any] = field(default_factory=dict)
    unavailable_features: List[str]      = field(default_factory=list)
    unseen_categories:    Dict[str, str] = field(default_factory=dict)
    approximated_features: Dict[str, str] = field(default_factory=dict)  # outside training domain

    # Reliability
    prediction_reliability: str    = "insufficient"  # "high"/"medium"/"low"/"insufficient"
    validation_warnings:    List[str] = field(default_factory=list)
    extraction_warnings:    List[str] = field(default_factory=list)


# ------------------------------------------------------------------ #
# Main pipeline class
# ------------------------------------------------------------------ #

class PDFInferencePipeline:
    """
    Wraps CourtPDFExtractor + CourtMindInference to provide
    end-to-end PDF → prediction workflow.

    Usage::

        pipeline = PDFInferencePipeline()
        result = pipeline.predict_from_pdf("/path/to/case.pdf")
    """

    def __init__(self) -> None:
        self._extractor = CourtPDFExtractor()
        self._engine    = CourtMindInference()

    def predict_from_pdf(self, pdf_path: str) -> PDFPredictionResult:
        """
        Full pipeline: PDF → structured extraction → ML features → prediction.

        Args:
            pdf_path: Absolute or relative path to the uploaded PDF.

        Returns:
            PDFPredictionResult with prediction, provenance, and warnings.
        """
        result = PDFPredictionResult(pdf_path=pdf_path)

        # Step 1 — Extract text and fields
        fields = self._extractor.extract_fields(pdf_path)
        result.is_scanned = fields.is_scanned
        result.extraction_warnings = list(fields.extraction_warnings)
        result.extraction_confidence = fields.extraction_confidence

        # Populate raw display fields
        result.case_id        = fields.case_id
        result.court_name_raw = fields.court_type_raw
        result.case_type_raw  = fields.case_type_raw
        result.filing_date_str = str(fields.filing_date) if fields.filing_date else fields.filing_date_raw
        result.hearing_count  = len(fields.hearing_dates) if fields.hearing_dates else None
        result.adjournment_count = fields.adjournment_count
        result.judge_transfer_count = fields.judge_transfers

        # Populate human-readable display labels for the UI
        result.court_type_display = self._build_court_display(fields.court_type_raw, fields.full_text or "")
        result.case_type_display  = self._build_case_type_display(fields.case_type_raw, fields.full_text)

        if fields.is_scanned:
            result.prediction_reliability = "insufficient"
            result.validation_warnings.append(
                "Scanned (image-only) PDF detected. No text layer found. "
                "Cannot extract case information or run ML prediction. "
                "Please upload a text-based PDF."
            )
            return result

        # Step 2 — Build ML input with provenance
        ml_input, provenance = self._build_ml_input(fields)
        result.extracted_features    = provenance.extracted
        result.derived_features      = provenance.derived
        result.imputed_features      = provenance.imputed
        result.unavailable_features  = provenance.unavailable
        result.approximated_features = provenance.approximated
        result.validation_warnings.extend(provenance.warnings)

        # Step 3 — Assess reliability BEFORE running prediction
        result.prediction_reliability = self._assess_reliability(fields, provenance)

        if result.prediction_reliability == "insufficient":
            result.validation_warnings.append(
                self._build_insufficient_message(fields, provenance)
            )
            return result

        # Step 4 — Run prediction through existing pipeline
        try:
            pred = self._engine.predict(ml_input)
        except Exception as exc:
            result.validation_warnings.append(f"ML prediction error: {exc}")
            result.prediction_reliability = "insufficient"
            return result

        # Step 5 — Populate prediction results
        result.risk_label     = pred["risk_label"]
        result.risk_tier      = pred["risk_tier"]
        result.confidence_pct = pred["confidence_pct"]
        result.probabilities  = pred["probabilities"]
        result.remaining_days = pred["remaining_days"]
        result.remaining_months = pred["remaining_months"]
        result.expected_disposal_date = pred["expected_disposal_date"]
        result.confidence_range_days  = pred["confidence_range_days"]
        result.shap_contributions     = pred.get("shap_contributions", {})
        result.classifier_model       = pred.get("classifier_model", "")
        result.regressor_model        = pred.get("regressor_model", "")

        # Record the SHAP key for the actually-used case_type (for frontend filtering)
        # e.g. ml_input["case_type"] = "Bail Application (Crpc 439)"
        # → SHAP key = "case_type_Bail Application (Crpc 439)"
        if ml_input.get("case_type"):
            result.actual_case_type_key = f"case_type_{ml_input['case_type']}"

        # Merge ML validation warnings (from InputValidator)
        for w in pred.get("warnings", []):
            if w not in result.validation_warnings:
                result.validation_warnings.append(w)

        return result

    def predict_from_text(self, text: str, source_label: str = "text") -> PDFPredictionResult:
        """
        Run the pipeline directly from extracted text (for testing without a PDF file).
        """
        result = PDFPredictionResult(pdf_path=source_label)

        fields = self._extractor.extract_fields_from_text(text)
        result.is_scanned = fields.is_scanned
        result.extraction_warnings = list(fields.extraction_warnings)
        result.extraction_confidence = fields.extraction_confidence

        result.case_id        = fields.case_id
        result.court_name_raw = fields.court_type_raw
        result.case_type_raw  = fields.case_type_raw
        result.filing_date_str = str(fields.filing_date) if fields.filing_date else fields.filing_date_raw
        result.hearing_count  = len(fields.hearing_dates) if fields.hearing_dates else None
        result.adjournment_count = fields.adjournment_count
        result.judge_transfer_count = fields.judge_transfers
        result.court_type_display = self._build_court_display(fields.court_type_raw, fields.full_text or "")
        result.case_type_display  = self._build_case_type_display(fields.case_type_raw, fields.full_text)

        if fields.is_scanned:
            result.prediction_reliability = "insufficient"
            return result

        ml_input, provenance = self._build_ml_input(fields)
        result.extracted_features    = provenance.extracted
        result.derived_features      = provenance.derived
        result.imputed_features      = provenance.imputed
        result.unavailable_features  = provenance.unavailable
        result.approximated_features = provenance.approximated
        result.validation_warnings.extend(provenance.warnings)
        result.prediction_reliability = self._assess_reliability(fields, provenance)

        if result.prediction_reliability == "insufficient":
            result.validation_warnings.append(
                self._build_insufficient_message(fields, provenance)
            )
            return result

        pred = self._engine.predict(ml_input)
        result.risk_label     = pred["risk_label"]
        result.risk_tier      = pred["risk_tier"]
        result.confidence_pct = pred["confidence_pct"]
        result.probabilities  = pred["probabilities"]
        result.remaining_days = pred["remaining_days"]
        result.remaining_months = pred["remaining_months"]
        result.expected_disposal_date = pred["expected_disposal_date"]
        result.confidence_range_days  = pred["confidence_range_days"]
        result.shap_contributions     = pred.get("shap_contributions", {})
        result.classifier_model       = pred.get("classifier_model", "")
        result.regressor_model        = pred.get("regressor_model", "")
        if ml_input.get("case_type"):
            result.actual_case_type_key = f"case_type_{ml_input['case_type']}"
        for w in pred.get("warnings", []):
            if w not in result.validation_warnings:
                result.validation_warnings.append(w)

        return result

    # ------------------------------------------------------------------ #
    # Private: build ML input dict with provenance
    # ------------------------------------------------------------------ #

    def _build_ml_input(
        self,
        fields: ExtractedFields,
    ) -> Tuple[Dict[str, Any], FeatureProvenance]:
        """
        Convert ExtractedFields → ml_input dict with full provenance.

        Every feature is tagged as extracted / derived / imputed / unavailable.
        No arbitrary defaults are used for court_type or case_type.
        """
        prov = FeatureProvenance()
        ml: Dict[str, Any] = {}

        # ── court_type ──────────────────────────────────────────────
        if fields.court_type_raw:
            mapped_ct, method_ct, confident_ct = map_court_type(fields.court_type_raw)
            if mapped_ct != "unknown":
                ml["court_type"] = mapped_ct
                if confident_ct:
                    # Exact or near-exact match — treat as reliably extracted
                    prov.extracted["court_type"] = mapped_ct
                else:
                    # Approximated: "High Court" → "District & Sessions Court"
                    # This is NOT a confident match — flag it prominently
                    prov.approximated["court_type"] = (
                        f"'{fields.court_type_raw}' → '{mapped_ct}' (approximation, method={method_ct})"
                    )
                    prov.warnings.append(
                        f"⚠ court_type '{fields.court_type_raw}' is NOT in the model's training data. "
                        f"It was approximated to '{mapped_ct}' for the ML feature vector. "
                        "The model has never seen High Court cases — predictions may be unreliable."
                    )
            else:
                prov.unavailable.append("court_type")
                prov.warnings.append(
                    f"court_type '{fields.court_type_raw}' could not be mapped to any training category. "
                    "It will be excluded from the feature vector (treated as reference category)."
                )
        else:
            prov.unavailable.append("court_type")
            prov.warnings.append(
                "court_type not found in the document. "
                "Prediction will treat it as the reference category (Commercial Court). "
                "Accuracy may be reduced."
            )

        # ── case_type ───────────────────────────────────────────────
        if fields.case_type_raw:
            mapped_case, method_case, confident_case = map_case_type(fields.case_type_raw)
            if mapped_case != "unknown":
                ml["case_type"] = mapped_case
                if confident_case:
                    prov.extracted["case_type"] = mapped_case
                else:
                    prov.approximated["case_type"] = (
                        f"'{fields.case_type_raw}' → '{mapped_case}' (approximation, method={method_case})"
                    )
                    prov.warnings.append(
                        f"case_type '{fields.case_type_raw}' was mapped to '{mapped_case}' "
                        f"(method={method_case}). Please verify this mapping is appropriate."
                    )
                    prov.extracted["case_type"] = mapped_case  # allow prediction but flag approximation
            else:
                prov.unavailable.append("case_type")
                prov.warnings.append(
                    f"case_type '{fields.case_type_raw}' could not be mapped. "
                    "It will be excluded from the feature vector."
                )
        else:
            prov.unavailable.append("case_type")
            prov.warnings.append(
                "case_type not found in the document. "
                "It will be excluded from the feature vector."
            )

        # ── elapsed_days ────────────────────────────────────────────
        if fields.filing_date:
            today = date.today()
            elapsed = (today - fields.filing_date).days
            if elapsed < 1:
                elapsed = 1
                prov.warnings.append(
                    f"Filing date {fields.filing_date} is today or in the future — "
                    "setting elapsed_days = 1."
                )
            ml["elapsed_days"] = float(elapsed)
            prov.derived["elapsed_days"] = elapsed
            if getattr(fields, "filing_date_is_proxy", False):
                prov.approximated["filing_date"] = (
                    f"Order/judgment date '{fields.filing_date}' used as proxy anchor (actual filing date missing)"
                )
        else:
            # Do NOT use 90 as a silent default — flag it
            prov.unavailable.append("elapsed_days")
            prov.warnings.append(
                "filing_date not found — elapsed_days cannot be computed. "
                "The validator will substitute a default of 90 days. "
                "Provide the filing date for a more accurate prediction."
            )

        # ── number_of_hearings ──────────────────────────────────────
        if fields.hearing_dates:
            ml["number_of_hearings"] = len(fields.hearing_dates)
            prov.derived["number_of_hearings"] = len(fields.hearing_dates)
        else:
            prov.unavailable.append("number_of_hearings")
            prov.warnings.append(
                "Hearing dates not found in the document — "
                "hearing count cannot be determined. "
                "The validator will substitute a default of 3."
            )

        # ── first_hearing_date (for days_to_first_hearing) ──────────
        if fields.first_hearing_date:
            ml["first_hearing_date"] = str(fields.first_hearing_date)
            prov.derived["first_hearing_date"] = str(fields.first_hearing_date)
        if fields.filing_date:
            ml["filing_date"] = str(fields.filing_date)
            prov.extracted["filing_date"] = str(fields.filing_date)

        # ── number_of_adjournments ──────────────────────────────────
        if fields.adjournment_count is not None:
            ml["number_of_adjournments"] = fields.adjournment_count
            prov.extracted["number_of_adjournments"] = fields.adjournment_count
        else:
            prov.unavailable.append("number_of_adjournments")
            prov.warnings.append(
                "Adjournment count not found in the document. "
                "The validator will substitute a default of 0. "
                "If hearing orders are available, provide them for a better estimate."
            )

        # ── judge_transfer_count ────────────────────────────────────
        if fields.judge_transfers is not None:
            ml["judge_transfer_count"] = fields.judge_transfers
            prov.extracted["judge_transfer_count"] = fields.judge_transfers
        else:
            prov.unavailable.append("judge_transfer_count")
            prov.warnings.append(
                "Judge transfer count not found — this is normal for original petitions. "
                "The validator will substitute a default of 0. "
                "If bench transfer orders are available, provide them."
            )

        # ── gender flags ────────────────────────────────────────────
        if fields.female_petitioner_hint is not None:
            ml["female_petitioner"] = fields.female_petitioner_hint
            prov.extracted["female_petitioner"] = fields.female_petitioner_hint
        else:
            prov.imputed["female_petitioner"] = 0

        if fields.female_defendant_hint is not None:
            ml["female_defendant"] = fields.female_defendant_hint
            prov.extracted["female_defendant"] = fields.female_defendant_hint
        else:
            prov.imputed["female_defendant"] = 0

        # ── acts_sections ───────────────────────────────────────────
        # Derive from full text keyword matching if not set
        full_text = fields.full_text or ""
        acts_hint = self._extract_acts(full_text)
        if acts_hint:
            ml["acts_sections"] = acts_hint
            prov.derived["acts_sections"] = acts_hint
        else:
            prov.imputed["acts_sections"] = ""

        return ml, prov

    @staticmethod
    def _extract_acts(text: str) -> str:
        """Return a summary string of cited acts for acts_complexity scoring.

        Priority order: serious criminal offences first, then financial/commercial,
        then civil. PMLA and money laundering are explicitly listed and score high.
        'writ' is intentionally excluded — it is a procedural term that appears in
        many documents and does not indicate higher legal complexity for scoring.
        """
        import re
        lower = text.lower()
        found = []

        # Serious criminal offences (complexity = 3.0 in _complexity_score)
        serious = {
            "POCSO":    "POCSO",
            "302":      "IPC Section 302",
            "376":      "IPC Section 376",
            "murder":   "Murder",
            "pmla":     "PMLA Money Laundering",
            "money laundering":    "PMLA Money Laundering",
            "prevention of money laundering": "PMLA Money Laundering",
            "corruption":          "Corruption",
            "IPC":      "Indian Penal Code",
            "CrPC":     "Code of Criminal Procedure",
            "BNSS":     "Bharatiya Nagarik Suraksha Sanhita",
        }
        # Commercial / civil complexity (complexity = 2.0)
        commercial = {
            "arbitration":    "Arbitration",
            "commercial":     "Commercial",
            "138":            "Section 138 NI Act",
            "injunction":     "Injunction",
            "land acquisition": "Land Acquisition",
            "CPC":            "Code of Civil Procedure",
        }

        for kw, label in {**serious, **commercial}.items():
            if kw.lower() in lower and label not in found:
                found.append(label)

        return ", ".join(found) if found else ""

    # ------------------------------------------------------------------ #
    # Private: reliability assessment
    # ------------------------------------------------------------------ #

    def _assess_reliability(
        self,
        fields: ExtractedFields,
        prov: FeatureProvenance,
    ) -> str:
        """
        Assess prediction reliability based on what was actually extracted
        and whether the extracted categories are within the model's training domain.

        Returns: "high" / "medium" / "low" / "insufficient"

        Rules:
        - If court type is approximated (not in training data) AND critical numeric
          features (hearings, elapsed) are unavailable → "insufficient"
        - Both court AND case must be mappable for any prediction.
        - If only categoricals mapped but all numerics are defaults → "low"
        - If categoricals mapped AND filing date available → "medium"
        - If categoricals + filing date + hearings all extracted → "high"
        """
        has_court    = "court_type" in prov.extracted
        has_case     = "case_type"  in prov.extracted
        has_elapsed  = "elapsed_days" in prov.derived
        has_verified_elapsed = has_elapsed and not getattr(fields, "filing_date_is_proxy", False)
        has_hearings = "number_of_hearings" in prov.derived

        # Court or case type approximated (outside training domain)
        court_approximated = "court_type" in prov.approximated
        case_approximated  = "case_type"  in prov.approximated

        # Neither court nor case type could be mapped → no basis for prediction
        if not has_court and not has_case and not court_approximated:
            return "insufficient"

        # Court type is outside training domain (e.g. High Court) AND
        # critical numeric features (hearings, verified filing/elapsed) are unavailable → insufficient
        if court_approximated and not has_hearings and not has_verified_elapsed:
            return "insufficient"

        # Court type outside training domain AND hearings unknown → low
        if court_approximated and not has_hearings:
            return "low"

        # Both categoricals extractable (or approximated) AND filing date AND hearings
        categoricals_ok = (has_court or court_approximated) and (has_case or case_approximated)
        if categoricals_ok and has_elapsed and has_hearings:
            return "high" if (has_court and has_case and not court_approximated) else "medium"

        # Filing date available → medium
        if categoricals_ok and has_elapsed:
            return "medium"

        # Only categoricals, no numeric data
        if categoricals_ok:
            return "low"

        return "insufficient"

    @staticmethod
    def _build_insufficient_message(fields: ExtractedFields, prov: FeatureProvenance) -> str:
        """Build a specific, human-readable explanation of why a prediction cannot be made."""
        reasons = []
        if prov.approximated.get("court_type"):
            reasons.append(
                f"Court type ({fields.court_type_raw or 'unknown'}) is not in the model's "
                "training data (which only covers District & Sessions, Magistrate, Civil, and "
                "Commercial courts). High Court cases cannot be reliably predicted."
            )
        if "number_of_hearings" in prov.unavailable:
            reasons.append(
                "Hearing history could not be extracted from this document. "
                "Without hearing count and dates, the model cannot make a valid prediction."
            )
        if getattr(fields, "filing_date_is_proxy", False) or "elapsed_days" in prov.unavailable:
            reasons.append(
                "Case filing date could not be verified from this document."
            )
        if not reasons:
            reasons.append(
                "Court type and case type must be identifiable from the document "
                "to generate a prediction."
            )
        return (
            "INSUFFICIENT DATA: " + " | ".join(reasons) + " "
            "Please provide a more complete case document or enter details manually."
        )

    # ------------------------------------------------------------------ #
    # Private: human-readable display labels
    # ------------------------------------------------------------------ #

    @staticmethod
    def _build_court_display(court_raw: Optional[str], full_text: str = "") -> Optional[str]:
        """
        Return a human-readable court type label for the UI.

        Strategy:
        1. If 'high court' in raw, search full_text header (first 800 chars) for
           the full name: 'HIGH COURT AT CALCUTTA', 'HIGH COURT OF JUDICATURE AT...', etc.
        2. If not found in full_text, fall back to 'High Court'.
        3. For other types, format court_raw with title-casing.
        """
        if not court_raw:
            return None
        import re
        raw = court_raw.strip()
        low = raw.lower()

        if "high court" in low:
            # Search the first 800 chars of the document for the full court name
            header = full_text[:800] if full_text else ""
            # Matches: "HIGH COURT AT CALCUTTA", "HIGH COURT OF JUDICATURE AT ALLAHABAD"
            # Also: "IN THE HIGH COURT AT ..."
            m = re.search(
                r'(?:IN\s+)?(?:THE\s+)?'
                r'(HIGH\s+COURT'
                r'(?:\s+OF\s+JUDICATURE)?'
                r'(?:\s+(?:AT|OF|FOR)\s+[A-Z][A-Z\s]+?)?)'
                r'(?:\s*\[|\s*\n|\s*,|\s*$)',
                header, re.IGNORECASE
            )
            if m:
                court_name = m.group(1).strip().title()
                # Also check for circuit bench
                cb = re.search(
                    r'\[\s*(CIRCUIT\s+BENCH\s+AT\s+[A-Z][A-Z\s]+?)\s*\]',
                    header, re.IGNORECASE
                )
                if cb:
                    bench = cb.group(1).strip().title()
                    return f"{court_name} — {bench}"
                return court_name
            return "High Court"

        if "supreme court" in low:
            return "Supreme Court of India"

        return raw.title()

    @staticmethod
    def _build_case_type_display(case_type_raw: Optional[str], full_text: str) -> Optional[str]:
        """
        Return a user-friendly case type label for the UI.

        For BNSS cases, the internal training category is 'Bail Application (Crpc 439)'
        (since BNSS maps to the nearest CrPC equivalent for the ML model).
        But the UI should show the actual legal provision found in the document.

        Detection priority:
        1. BNSS S.483 → "Bail Application (Section 483 BNSS, 2023)"
        2. BNSS S.528 → "Bail Application — Anticipatory (Section 528 BNSS, 2023)"
        3. PMLA / money laundering → "Criminal — Money Laundering (PMLA)"
        4. Otherwise → format the internal training category more cleanly
        """
        if not case_type_raw:
            return None
        import re
        text_lower = full_text.lower() if full_text else ""

        # BNSS Section 483 (bail)
        if re.search(r'\b483\s+(?:of\s+)?(?:the\s+)?bnss\b|\bbnss\b.*?\b483\b|\bsection\s+483\b.*?\bbnss\b',
                     text_lower):
            return "Bail Application (Section 483 BNSS, 2023)"

        # BNSS Section 528 (anticipatory bail)
        if re.search(r'\b528\s+(?:of\s+)?(?:the\s+)?bnss\b|\bbnss\b.*?\b528\b', text_lower):
            return "Bail Application — Anticipatory (Section 528 BNSS, 2023)"

        # PMLA / money laundering
        if re.search(r'\bpmla\b|\bmoney\s+laundering\b|\bprevention\s+of\s+money\s+laundering\b', text_lower):
            if "bail" in text_lower:
                return "Bail Application — PMLA (Money Laundering)"
            return "Criminal — Money Laundering (PMLA)"

        # Otherwise clean up the internal category name slightly
        return case_type_raw

