"""
CourtMind — ML API Endpoints  (backend/app/api/v1/endpoints/ml.py)

Provides three endpoints:

  POST /api/ml/predict
      Full ML inference: delay risk + duration + SHAP explanations.

  POST /api/ml/predict-pdf
      PDF-driven ML inference: upload a court PDF, extract fields automatically,
      then run delay risk + duration + SHAP explanations.

  GET  /api/ml/status
      ML engine readiness check (is model loaded? which model? how many features?).

The heavy lifting is done by app/services/ml_service.py which holds the
CourtMindInference singleton loaded once at startup.
"""

import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from fastapi import APIRouter, HTTPException, UploadFile, File, status

from app.schemas.ml import (
    MLPredictRequest,
    MLPredictResponse,
    MLPredictPDFResponse,
    MLStatusResponse,
    ClassProbabilities,
    DelayRiskResult,
    DurationResult,
    ExtractedCaseFields,
)
from app.services.ml_service import run_prediction, get_ml_status

# Bootstrap ML path so pdf_pipeline can be imported from backend context
# This file is at: backend/app/api/v1/endpoints/ml.py
# We need:          court-mind/ml/
_ENDPOINTS_DIR = os.path.dirname(os.path.abspath(__file__))          # backend/app/api/v1/endpoints/
_V1_DIR        = os.path.dirname(_ENDPOINTS_DIR)                      # backend/app/api/v1/
_API_DIR       = os.path.dirname(_V1_DIR)                             # backend/app/api/
_APP_DIR       = os.path.dirname(_API_DIR)                            # backend/app/
_BACKEND_DIR   = os.path.dirname(_APP_DIR)                            # backend/
_COURT_MIND    = os.path.dirname(_BACKEND_DIR)                        # court-mind/
_ML_DIR        = os.path.join(_COURT_MIND, "ml")                      # court-mind/ml/
if os.path.isdir(_ML_DIR) and _ML_DIR not in sys.path:
    sys.path.insert(0, _ML_DIR)

logger = logging.getLogger(__name__)
router = APIRouter()

# ── Persistent PDF store ──────────────────────────────────────────────────────
# PDFs are saved here during upload so the detail page can auto-predict
# without requiring the user to re-select the file.
_PDF_STORE_DIR = (Path(tempfile.gettempdir()) / "courtmind_pdfs").resolve()
_PDF_STORE_DIR.mkdir(parents=True, exist_ok=True)
_MAX_ML_PDF_BYTES = 10 * 1024 * 1024
_SAFE_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def _resolve_stored_pdf_path(case_id: str) -> Path:
    """Validate case_id and resolve a safe path inside _PDF_STORE_DIR."""
    if not case_id or ".." in case_id or not _SAFE_CASE_ID_RE.fullmatch(case_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid case_id. Only alphanumeric characters, '-', '_', and '.' are allowed.",
        )
    target = (_PDF_STORE_DIR / f"{case_id}.pdf").resolve()
    try:
        target.relative_to(_PDF_STORE_DIR)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid case_id path.",
        )
    return target


# ------------------------------------------------------------------ #
# POST /ml/predict
# ------------------------------------------------------------------ #

