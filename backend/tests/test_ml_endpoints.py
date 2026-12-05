"""
CourtMind Backend — tests/test_ml_endpoints.py

Integration tests for POST /api/ml/predict and GET /api/ml/status.
Uses FastAPI TestClient (no running server needed).
"""

import sys
import os
import pytest
from fastapi.testclient import TestClient

# Ensure the backend app is importable
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app

client = TestClient(app)


# ------------------------------------------------------------------ #
# Fixtures
# ------------------------------------------------------------------ #

LAND_ACQ_PAYLOAD = {
    "court_type": "District & Sessions Court",
    "case_type": "Land Acquisition Reference",
    "elapsed_days": 740,
    "number_of_hearings": 22,
    "number_of_adjournments": 15,
    "judge_transfer_count": 3,
    "filing_date": "2022-01-10",
    "first_hearing_date": "2022-02-28",
    "acts_sections": "Land Acquisition Act Arbitration",
    "female_petitioner": 0,
    "female_defendant": 0,
}

BAIL_APP_PAYLOAD = {
    "court_type": "Magistrate Court",
    "case_type": "Bail Application (CrPC 439)",
    "elapsed_days": 18,
    "number_of_hearings": 2,
    "number_of_adjournments": 0,
    "judge_transfer_count": 0,
    "filing_date": "2024-10-01",
    "first_hearing_date": "2024-10-10",
    "acts_sections": "Code Of Criminal Procedure 1973 Section 439",
}


# ------------------------------------------------------------------ #
# GET /api/ml/status
# ------------------------------------------------------------------ #

class TestMLStatus:
    def test_status_returns_200(self):
        resp = client.get("/api/ml/status")
        assert resp.status_code == 200

    def test_status_has_required_fields(self):
        resp = client.get("/api/ml/status")
        data = resp.json()
        assert "status" in data
        assert "classifier_model" in data
        assert "regressor_model" in data
        assert "feature_count" in data
        assert "shap_background_rows" in data

    def test_status_is_ready(self):
        """ML engine must be ready if artifacts exist."""
        resp = client.get("/api/ml/status")
        data = resp.json()
        assert data["status"] == "ready", (
            f"ML engine unavailable: {data.get('message')}. "
            "Run court-mind/ml/train.py to regenerate artifacts."
        )

    def test_status_feature_count_is_24(self):
        resp = client.get("/api/ml/status")
        data = resp.json()
        if data["status"] == "ready":
            assert data["feature_count"] == 24

    def test_status_shap_background_loaded(self):
        resp = client.get("/api/ml/status")
        data = resp.json()
        if data["status"] == "ready":
            assert data["shap_background_rows"] == 200


# ------------------------------------------------------------------ #
# POST /api/ml/predict — happy path
# ------------------------------------------------------------------ #

