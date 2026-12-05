"""Shared RAG singleton service for the FastAPI backend.

Persistence strategy:
  1. When PostgreSQL + pgvector (or another configured SQLAlchemy DB) is ready:
     - Document metadata, chunks, embeddings, and ingestion jobs are stored in
       the ORM tables (`documents`, `document_chunks`, `ingestion_jobs`).
     - On startup, existing indexed documents & chunks are hydrated directly
       from the database into the registry and BM25 index without re-embedding.
     - Only missing bundled or user-uploaded PDFs are newly ingested.
  2. When no live database is available (offline/local fallback):
     - Bundled judgments (`data/legal_judgments/`) and persisted user PDFs
       (`settings.PDF_STORAGE_DIR`) are ingested into RAM on startup.
"""
from datetime import datetime, timezone
import logging
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Set

logger = logging.getLogger("courtmind.rag_service")

# Ensure project root is on sys.path so `rag` package can be imported
_project_root = str(Path(__file__).resolve().parents[3])
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from rag.ingestion.loader import DocumentLoader
from rag.ingestion.parser import LegalDocumentParser
from rag.ingestion.pipeline import LegalIngestionPipeline
from rag.chunking.splitter import LegalSemanticChunker
from rag.embeddings.embedder import TextEmbedder
from rag.retrieval.vector_store import PgVectorRetriever
from rag.generation.llm_client import LLMClient
from rag.generation.pipeline import LegalRAGPipeline
from rag.advocate_matching.matcher import AdvocateMatcher

# ---------------------------------------------------------------------------
# Singletons
# ---------------------------------------------------------------------------
_embedder: Optional[TextEmbedder] = None
_retriever: Optional[PgVectorRetriever] = None
_llm_client: Optional[LLMClient] = None
_rag_pipeline: Optional[LegalRAGPipeline] = None
_ingestion_pipeline: Optional[LegalIngestionPipeline] = None
_advocate_matcher: Optional[AdvocateMatcher] = None

# Registry: doc_id -> metadata dict
_document_registry: Dict[str, Dict[str, Any]] = {}
_initialized: bool = False


def _get_components() -> tuple:
    """Lazy-initialises and returns all shared RAG components."""
    global _embedder, _retriever, _llm_client, _rag_pipeline
    global _ingestion_pipeline, _advocate_matcher, _initialized

    if _initialized:
        return _embedder, _retriever, _llm_client, _rag_pipeline, _ingestion_pipeline, _advocate_matcher

    from app.core.config import settings
    from app.core.database import sync_engine

    _embedder = TextEmbedder()
    _retriever = PgVectorRetriever(
        connection_url=settings.VECTOR_DATABASE_URL,
        embedding_dimension=settings.EMBEDDING_DIMENSION,
        engine=sync_engine,
    )
    _llm_client = LLMClient(
        provider=settings.LLM_PROVIDER,
        model_name=settings.active_llm_model,
        api_key=settings.active_llm_api_key,
        temperature=settings.LLM_TEMPERATURE,
        timeout=settings.LLM_TIMEOUT,
        max_retries=settings.LLM_MAX_RETRIES,
        max_output_tokens=settings.LLM_MAX_OUTPUT_TOKENS,
    )
    _advocate_matcher = AdvocateMatcher()

    _ingestion_pipeline = LegalIngestionPipeline(
        loader=DocumentLoader(),
        parser=LegalDocumentParser(),
        chunker=LegalSemanticChunker(chunk_size=1200, chunk_overlap=150),
        embedder=_embedder,
        retriever=_retriever,
    )

    _rag_pipeline = LegalRAGPipeline(
        embedder=_embedder,
        retriever=_retriever,
        llm_client=_llm_client,
        advocate_matcher=_advocate_matcher,
    )

    _initialized = True
    return _embedder, _retriever, _llm_client, _rag_pipeline, _ingestion_pipeline, _advocate_matcher


def get_rag_pipeline() -> LegalRAGPipeline:
    _, _, _, pipeline, _, _ = _get_components()
    return pipeline


def get_ingestion_pipeline() -> LegalIngestionPipeline:
    _, _, _, _, ingestion, _ = _get_components()
    return ingestion


def get_retriever() -> PgVectorRetriever:
    _, retriever, _, _, _, _ = _get_components()
    return retriever


def get_document_registry() -> Dict[str, Dict[str, Any]]:
    return _document_registry


def register_document(doc_id: str, metadata: Dict[str, Any]) -> None:
    """Adds or updates a document entry in the registry."""
    _document_registry[doc_id] = metadata


def is_document_indexed(doc_id: str) -> bool:
    """Returns True if doc_id is already in the in-memory registry."""
    return doc_id in _document_registry


def persist_document_record(
    doc_id: str,
    title: str,
    court: str,
    year: str,
    page_count: int,
    chunks_indexed: int,
    source_label: str,
    storage_path: str,
    original_filename: str,
    file_size_bytes: int = 0,
    decision_date: Optional[str] = None,
) -> None:
    """Persist Document and IngestionJob records via SQLAlchemy ORM when DB is ready."""
    try:
        from app.core.database import get_sync_db, is_database_ready
        from app.models.document import Document
        from app.models.job import IngestionJob

        if not is_database_ready():
            return

        now = datetime.now(timezone.utc)
        with get_sync_db() as session:
            doc = session.get(Document, doc_id)
            if doc is None:
                doc = Document(
                    id=doc_id,
                    original_filename=original_filename[:255],
                    storage_path=storage_path[:512],
                    file_size_bytes=file_size_bytes,
                    title=title[:500] if title else None,
                    court=court[:255] if court else None,
                    case_number=doc_id[:255],
                    judgment_date=decision_date[:100] if decision_date else None,
                    year=year[:20] if year else None,
                    page_count=page_count,
                    status="indexed",
                    metadata_json={"source": source_label},
                )
                session.add(doc)
            else:
                doc.title = title[:500] if title else doc.title
                doc.court = court[:255] if court else doc.court
                doc.year = year[:20] if year else doc.year
                doc.page_count = page_count
                doc.status = "indexed"
                meta = dict(doc.metadata_json or {})
                meta["source"] = source_label
                doc.metadata_json = meta

            session.flush()
            session.add(
                IngestionJob(
                    document_id=doc_id,
                    status="completed",
                    total_chunks=chunks_indexed,
                    started_at=now,
                    completed_at=now,
                )
            )
    except Exception as exc:
        logger.debug("Skipping ORM document record persistence: %s", exc)


