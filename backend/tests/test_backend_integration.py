"""Targeted integration tests for the merged CourtMind FastAPI backend."""

from pathlib import Path
from fastapi.testclient import TestClient

from app.core.config import Settings, settings
from app.main import app
from app.api.v1.endpoints.ml import _PDF_STORE_DIR

client = TestClient(app)


def test_health_both_prefixes():
    for prefix in ("/api", "/api/v1"):
        resp = client.get(f"{prefix}/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "service": "court-mind-backend"}


def test_openapi_registers_rag_and_ml_routes():
    paths = app.openapi()["paths"]
    expected = [
        "/api/health",
        "/api/v1/health",
        "/api/rag/health",
        "/api/rag/documents",
        "/api/rag/upload",
        "/api/rag/ask",
        "/api/rag/summarize",
        "/api/v1/rag/health",
        "/api/ml/status",
        "/api/ml/predict",
        "/api/ml/predict-pdf",
        "/api/ml/store-pdf/{case_id}",
        "/api/ml/predict-stored/{case_id}",
        "/api/v1/ml/status",
    ]
    for path in expected:
        assert path in paths, f"Missing OpenAPI route: {path}"


def test_cors_allows_frontend_origin():
    resp = client.get(
        "/api/health",
        headers={"Origin": "http://localhost:5173"},
    )
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_settings_storage_and_llm_resolution():
    storage_path = Path(settings.PDF_STORAGE_DIR)
    assert storage_path.is_absolute()
    assert storage_path.parts[-2:] == ("data", "stored_documents")

    groq_cfg = Settings(
        LLM_PROVIDER="groq",
        LLM_MODEL_NAME="",
        GROQ_MODEL_NAME="qwen/qwen3.8-27b",
        GROQ_API_KEY="test-groq-key",
        GEMINI_API_KEY="test-gemini-key",
        FRONTEND_ORIGINS='["http://localhost:5173", "http://127.0.0.1:5173"]',
    )
    assert groq_cfg.active_llm_model == "qwen/qwen3.8-27b"
    assert groq_cfg.active_llm_api_key == "test-groq-key"
    assert groq_cfg.FRONTEND_ORIGINS == ["http://localhost:5173", "http://127.0.0.1:5173"]

    gemini_cfg = Settings(
        LLM_PROVIDER="gemini",
        LLM_MODEL_NAME="",
        GEMINI_MODEL_NAME="gemini-3.5-flash",
        GROQ_API_KEY="test-groq-key",
        GEMINI_API_KEY="test-gemini-key",
    )
    assert gemini_cfg.active_llm_model == "gemini-3.5-flash"
    assert gemini_cfg.active_llm_api_key == "test-gemini-key"


def test_rag_health_and_documents():
    health = client.get("/api/rag/health")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok"
    assert data["llm"]["provider"] == settings.LLM_PROVIDER
    assert data["llm"]["model"] == settings.active_llm_model

    docs = client.get("/api/rag/documents")
    assert docs.status_code == 200
    assert "documents" in docs.json()


def test_ml_status_endpoint():
    resp = client.get("/api/ml/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("ready", "unavailable")
    assert "classifier_model" in data
    assert "regressor_model" in data


def test_ml_store_pdf_validation_and_path_safety():
    # Reject invalid / traversal case_id
    bad = client.post(
        "/api/ml/store-pdf/..evil",
        files={"file": ("doc.pdf", b"%PDF-1.4\n%test", "application/pdf")},
    )
    assert bad.status_code == 400

    bad_stored = client.post("/api/ml/predict-stored/..evil")
    assert bad_stored.status_code == 400

    # Reject non-PDF magic bytes
    fake_pdf = client.post(
        "/api/ml/store-pdf/uc-test-001",
        files={"file": ("doc.pdf", b"not a pdf", "application/pdf")},
    )
    assert fake_pdf.status_code == 422

    # Accept valid PDF header and clean up
    case_id = "uc-test-valid-001"
    stored_file = _PDF_STORE_DIR / f"{case_id}.pdf"
    try:
        ok = client.post(
            f"/api/ml/store-pdf/{case_id}",
            files={"file": ("doc.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF", "application/pdf")},
        )
        assert ok.status_code == 200
        payload = ok.json()
        assert payload["case_id"] == case_id
        assert payload["stored"] is True
        assert payload["size_bytes"] > 0
        assert stored_file.exists()
    finally:
        stored_file.unlink(missing_ok=True)