class TestMLPredict:
    def test_predict_land_acquisition_returns_200(self):
        resp = client.post("/api/ml/predict", json=LAND_ACQ_PAYLOAD)
        assert resp.status_code == 200

    def test_predict_bail_application_returns_200(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        assert resp.status_code == 200

    def test_predict_response_has_all_top_level_keys(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        data = resp.json()
        assert "delay_risk" in data
        assert "duration" in data
        assert "shap_contributions" in data
        assert "classifier_model" in data
        assert "regressor_model" in data
        assert "warnings" in data

    def test_predict_delay_risk_fields(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        dr = resp.json()["delay_risk"]
        assert "risk_tier" in dr
        assert "risk_label" in dr
        assert "confidence_pct" in dr
        assert "probabilities" in dr
        assert dr["risk_label"] in ["Low", "Medium", "High"]
        assert dr["risk_tier"] in [0, 1, 2]

    def test_predict_duration_fields(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        dur = resp.json()["duration"]
        assert dur["remaining_days"] >= 1
        assert dur["remaining_months"] > 0
        assert "expected_disposal_date" in dur
        assert len(dur["confidence_range_days"]) == 2

    def test_predict_probabilities_sum_to_100(self):
        resp = client.post("/api/ml/predict", json=LAND_ACQ_PAYLOAD)
        probs = resp.json()["delay_risk"]["probabilities"]
        total = probs["low"] + probs["medium"] + probs["high"]
        assert abs(total - 100.0) < 1.0, f"Probabilities sum to {total}"

    def test_predict_probabilities_in_range(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        probs = resp.json()["delay_risk"]["probabilities"]
        for name, val in probs.items():
            assert 0.0 <= val <= 100.0, f"{name}={val} out of range"

    def test_predict_remaining_days_non_negative(self):
        resp = client.post("/api/ml/predict", json=LAND_ACQ_PAYLOAD)
        assert resp.json()["duration"]["remaining_days"] >= 1

    def test_predict_shap_contributions_is_dict(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        shap = resp.json()["shap_contributions"]
        assert isinstance(shap, dict)

    def test_predict_warnings_is_list(self):
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        assert isinstance(resp.json()["warnings"], list)

    def test_predict_bail_expected_low_risk(self):
        """Bail application with minimal activity should not be High risk."""
        resp = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD)
        label = resp.json()["delay_risk"]["risk_label"]
        assert label in ["Low", "Medium"], f"Expected Low/Medium for bail, got {label}"

    # ------------------------------------------------------------------ #
    # Minimal / partial input
    # ------------------------------------------------------------------ #

    def test_predict_minimal_input_no_crash(self):
        """Only required fields should work without crash."""
        minimal = {
            "court_type": "Magistrate Court",
            "case_type": "Bail Application (CrPC 439)",
        }
        resp = client.post("/api/ml/predict", json=minimal)
        assert resp.status_code == 200

    def test_predict_with_filing_date_no_elapsed(self):
        """filing_date should derive elapsed_days when omitted."""
        payload = {
            "court_type": "Magistrate Court",
            "case_type": "Bail Application (CrPC 439)",
            "filing_date": "2023-06-01",
        }
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 200
        # Warnings should mention filing_date derivation
        warnings = resp.json()["warnings"]
        assert any("filing_date" in w.lower() for w in warnings)

    def test_predict_unseen_case_type_no_crash(self):
        """Completely unknown case_type should not crash — zeroed dummies."""
        payload = {
            "court_type": "Magistrate Court",
            "case_type": "Alien Abduction Case 2050",
            "number_of_hearings": 5,
            "elapsed_days": 120,
        }
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 200
        warnings = resp.json()["warnings"]
        assert any("not seen during training" in w for w in warnings)

    # ------------------------------------------------------------------ #
    # Validation errors (422)
    # ------------------------------------------------------------------ #

    def test_predict_missing_court_type_returns_422(self):
        payload = {"case_type": "Bail Application (CrPC 439)"}
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 422

    def test_predict_missing_case_type_returns_422(self):
        payload = {"court_type": "Magistrate Court"}
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 422

    def test_predict_invalid_date_format_returns_422(self):
        payload = dict(BAIL_APP_PAYLOAD)
        payload["filing_date"] = "01/10/2024"   # wrong format
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 422

    # ------------------------------------------------------------------ #
    # Data leakage guard (422)
    # ------------------------------------------------------------------ #

    def test_predict_total_duration_days_rejected(self):
        """total_duration_days is a target column — must be rejected."""
        payload = dict(BAIL_APP_PAYLOAD)
        payload["total_duration_days"] = 500
        resp = client.post("/api/ml/predict", json=payload)
        # ML validator raises ValueError -> mapped to 422
        assert resp.status_code == 422

    def test_predict_remaining_duration_days_rejected(self):
        payload = dict(BAIL_APP_PAYLOAD)
        payload["remaining_duration_days"] = 120
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 422

    def test_predict_target_delay_risk_rejected(self):
        payload = dict(BAIL_APP_PAYLOAD)
        payload["target_delay_risk"] = 0
        resp = client.post("/api/ml/predict", json=payload)
        assert resp.status_code == 422

    # ------------------------------------------------------------------ #
    # Determinism
    # ------------------------------------------------------------------ #

    def test_predict_deterministic(self):
        """Same input twice must return identical risk label and remaining_days."""
        r1 = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD).json()
        r2 = client.post("/api/ml/predict", json=BAIL_APP_PAYLOAD).json()
        assert r1["delay_risk"]["risk_label"] == r2["delay_risk"]["risk_label"]
        assert r1["duration"]["remaining_days"] == r2["duration"]["remaining_days"]


class TestMLPredictPDF:
    def test_predict_pdf_rejects_non_pdf(self):
        resp = client.post(
            "/api/ml/predict-pdf",
            files={"file": ("notes.txt", b"hello world", "text/plain")},
        )
        assert resp.status_code == 422

    def test_predict_pdf_rejects_empty_file(self):
        resp = client.post(
            "/api/ml/predict-pdf",
            files={"file": ("empty.pdf", b"", "application/pdf")},
        )
        assert resp.status_code == 422

    def test_predict_pdf_high_court_case3_returns_insufficient_without_fake_numbers(self):
        case3_path = (
            r"C:/Users/pragn/.gemini/antigravity/brain/"
            r"bec5dd32-b3a4-4e7a-8c88-1cca6ff132f0/.user_uploaded/"
            r"media_1795862146025_96f7b03e.pdf"
        )
        if not os.path.exists(case3_path):
            pytest.skip("case_3.pdf fixture not present on disk")

        with open(case3_path, "rb") as f:
            resp = client.post(
                "/api/ml/predict-pdf",
                files={"file": ("case_3.pdf", f, "application/pdf")},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["delay_risk"] is None
        assert data["duration"] is None
        assert data["shap_contributions"] == {}
        ef = data["extracted_fields"]
        assert ef["reliability"] == "insufficient"
        assert ef["case_id"] == "CRM (SB)/13/2026"
        assert "High Court" in (ef["court_type_display"] or "")
        assert ef["case_type_display"] == "Bail Application (Section 483 BNSS, 2023)"