@router.post(
    "/predict",
    response_model=MLPredictResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict Case Delay Risk and Remaining Duration",
    description=(
        "Runs the CourtMind dual-task ML inference pipeline on a single court case.\n\n"
        "**Priority 1 — Delay Risk Classification**\n"
        "Returns LOW / MEDIUM / HIGH risk label with class probabilities.\n\n"
        "**Priority 2 — Duration Estimation**\n"
        "Returns predicted remaining days, months, expected disposal date, "
        "and a heuristic confidence interval.\n\n"
        "Also returns SHAP feature contributions explaining the prediction.\n\n"
        "**Note:** Models are trained on synthetic data. Results are indicative, "
        "not legally binding."
    ),
    tags=["ML Intelligence"],
)
def predict(request: MLPredictRequest) -> MLPredictResponse:
    """
    Full ML inference for a court case.
    Input is validated by both Pydantic (schema) and the ML InputValidator (leakage / range checks).
    """
    # Convert Pydantic model to plain dict, dropping None values so ML defaults kick in
    raw = {k: v for k, v in request.model_dump().items() if v is not None}

    logger.info(
        "[ML] /predict called — court_type=%s  case_type=%s",
        raw.get("court_type"), raw.get("case_type"),
    )

    try:
        result = run_prediction(raw)
    except RuntimeError as exc:
        # ML engine not loaded (startup failure or missing artifacts)
        logger.error("[ML] Engine not available: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"ML engine unavailable: {exc}. Run ml/train.py to generate model artifacts.",
        )
    except ValueError as exc:
        # ValidationError from ML input validator (data leakage, all fields missing)
        logger.warning("[ML] Validation error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    except Exception as exc:
        logger.exception("[ML] Unexpected prediction error")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Prediction failed: {type(exc).__name__}: {exc}",
        )

    # Map flat result dict -> nested Pydantic response
    probs = result.get("probabilities", {})
    range_days = result.get("confidence_range_days", [1, 1])

    return MLPredictResponse(
        delay_risk=DelayRiskResult(
            risk_tier=result["risk_tier"],
            risk_label=result["risk_label"],
            confidence_pct=result["confidence_pct"],
            probabilities=ClassProbabilities(
                low=probs.get("low", 0.0),
                medium=probs.get("medium", 0.0),
                high=probs.get("high", 0.0),
            ),
        ),
        duration=DurationResult(
            remaining_days=result["remaining_days"],
            remaining_months=result["remaining_months"],
            expected_disposal_date=result["expected_disposal_date"],
            confidence_range_days=range_days,
        ),
        shap_contributions={
            k: v for k, v in result.get("shap_contributions", {}).items()
            if not k.startswith("_")  # strip internal error keys
        },
        classifier_model=result.get("classifier_model", ""),
        regressor_model=result.get("regressor_model", ""),
        warnings=result.get("warnings", []),
    )


# ------------------------------------------------------------------ #
# GET /ml/status
# ------------------------------------------------------------------ #

@router.get(
    "/status",
    response_model=MLStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="ML Engine Status",
    description=(
        "Returns the readiness status of the ML inference engine.\n\n"
        "- **status: ready** — models are loaded and predictions can be made.\n"
        "- **status: unavailable** — artifact files are missing or failed to load. "
        "Run `ml/train.py` to regenerate."
    ),
    tags=["ML Intelligence"],
)
def ml_status() -> MLStatusResponse:
    """ML engine readiness check."""
    info = get_ml_status()
    return MLStatusResponse(**info)


