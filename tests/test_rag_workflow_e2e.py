"""Focused end-to-end workflow tests for the 5 /api/rag/* endpoints."""

from pathlib import Path
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CIVIL_PDF = PROJECT_ROOT / "data" / "legal_judgments" / "civil case judgemnt.pdf"


@pytest.mark.asyncio
async def test_rag_endpoints_complete_workflow():
    """Verify GET /health, GET /documents, POST /upload, POST /ask, POST /summarize."""
    assert CIVIL_PDF.exists(), f"Missing sample PDF: {CIVIL_PDF}"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. GET /api/rag/health
        health_resp = await client.get("/api/rag/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["status"] == "ok"
        assert health_data["llm"]["configured"] is True

        # 2. POST /api/rag/upload
        with open(CIVIL_PDF, "rb") as f:
            upload_resp = await client.post(
                "/api/rag/upload",
                files={"file": ("civil_case_judgment.pdf", f, "application/pdf")},
            )
        assert upload_resp.status_code == 201
        upload_data = upload_resp.json()
        assert upload_data["status"] == "success"
        assert upload_data["chunks_indexed"] > 0
        assert upload_data["page_count"] == 6
        doc_id = upload_data["doc_id"]

        # 3. GET /api/rag/documents (uploaded doc is listed)
        docs_resp = await client.get("/api/rag/documents")
        assert docs_resp.status_code == 200
        doc_ids = {d["doc_id"] for d in docs_resp.json()["documents"]}
        assert doc_id in doc_ids

        # 4. POST /api/rag/ask (document mode with citations & page numbers)
        ask_resp = await client.post(
            "/api/rag/ask",
            json={
                "doc_id": doc_id,
                "question": "Why was the Delhi High Court deemed lapse order set aside?",
                "mode": "document",
                "top_k": 3,
            },
        )
        assert ask_resp.status_code == 200
        ask_data = ask_resp.json()
        assert ask_data["status"] == "success"
        assert ask_data["is_grounded"] is True
        assert len(ask_data["citations"]) > 0
        assert all(c["page_number"] >= 1 for c in ask_data["citations"])
        assert ask_data["provider"] == health_data["llm"]["provider"]

        # 5. POST /api/rag/summarize
        sum_resp = await client.post("/api/rag/summarize", json={"doc_id": doc_id})
        assert sum_resp.status_code == 200
        sum_data = sum_resp.json()
        assert sum_data["status"] == "success"
        assert len(sum_data["summary"]) > 50
        assert sum_data["total_pages"] == 6
