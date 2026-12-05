"""Tests for Alembic migrations, ORM DB persistence, restart hydration, and hybrid RRF."""

from pathlib import Path
import tempfile
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.core.database import check_database_connection, check_pgvector_extension
from app.models.chunk import DocumentChunk
from app.models.document import Document
from rag.chunking.splitter import LegalSemanticChunker
from rag.embeddings.embedder import TextEmbedder
from rag.ingestion.loader import DocumentLoader
from rag.ingestion.parser import LegalDocumentParser
from rag.ingestion.pipeline import LegalIngestionPipeline
from rag.retrieval.vector_store import PgVectorRetriever

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CIVIL_PDF = PROJECT_ROOT / "data" / "legal_judgments" / "civil case judgemnt.pdf"


def _run_alembic_upgrade(db_url: str) -> None:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    # alembic/env.py reads settings.VECTOR_DATABASE_URL, so pass via monkeypatch or env
    import os
    from app.core.config import settings
    old_url = settings.VECTOR_DATABASE_URL
    old_env = os.environ.get("VECTOR_DATABASE_URL")
    try:
        settings.VECTOR_DATABASE_URL = db_url
        os.environ["VECTOR_DATABASE_URL"] = db_url
        command.upgrade(cfg, "head")
    finally:
        settings.VECTOR_DATABASE_URL = old_url
        if old_env is None:
            os.environ.pop("VECTOR_DATABASE_URL", None)
        else:
            os.environ["VECTOR_DATABASE_URL"] = old_env


def test_alembic_initializes_fresh_database():
    """Verify Alembic `upgrade head` creates all expected RAG tables on a fresh DB."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_alembic.db"
        db_url = f"sqlite:///{db_path.as_posix()}"

        _run_alembic_upgrade(db_url)

        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
            assert {"users", "documents", "document_chunks", "ingestion_jobs", "alembic_version"} <= tables
        finally:
            engine.dispose()


@pytest.mark.asyncio
async def test_orm_persistence_restart_hydration_and_hybrid_rrf():
    """Verify PDF ingestion persists Document+DocumentChunk rows and hydrates after restart."""
    assert CIVIL_PDF.exists(), f"Missing sample PDF: {CIVIL_PDF}"

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_rag_persist.db"
        db_url = f"sqlite:///{db_path.as_posix()}"
        _run_alembic_upgrade(db_url)

        embedder = TextEmbedder()
        retriever_1 = PgVectorRetriever(connection_url=db_url)
        assert retriever_1._is_db_active is True

        ingestion = LegalIngestionPipeline(
            loader=DocumentLoader(),
            parser=LegalDocumentParser(),
            chunker=LegalSemanticChunker(chunk_size=1200, chunk_overlap=150),
            embedder=embedder,
            retriever=retriever_1,
        )
        result = await ingestion.ingest_file(CIVIL_PDF)
        assert result["status"] == "success"
        doc_id = result["doc_id"]
        expected_chunks = result["chunks_indexed"]
        assert expected_chunks > 0

        # Verify rows exist in ORM tables
        with retriever_1._session_factory() as session:
            doc_row = session.get(Document, doc_id)
            assert doc_row is not None
            assert doc_row.status == "indexed"
            chunk_count = session.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).count()
            assert chunk_count == expected_chunks
        retriever_1._engine.dispose()

        # Simulate full backend restart: brand-new retriever with empty RAM
        retriever_2 = PgVectorRetriever(connection_url=db_url)
        assert len(retriever_2._memory_chunks) == 0
        hydrated = retriever_2.hydrate_from_db()
        assert hydrated == expected_chunks
        assert len(retriever_2._memory_chunks) == expected_chunks
        assert retriever_2._bm25_index.doc_count == expected_chunks

        # Verify hybrid BM25 + dense RRF retrieval works on hydrated data
        q = "Section 24(2) deemed lapse land acquisition"
        q_vec = embedder.embed_query(q)
        hits = await retriever_2.search_similar(q_vec, top_k=3, filters={"doc_id": doc_id}, query_text=q)
        assert len(hits) > 0
        assert all(h["doc_id"] == doc_id for h in hits)
        assert all(h["page_number"] >= 1 for h in hits)
        assert "hybrid_score" in hits[0]
        retriever_2._engine.dispose()


def test_database_health_helpers_handle_unavailable_gracefully():
    db_status = check_database_connection()
    pgv_status = check_pgvector_extension()
    assert isinstance(db_status, dict)
    assert "connected" in db_status
    assert isinstance(pgv_status, dict)
    assert "installed" in pgv_status