def _build_pdf_response(pdf_result) -> MLPredictPDFResponse:
    """Build MLPredictPDFResponse from PDFPredictionResult consistently for /predict-pdf and /predict-stored."""
    reliability = pdf_result.prediction_reliability  # "high"/"medium"/"low"/"insufficient"

    all_warnings = list(pdf_result.extraction_warnings or []) + list(pdf_result.validation_warnings or [])
    if reliability in ("low", "insufficient"):
        all_warnings.insert(0, f"Prediction reliability: {reliability.upper()} — extracted features may be incomplete.")

    # Only reject with 422 when the PDF itself has no extractable text layer (scanned/empty)
    if pdf_result.is_scanned:
        warn_text = "; ".join(all_warnings) or "Scanned or unreadable PDF."
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Could not extract text from PDF: {warn_text}",
        )

    court_type_mapped = (
        pdf_result.extracted_features.get("court_type")
        or pdf_result.derived_features.get("court_type")
    )
    case_type_mapped = (
        pdf_result.extracted_features.get("case_type")
        or pdf_result.derived_features.get("case_type")
    )
    elapsed_days = (
        pdf_result.extracted_features.get("elapsed_days")
        or pdf_result.derived_features.get("elapsed_days")
    )
    hearings = (
        pdf_result.extracted_features.get("number_of_hearings")
        or pdf_result.derived_features.get("number_of_hearings")
        or (pdf_result.hearing_count if pdf_result.hearing_count is not None else None)
    )
    adjournments = (
        pdf_result.extracted_features.get("number_of_adjournments")
        or pdf_result.derived_features.get("number_of_adjournments")
        or (pdf_result.adjournment_count if pdf_result.adjournment_count is not None else None)
    )
    judge_transfers = (
        pdf_result.extracted_features.get("judge_transfer_count")
        or pdf_result.derived_features.get("judge_transfer_count")
        or (pdf_result.judge_transfer_count if pdf_result.judge_transfer_count is not None else None)
    )

    extracted_summary = ExtractedCaseFields(
        case_id=pdf_result.case_id,
        court_type_raw=pdf_result.court_name_raw,
        court_type_mapped=court_type_mapped,
        court_type_display=getattr(pdf_result, "court_type_display", None),
        case_type_raw=pdf_result.case_type_raw,
        case_type_mapped=case_type_mapped,
        case_type_display=getattr(pdf_result, "case_type_display", None),
        actual_case_type_key=getattr(pdf_result, "actual_case_type_key", None),
        filing_date=pdf_result.filing_date_str,
        elapsed_days=elapsed_days,
        number_of_hearings=hearings,
        number_of_adjournments=adjournments,
        judge_transfer_count=judge_transfers,
        reliability=reliability,
        is_scanned=pdf_result.is_scanned,
        provenance={
            "extracted": list(pdf_result.extracted_features.keys()),
            "derived": list(pdf_result.derived_features.keys()),
            "imputed": list(pdf_result.imputed_features.keys()),
            "unavailable": list(pdf_result.unavailable_features),
            "approximated": list(getattr(pdf_result, "approximated_features", {}).keys()),
        },
        unsupported_categories=getattr(pdf_result, "approximated_features", {}),
    )

    # When insufficient (e.g., High Court outside training domain + no hearing history),
    # return extracted case info without misleading ML probabilities/durations.
    if reliability == "insufficient" or pdf_result.risk_label is None:
        return MLPredictPDFResponse(
            delay_risk=None,
            duration=None,
            shap_contributions={},
            classifier_model=pdf_result.classifier_model or "",
            regressor_model=pdf_result.regressor_model or "",
            warnings=all_warnings,
            extracted_fields=extracted_summary,
        )

    probs = pdf_result.probabilities or {}
    range_days = pdf_result.confidence_range_days or [1, 1]

    return MLPredictPDFResponse(
        delay_risk=DelayRiskResult(
            risk_tier=pdf_result.risk_tier,
            risk_label=pdf_result.risk_label,
            confidence_pct=pdf_result.confidence_pct,
            probabilities=ClassProbabilities(
                low=probs.get("low", 0.0),
                medium=probs.get("medium", 0.0),
                high=probs.get("high", 0.0),
            ),
        ),
        duration=DurationResult(
            remaining_days=pdf_result.remaining_days,
            remaining_months=pdf_result.remaining_months,
            expected_disposal_date=pdf_result.expected_disposal_date,
            confidence_range_days=range_days,
        ),
        shap_contributions={
            k: v for k, v in (pdf_result.shap_contributions or {}).items()
            if not k.startswith("_")
        },
        classifier_model=pdf_result.classifier_model or "",
        regressor_model=pdf_result.regressor_model or "",
        warnings=all_warnings,
        extracted_fields=extracted_summary,
    )


# ------------------------------------------------------------------ #
# POST /ml/predict-pdf
# ------------------------------------------------------------------ #

