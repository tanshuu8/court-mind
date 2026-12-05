"""
CourtMind — ML Pydantic Schemas
Request and response models for the ML inference API endpoints.
"""

from typing import Dict, List, Optional, Any
from pydantic import BaseModel, Field, field_validator


# ------------------------------------------------------------------ #
# Request schema
# ------------------------------------------------------------------ #

class MLPredictRequest(BaseModel):
    """
    Input payload for case delay risk + duration prediction.
    All fields except court_type and case_type are optional with safe defaults.
    """

    court_type: str = Field(
        ...,
        description="Court hierarchy level",
        examples=["District & Sessions Court", "Magistrate Court", "High Court"],
    )
    case_type: str = Field(
        ...,
        description="Type / category of the case",
        examples=["Land Acquisition Reference", "Bail Application (CrPC 439)", "Original Suit (Civil Property)"],
    )
    elapsed_days: Optional[float] = Field(
        default=None,
        ge=1, le=36500,
        description="Days elapsed since case was filed. Derived from filing_date if omitted.",
    )
    number_of_hearings: Optional[float] = Field(
        default=None,
        ge=1, le=500,
        description="Total hearings held so far.",
    )
    number_of_adjournments: Optional[float] = Field(
        default=None,
        ge=0, le=500,
        description="Total adjournments granted so far.",
    )
    judge_transfer_count: Optional[float] = Field(
        default=None,
        ge=0, le=20,
        description="Number of bench / judge transfers.",
    )
    filing_date: Optional[str] = Field(
        default=None,
        description="Case filing date in YYYY-MM-DD format. Used to derive elapsed_days.",
        examples=["2022-06-01"],
    )
    first_hearing_date: Optional[str] = Field(
        default=None,
        description="Date of first court hearing in YYYY-MM-DD format.",
        examples=["2022-07-15"],
    )
    acts_sections: Optional[str] = Field(
        default=None,
        description="Acts and sections cited in the case.",
        examples=["Land Acquisition Act Arbitration", "IPC Section 302"],
    )
    female_petitioner: Optional[int] = Field(
        default=0,
        ge=0, le=1,
        description="1 if petitioner is female, 0 otherwise.",
    )
    female_defendant: Optional[int] = Field(
        default=0,
        ge=0, le=1,
        description="1 if defendant is female, 0 otherwise.",
    )

    @field_validator("filing_date", "first_hearing_date", mode="before")
    @classmethod
    def validate_date_format(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        from datetime import datetime
        try:
            datetime.strptime(str(v).strip(), "%Y-%m-%d")
        except ValueError:
            raise ValueError("Date must be in YYYY-MM-DD format.")
        return str(v).strip()

    model_config = {
        "json_schema_extra": {
            "example": {
                "court_type": "District & Sessions Court",
                "case_type": "Land Acquisition Reference",
                "elapsed_days": 400,
                "number_of_hearings": 12,
                "number_of_adjournments": 6,
                "judge_transfer_count": 2,
                "filing_date": "2022-06-01",
                "first_hearing_date": "2022-07-15",
                "acts_sections": "Land Acquisition Act Arbitration",
                "female_petitioner": 0,
                "female_defendant": 0,
            }
        }
    }


# ------------------------------------------------------------------ #
# Response sub-schemas
# ------------------------------------------------------------------ #

class ClassProbabilities(BaseModel):
    low: float = Field(..., description="Probability of Low delay risk (%)")
    medium: float = Field(..., description="Probability of Medium delay risk (%)")
    high: float = Field(..., description="Probability of High delay risk (%)")


class DelayRiskResult(BaseModel):
    risk_tier: int = Field(..., description="0=Low, 1=Medium, 2=High")
    risk_label: str = Field(..., description="Human-readable risk label: Low / Medium / High")
    confidence_pct: float = Field(..., description="Confidence percentage of the predicted class (0-100)")
    probabilities: ClassProbabilities


class DurationResult(BaseModel):
    remaining_days: int = Field(..., ge=1, description="Predicted remaining days (always >= 1)")
    remaining_months: float = Field(..., description="Predicted remaining months")
    expected_disposal_date: str = Field(..., description="Estimated disposal date (YYYY-MM-DD)")
    confidence_range_days: List[int] = Field(..., description="[lower, upper] day range (+/-18% heuristic interval)")


# ------------------------------------------------------------------ #
# Main response schema
# ------------------------------------------------------------------ #

class MLPredictResponse(BaseModel):
    """Full ML prediction response for a single court case."""

    # Priority 1
    delay_risk: DelayRiskResult

    # Priority 2
    duration: DurationResult

    # Explainability
    shap_contributions: Dict[str, float] = Field(
        default_factory=dict,
        description="Top SHAP feature contributions. Positive = pushes toward predicted class.",
    )

    # Model metadata
    classifier_model: str = Field(..., description="Name of classifier model used")
    regressor_model: str = Field(..., description="Name of regressor model used")

    # Non-fatal warnings from input validation
    warnings: List[str] = Field(
        default_factory=list,
        description="Non-fatal issues detected during input validation (clamped values, unseen categories, etc.)",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "delay_risk": {
                    "risk_tier": 1,
                    "risk_label": "Medium",
                    "confidence_pct": 87.3,
                    "probabilities": {"low": 5.1, "medium": 87.3, "high": 7.6},
                },
                "duration": {
                    "remaining_days": 215,
                    "remaining_months": 7.1,
                    "expected_disposal_date": "2026-06-05",
                    "confidence_range_days": [176, 253],
                },
                "shap_contributions": {
                    "elapsed_days": 0.812,
                    "adjournment_rate": 0.431,
                    "judge_transfer_count": 0.218,
                },
                "classifier_model": "XGBoost",
                "regressor_model": "XGBoost",
                "warnings": [],
            }
        }
    }