def _hydrate_registry_from_db(retriever: PgVectorRetriever) -> Set[str]:
    """Load persisted Documents and DocumentChunks from DB into memory & BM25."""
    known_paths: Set[str] = set()
    try:
        from app.core.database import get_sync_db, is_database_ready
        from app.models.chunk import DocumentChunk
        from app.models.document import Document
        from sqlalchemy import func

        if not is_database_ready():
            return known_paths

        with get_sync_db() as session:
            docs = session.query(Document).filter(Document.status == "indexed").all()
            if not docs:
                return known_paths

            chunk_counts = dict(
                session.query(DocumentChunk.document_id, func.count(DocumentChunk.id))
                .group_by(DocumentChunk.document_id)
                .all()
            )

            for doc in docs:
                known_paths.add(str(Path(doc.storage_path).resolve()))
                register_document(
                    doc.id,
                    {
                        "doc_id": doc.id,
                        "title": doc.title or "Unknown",
                        "court": doc.court or "Unknown",
                        "year": doc.year or "Unknown",
                        "page_count": doc.page_count,
                        "chunks_indexed": int(chunk_counts.get(doc.id, 0)),
                        "source": (doc.metadata_json or {}).get("source", "database"),
                    },
                )

        hydrated_chunks = retriever.hydrate_from_db()
        logger.info(
            "[db] Hydrated %d documents and %d chunks from persistent database.",
            len(_document_registry),
            hydrated_chunks,
        )
    except Exception as exc:
        logger.warning("Database hydration skipped: %s", exc)
    return known_paths


async def _ingest_directory_to_registry(
    pdf_dir: Path,
    source_label: str,
    known_paths: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Ingests PDFs from a directory that are not already persisted, and registers results."""
    _, retriever, _, _, ingestion, _ = _get_components()

    if not pdf_dir.exists() or not pdf_dir.is_dir():
        return {"status": "skipped", "reason": f"Directory not found: {pdf_dir}"}

    if source_label == "bundled" and len(retriever._memory_chunks) > 0 and len(_document_registry) >= 3:
        logger.info("[bundled] Judgments already indexed in memory, skipping redundant re-embedding.")
        return {"status": "cached", "reason": "already_indexed", "documents_ingested": len(_document_registry)}

    known = known_paths or set()
    ingested = 0
    total_chunks = 0
    details = []

    for pdf_path in sorted(pdf_dir.glob("*.pdf")):
        resolved = str(pdf_path.resolve())
        if resolved in known:
            continue

        result = await ingestion.ingest_file(pdf_path)
        if result.get("status") == "ocr_required":
            continue

        doc_id = result.get("doc_id")
        if doc_id:
            chunks_count = result.get("chunks_indexed", 0)
            total_chunks += chunks_count
            register_document(
                doc_id,
                {
                    "doc_id": doc_id,
                    "title": result.get("title", "Unknown"),
                    "court": result.get("court", "Unknown"),
                    "year": result.get("year", "Unknown"),
                    "page_count": result.get("page_count", 0),
                    "chunks_indexed": chunks_count,
                    "source": source_label,
                },
            )
            persist_document_record(
                doc_id=doc_id,
                title=result.get("title", "Unknown"),
                court=result.get("court", "Unknown"),
                year=result.get("year", "Unknown"),
                page_count=result.get("page_count", 0),
                chunks_indexed=chunks_count,
                source_label=source_label,
                storage_path=resolved,
                original_filename=pdf_path.name,
                file_size_bytes=pdf_path.stat().st_size,
                decision_date=result.get("decision_date"),
            )
            details.append(result)
            ingested += 1

    logger.info(
        f"[{source_label}] Ingested {ingested} documents ({total_chunks} chunks) from {pdf_dir}"
    )
    return {
        "status": "success",
        "documents_ingested": ingested,
        "total_chunks_indexed": total_chunks,
        "details": details,
    }


async def preload_sample_judgments() -> Dict[str, Any]:
    """Pre-indexes or hydrates all PDFs at startup so they are immediately queryable."""
    _, retriever, _, _, _, _ = _get_components()
    project_root = Path(__file__).resolve().parent.parent.parent.parent
    results: Dict[str, Any] = {}

    known_paths = _hydrate_registry_from_db(retriever)

    # 1. Bundled judgments
    bundled_dir = project_root / "data" / "legal_judgments"
    results["bundled"] = await _ingest_directory_to_registry(bundled_dir, "bundled", known_paths=known_paths)

    # 2. User-uploaded PDFs (persistent across restarts)
    try:
        from app.core.config import settings
        upload_dir = Path(settings.PDF_STORAGE_DIR).resolve()
    except Exception:
        upload_dir = project_root / "data" / "stored_documents"

    if upload_dir.exists() and any(upload_dir.glob("*.pdf")):
        results["user_uploaded"] = await _ingest_directory_to_registry(
            upload_dir, "user_uploaded", known_paths=known_paths
        )
    else:
        results["user_uploaded"] = {"status": "skipped", "reason": "No user-uploaded PDFs found"}

    return results