@router.post(
    "/predict-pdf",
    response_model=MLPredictPDFResponse,
    status_code=status.HTTP_200_OK,
    summary="PDF-driven Case Delay Risk Prediction",
    description=(
        "Upload a court PDF document. The backend extracts case information "
        "automatically (case type, court type, filing date, hearings, adjournments, "
        "judge transfers) and runs the XGBoost delay-risk classifier.\n\n"
        "Returns the same prediction as /predict plus extracted case fields "
        "and feature provenance (extracted / derived / imputed / unavailable).\n\n"
        "**Note:** Models are trained on synthetic data. Results are indicative, "
        "not legally binding."
    ),
    tags=["ML Intelligence"],
)
async def predict_pdf(file: UploadFile = File(..., description="Court PDF document (max 10 MB)")) -> MLPredictPDFResponse:
    """
    PDF-driven ML inference.
    Accepts a multipart PDF upload, extracts case features, runs prediction.
    """
    # Validate file type
    if not (file.filename or "").lower().endswith(".pdf") and file.content_type not in ("application/pdf",):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only PDF files are accepted.",
        )

    # Read upload into a temp file
    contents = await file.read()
    if len(contents) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Uploaded file is empty.",
        )
    if len(contents) > _MAX_ML_PDF_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File too large. Maximum size is 10 MB.",
        )

    # Import PDFInferencePipeline lazily (heavy import, only when endpoint used)
    try:
        from inference.pdf_pipeline import PDFInferencePipeline
    except ImportError as exc:
        logger.error("[ML] PDFInferencePipeline import failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"PDF inference pipeline not available: {exc}",
        )

    # Write to temp file and run pipeline
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(contents)
            tmp_path = tmp.name

        logger.info("[ML] /predict-pdf — file=%s size=%d bytes", file.filename, len(contents))

        pipeline = PDFInferencePipeline()
        pdf_result = pipeline.predict_from_pdf(tmp_path)

    except Exception as exc:
        logger.exception("[ML] PDF prediction error")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"PDF prediction failed: {type(exc).__name__}: {exc}",
        )
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return _build_pdf_response(pdf_result)



# ------------------------------------------------------------------ #
# POST /ml/store-pdf/{case_id}
# Store a PDF on the server so it can be predicted later without re-upload.
# ------------------------------------------------------------------ #

@router.post(
    "/store-pdf/{case_id}",
    status_code=status.HTTP_200_OK,
    summary="Store PDF for a case (enables auto-predict on detail page)",
    tags=["ML Intelligence"],
)
async def store_pdf(case_id: str, file: UploadFile = File(...)):
    """
    Save the uploaded PDF to server-side storage keyed by case_id.
    After this call, POST /ml/predict-stored/{case_id} can run prediction
    without requiring the user to re-upload the file.
    """
    dest = _resolve_stored_pdf_path(case_id)

    if not (file.filename or "").lower().endswith(".pdf") and file.content_type not in ("application/pdf",):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only PDF files are accepted.",
        )

    contents = await file.read()
    if len(contents) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Uploaded file is empty.",
        )
    if len(contents) > _MAX_ML_PDF_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File too large. Maximum size is 10 MB.",
        )
    if not contents.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Uploaded file is not a valid PDF document.",
        )

    try:
        dest.write_bytes(contents)
        size = len(contents)
        logger.info("[ML] Stored PDF case_id=%s size=%d bytes at %s", case_id, size, dest)
        return {"case_id": case_id, "stored": True, "size_bytes": size}
    except Exception as exc:
        logger.exception("[ML] store-pdf error")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not store PDF: {exc}",
        )


# ------------------------------------------------------------------ #
# POST /ml/predict-stored/{case_id}
# Run ML prediction on a previously stored PDF — no file upload needed.
# ------------------------------------------------------------------ #

@router.post(
    "/predict-stored/{case_id}",
    response_model=MLPredictPDFResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict from stored PDF (no file re-upload required)",
    tags=["ML Intelligence"],
)
async def predict_stored(case_id: str):
    """
    Run the PDF inference pipeline on a previously stored PDF.
    Returns the same response as /predict-pdf but needs no file upload.
    Returns 404 if no PDF was stored for this case_id.
    """
    stored_path = _resolve_stored_pdf_path(case_id)
    if not stored_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No stored PDF found for case_id '{case_id}'. Upload using /store-pdf/{case_id} first.",
        )

    try:
        from inference.pdf_pipeline import PDFInferencePipeline  # noqa: PLC0415
        pipeline   = PDFInferencePipeline()
        pdf_result = pipeline.predict_from_pdf(str(stored_path))
    except Exception as exc:
        logger.exception("[ML] predict-stored error for case_id=%s", case_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Prediction failed: {type(exc).__name__}: {exc}",
        )

    return _build_pdf_response(pdf_result)