# ------------------------------------------------------------------ #
# PDF prediction schemas
# ------------------------------------------------------------------ #

class ExtractedCaseFields(BaseModel):
    """Case fields extracted from an uploaded PDF."""

    case_id: Optional[str] = Field(None, description="Extracted case number / ID")
    court_type_raw: Optional[str] = Field(None, description="Raw court type string from PDF")
    court_type_mapped: Optional[str] = Field(None, description="Mapped training-compatible court type")
    court_type_display: Optional[str] = Field(None, description="Human-readable court label for UI")
    case_type_raw: Optional[str] = Field(None, description="Raw case type string from PDF")
    case_type_mapped: Optional[str] = Field(None, description="Mapped training-compatible case type")
    case_type_display: Optional[str] = Field(None, description="Human-readable case type label for UI (e.g. BNSS provision)")
    actual_case_type_key: Optional[str] = Field(None, description="SHAP key for the mapped case type (for frontend filtering)")
    filing_date: Optional[str] = Field(None, description="Extracted filing date (YYYY-MM-DD)")
    elapsed_days: Optional[float] = Field(None, description="Calculated elapsed days from filing date")
    number_of_hearings: Optional[float] = Field(None, description="Extracted or derived hearing count")
    number_of_adjournments: Optional[float] = Field(None, description="Extracted adjournment count")
    judge_transfer_count: Optional[float] = Field(None, description="Extracted judge transfer count")
    reliability: str = Field(..., description="Prediction reliability: high / medium / low / insufficient")
    is_scanned: bool = Field(default=False, description="True if PDF appears to be a scanned image")
    provenance: Dict[str, Any] = Field(
        default_factory=dict,
        description="Feature provenance: extracted / derived / imputed / unavailable / approximated keys",
    )
    unsupported_categories: Dict[str, str] = Field(
        default_factory=dict,
        description="Categories from the PDF that are outside the model's training domain, e.g. 'court_type': 'High Court'",
    )


class MLPredictPDFResponse(BaseModel):
    """Full ML prediction response for a PDF-uploaded court case."""

    # Priority 1 (None when reliability == "insufficient")
    delay_risk: Optional[DelayRiskResult] = None

    # Priority 2 (None when reliability == "insufficient")
    duration: Optional[DurationResult] = None

    # Explainability
    shap_contributions: Dict[str, float] = Field(
        default_factory=dict,
        description="Top SHAP feature contributions.",
    )

    # Model metadata
    classifier_model: str = Field(default="", description="Name of classifier model used")
    regressor_model: str = Field(default="", description="Name of regressor model used")

    # Extracted PDF information
    extracted_fields: ExtractedCaseFields

    # Warnings
    warnings: List[str] = Field(
        default_factory=list,
        description="Extraction warnings, imputation notices, and validation issues.",
    )


# ------------------------------------------------------------------ #
# ML status / health schema
# ------------------------------------------------------------------ #

class MLStatusResponse(BaseModel):
    """ML service readiness status."""

    status: str = Field(..., description="'ready' or 'unavailable'")
    classifier_model: str = Field(..., description="Loaded classifier name")
    regressor_model: str = Field(..., description="Loaded regressor name")
    feature_count: int = Field(..., description="Number of features the models expect")
    shap_background_rows: int = Field(..., description="SHAP background dataset size")
    artifacts_path: str = Field(..., description="Absolute path to saved model artifacts")
    message: str = Field(default="", description="Error message if status is unavailable")

