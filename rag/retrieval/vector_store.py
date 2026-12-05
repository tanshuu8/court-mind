import json
import logging
import os
from typing import Any, Dict, List, Optional

from rag.retrieval.bm25 import BM25Index

logger = logging.getLogger("courtmind.vector_store")


class PgVectorRetriever:
    """Manages index operations and hybrid retrieval over SQLAlchemy ORM (PostgreSQL + pgvector) and memory.

    Features:
    - Unified ORM persistence using `documents` and `document_chunks` tables (no duplicate raw-SQL table)
    - Supports PostgreSQL + pgvector native HNSW cosine search as well as SQLite/in-memory fallback
    - Preserves Hybrid BM25 + Dense Cosine retrieval with Reciprocal Rank Fusion (RRF, k=60)
    - Hydrates in-memory BM25 + dense cache from database on startup
    """

    def __init__(
        self,
        connection_url: Optional[str] = None,
        table_name: str = "document_chunks",
        embedding_dimension: int = 384,
        engine: Optional[Any] = None,
    ) -> None:
        self.connection_url = connection_url if connection_url is not None else os.getenv("VECTOR_DATABASE_URL")
        self.table_name = table_name
        self.dimension = embedding_dimension

        # In-memory storage cache / fallback
        self._memory_chunks: Dict[str, Dict[str, Any]] = {}
        self._memory_embeddings: Dict[str, List[float]] = {}
        self._is_db_active: bool = False
        self._is_postgres_active: bool = False
        self._engine: Optional[Any] = engine
        self._session_factory: Optional[Any] = None

        # BM25 lexical index (rebuilt on each upsert / hydration)
        self._bm25_index: BM25Index = BM25Index()

        if self._engine is not None:
            self._init_orm_from_engine(self._engine)
        elif self.connection_url and not self.connection_url.startswith("memory:"):
            self._try_init_db()

    def _init_orm_from_engine(self, engine: Any) -> None:
        """Bind to an existing SQLAlchemy Engine if schema tables exist."""
        try:
            from sqlalchemy import inspect, text
            from sqlalchemy.orm import sessionmaker

            with engine.connect() as conn:
                conn.execute(text("SELECT 1;"))
                insp = inspect(conn)
                if not (insp.has_table("documents") and insp.has_table("document_chunks")):
                    self._is_db_active = False
                    self._is_postgres_active = False
                    return
                dialect_name = conn.dialect.name

            self._engine = engine
            self._session_factory = sessionmaker(
                bind=self._engine,
                expire_on_commit=False,
                autocommit=False,
                autoflush=False,
            )
            self._is_db_active = True
            self._is_postgres_active = dialect_name == "postgresql"
        except Exception as exc:
            logger.debug("Database unavailable for PgVectorRetriever (%s); using in-memory mode.", exc)
            self._is_db_active = False
            self._is_postgres_active = False

    def _try_init_db(self) -> None:
        """Attempt connection to SQLAlchemy database and verify ORM tables exist."""
        try:
            from sqlalchemy import create_engine

            kwargs: Dict[str, Any] = {"echo": False, "future": True}
            if self.connection_url and not self.connection_url.startswith("sqlite"):
                kwargs["pool_pre_ping"] = True
            engine = create_engine(self.connection_url, **kwargs)
            self._init_orm_from_engine(engine)
        except Exception as exc:
            logger.debug("Could not initialize DB engine in PgVectorRetriever (%s); using in-memory mode.", exc)
            self._is_db_active = False
            self._is_postgres_active = False

    def hydrate_from_db(self) -> int:
        """Load persisted chunks and embeddings from `document_chunks` into memory & BM25."""
        if not self._is_db_active or self._session_factory is None:
            return 0

        try:
            from app.models.chunk import DocumentChunk

            with self._session_factory() as session:
                rows = session.query(DocumentChunk).order_by(DocumentChunk.document_id, DocumentChunk.chunk_index).all()
                if not rows:
                    return 0

                for row in rows:
                    emb = row.embedding
                    if isinstance(emb, str):
                        emb = json.loads(emb)
                    elif hasattr(emb, "tolist"):
                        emb = emb.tolist()

                    meta = dict(row.metadata_json or {})
                    meta.setdefault("doc_id", row.document_id)
                    meta.setdefault("chunk_id", row.id)
                    meta.setdefault("chunk_index", row.chunk_index)
                    meta.setdefault("page_number", row.page_number)

                    self._memory_chunks[row.id] = {
                        "chunk_id": row.id,
                        "doc_id": row.document_id,
                        "chunk_index": row.chunk_index,
                        "page_number": row.page_number,
                        "text": row.text,
                        "metadata": meta,
                    }
                    self._memory_embeddings[row.id] = list(emb) if emb is not None else [0.0] * self.dimension

                self._bm25_index.index_chunks(list(self._memory_chunks.values()))
                return len(rows)
        except Exception as exc:
            logger.warning("Failed to hydrate chunks from DB: %s", exc)
            return 0

    async def upsert_chunks(
        self, chunks: List[Dict[str, Any]], embeddings: List[List[float]]
    ) -> int:
        """Store chunks and vector embeddings in memory, BM25, and ORM database (if active)."""
        if len(chunks) != len(embeddings):
            raise ValueError(
                f"Chunks count ({len(chunks)}) must match embeddings count ({len(embeddings)})."
            )

        if not chunks:
            return 0

        for chunk, emb in zip(chunks, embeddings):
            chunk_id = chunk["chunk_id"]
            self._memory_chunks[chunk_id] = chunk
            self._memory_embeddings[chunk_id] = emb

        # Rebuild BM25 index over all currently stored chunks
        self._bm25_index.index_chunks(list(self._memory_chunks.values()))

        if self._is_db_active and self._session_factory is not None:
            try:
                from app.models.document import Document
                from app.models.chunk import DocumentChunk

                with self._session_factory() as session:
                    # Ensure parent Document rows exist for foreign key integrity
                    seen_docs: Dict[str, Dict[str, Any]] = {}
                    for c in chunks:
                        doc_id = c["doc_id"]
                        if doc_id not in seen_docs:
                            seen_docs[doc_id] = c.get("metadata", {})

                    for doc_id, meta in seen_docs.items():
                        existing_doc = session.get(Document, doc_id)
                        if existing_doc is None:
                            file_meta = meta.get("file_meta", {}) if isinstance(meta.get("file_meta"), dict) else {}
                            storage_path = str(
                                file_meta.get("source")
                                or meta.get("source")
                                or f"memory://{doc_id}"
                            )
                            # Avoid unique constraint collision on storage_path
                            dup = session.query(Document).filter(Document.storage_path == storage_path).first()
                            if dup is not None and dup.id != doc_id:
                                storage_path = f"{storage_path}#{doc_id}"

                            session.add(
                                Document(
                                    id=doc_id,
                                    original_filename=str(file_meta.get("file_name") or meta.get("title") or f"{doc_id}.pdf")[:255],
                                    storage_path=storage_path[:512],
                                    file_size_bytes=int(file_meta.get("file_size") or 0),
                                    title=str(meta.get("title") or doc_id)[:500],
                                    court=str(meta.get("court") or "Unknown")[:255],
                                    case_number=str(doc_id)[:255],
                                    judgment_date=str(meta.get("decision_date") or "")[:100] or None,
                                    year=str(meta.get("year") or "")[:20] or None,
                                    bench=str(meta.get("bench") or "")[:500] or None,
                                    page_count=int(meta.get("page_count") or 1),
                                    status="indexed",
                                    metadata_json=meta if isinstance(meta, dict) else {},
                                )
                            )

                    session.flush()

                    for c, emb in zip(chunks, embeddings):
                        page_num = int(c.get("page_number", c.get("metadata", {}).get("page_number", 1)))
                        session.merge(
                            DocumentChunk(
                                id=c["chunk_id"],
                                document_id=c["doc_id"],
                                chunk_index=int(c["chunk_index"]),
                                page_number=page_num,
                                text=c["text"],
                                metadata_json=c.get("metadata", {}),
                                embedding=list(emb),
                            )
                        )
                    session.commit()
            except Exception as exc:
                logger.warning("ORM chunk persistence failed (in-memory index remains active): %s", exc)

        return len(chunks)

    async def search_similar(
        self,
        query_embedding: List[float],
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
        query_text: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Query nearest neighbors using Hybrid BM25 + Dense Cosine RRF."""
        if self._is_postgres_active and self._session_factory is not None:
            try:
                return self._search_postgres_hybrid(
                    query_embedding,
                    top_k=top_k,
                    filters=filters,
                    query_text=query_text,
                )
            except Exception as exc:
                logger.warning("PostgreSQL pgvector search failed (%s); falling back to memory.", exc)

        return self._search_memory(query_embedding, top_k, filters, query_text=query_text)

    def _search_memory(
        self,
        query_vec: List[float],
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
        query_text: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Hybrid BM25 + dense cosine similarity search with Reciprocal Rank Fusion (RRF)."""
        q_lower = query_text.lower() if query_text else ""
        RRF_K = 60

        candidate_ids: List[str] = []
        for chunk_id, chunk in self._memory_chunks.items():
            if filters and not self._matches_filters(chunk, filters):
                continue
            candidate_ids.append(chunk_id)

        if not candidate_ids:
            return []

        candidate_set = set(candidate_ids)

        # Dense cosine similarity ranking
        dense_scores: List[tuple] = []
        for chunk_id in candidate_ids:
            emb = self._memory_embeddings.get(chunk_id)
            if emb is None:
                continue
            sim = sum(a * b for a, b in zip(query_vec, emb))
            sim = max(-1.0, min(1.0, sim))
            dense_scores.append((chunk_id, sim))

        overview_terms = [
            "what is this case about", "what is the case about", "overview",
            "facts of the case", "about this case", "parties", "what happened",
        ]
        if query_text and any(term in q_lower for term in overview_terms):
            boosted = []
            for chunk_id, sim in dense_scores:
                chunk = self._memory_chunks[chunk_id]
                idx = chunk.get("chunk_index", 999)
                pg = chunk.get("page_number", chunk.get("metadata", {}).get("page_number", 999))
                if idx <= 4 or pg <= 2:
                    sim = min(1.0, sim + 0.12)
                boosted.append((chunk_id, sim))
            dense_scores = boosted

        dense_scores.sort(key=lambda x: x[1], reverse=True)
        dense_rank: Dict[str, int] = {cid: rank + 1 for rank, (cid, _) in enumerate(dense_scores)}
        dense_score_map: Dict[str, float] = {cid: s for cid, s in dense_scores}

        # BM25 lexical ranking
        bm25_results: List[tuple] = []
        if query_text and self._bm25_index.doc_count > 0:
            raw_bm25 = self._bm25_index.search(query_text, top_k=len(candidate_ids) * 2, filters=filters)
            bm25_results = [(cid, score) for cid, score in raw_bm25 if cid in candidate_set]

        bm25_rank: Dict[str, int] = {cid: rank + 1 for rank, (cid, _) in enumerate(bm25_results)}

        worst_bm25_rank = len(candidate_ids) + 1
        fused: Dict[str, float] = {}
        for chunk_id in candidate_ids:
            r_dense = dense_rank.get(chunk_id, worst_bm25_rank)
            r_bm25 = bm25_rank.get(chunk_id, worst_bm25_rank)
            fused[chunk_id] = 1.0 / (RRF_K + r_dense) + 1.0 / (RRF_K + r_bm25)

        sorted_chunks = sorted(fused.items(), key=lambda x: x[1], reverse=True)

        results: List[Dict[str, Any]] = []
        for chunk_id, rrf_score in sorted_chunks[:top_k]:
            chunk = self._memory_chunks[chunk_id]
            dense_sim = dense_score_map.get(chunk_id, 0.0)
            page_num = chunk.get("page_number", chunk.get("metadata", {}).get("page_number", 1))
            results.append({
                "chunk_id": chunk["chunk_id"],
                "doc_id": chunk["doc_id"],
                "chunk_index": chunk["chunk_index"],
                "page_number": page_num,
                "text": chunk["text"],
                "metadata": chunk.get("metadata", {}),
                "similarity_score": round(max(0.0, dense_sim), 5),
                "hybrid_score": round(rrf_score, 6),
                "distance": round(1.0 - max(0.0, dense_sim), 5),
            })
        return results

    def _search_postgres_hybrid(
        self,
        query_vec: List[float],
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
        query_text: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """PostgreSQL pgvector HNSW cosine distance + BM25 RRF fusion."""
        from sqlalchemy import or_
        from app.models.chunk import DocumentChunk
        from app.models.document import Document

        RRF_K = 60
        candidate_limit = max(top_k * 5, 30)

        with self._session_factory() as session:
            distance_expr = DocumentChunk.embedding.cosine_distance(query_vec)
            q = session.query(
                DocumentChunk,
                (1.0 - distance_expr).label("similarity_score"),
            ).join(Document, DocumentChunk.document_id == Document.id)

            if filters:
                for k, v in filters.items():
                    if v is None or v == "":
                        continue
                    val_str = str(v).strip()
                    if k in ("doc_id", "case_id"):
                        q = q.filter(
                            or_(
                                DocumentChunk.document_id.ilike(f"%{val_str}%"),
                                Document.title.ilike(f"%{val_str}%"),
                            )
                        )
                    elif k == "court":
                        q = q.filter(Document.court.ilike(f"%{val_str}%"))
                    elif k == "year":
                        q = q.filter(Document.year == val_str)

            rows = q.order_by(distance_expr.asc()).limit(candidate_limit).all()
            if not rows:
                return []

            dense_rank: Dict[str, int] = {}
            dense_score_map: Dict[str, float] = {}
            pg_chunks: Dict[str, Dict[str, Any]] = {}

            for rank, (row, sim_val) in enumerate(rows, start=1):
                sim = max(0.0, min(1.0, float(sim_val)))
                dense_rank[row.id] = rank
                dense_score_map[row.id] = sim
                pg_chunks[row.id] = {
                    "chunk_id": row.id,
                    "doc_id": row.document_id,
                    "chunk_index": row.chunk_index,
                    "page_number": row.page_number,
                    "text": row.text,
                    "metadata": dict(row.metadata_json or {}),
                }

            bm25_rank: Dict[str, int] = {}
            if query_text and self._bm25_index.doc_count > 0:
                raw_bm25 = self._bm25_index.search(query_text, top_k=candidate_limit, filters=filters)
                bm25_rank = {cid: rank for rank, (cid, _) in enumerate(raw_bm25, start=1)}

            all_ids = list(pg_chunks.keys())
            for cid in bm25_rank:
                if cid not in pg_chunks and cid in self._memory_chunks:
                    pg_chunks[cid] = self._memory_chunks[cid]
                    all_ids.append(cid)

            worst_rank = len(all_ids) + 1
            fused: Dict[str, float] = {}
            for cid in all_ids:
                r_dense = dense_rank.get(cid, worst_rank)
                r_bm25 = bm25_rank.get(cid, worst_rank)
                fused[cid] = 1.0 / (RRF_K + r_dense) + 1.0 / (RRF_K + r_bm25)

            sorted_ids = sorted(fused.items(), key=lambda x: x[1], reverse=True)
            results: List[Dict[str, Any]] = []
            for cid, rrf_score in sorted_ids[:top_k]:
                c = pg_chunks[cid]
                sim = dense_score_map.get(cid, 0.0)
                results.append({
                    "chunk_id": c["chunk_id"],
                    "doc_id": c["doc_id"],
                    "chunk_index": c["chunk_index"],
                    "page_number": c.get("page_number", 1),
                    "text": c["text"],
                    "metadata": c.get("metadata", {}),
                    "similarity_score": round(sim, 5),
                    "hybrid_score": round(rrf_score, 6),
                    "distance": round(1.0 - sim, 5),
                })
            return results

    def _calculate_hybrid_boost(self, chunk: Dict[str, Any], q_lower: str) -> float:
        """Legacy compatibility helper; boosting is handled via BM25 RRF fusion."""
        return 0.0

    def _matches_filters(self, chunk: Dict[str, Any], filters: Dict[str, Any]) -> bool:
        """Evaluate whether a chunk matches strict filter criteria."""
        meta = chunk.get("metadata", {})
        for key, val in filters.items():
            if val is None or val == "":
                continue
            val_str = str(val).strip().lower()

            if key in ("doc_id", "case_id"):
                chunk_doc = str(chunk.get("doc_id", "")).lower()
                meta_doc = str(meta.get("doc_id", "")).lower()
                chunk_title = str(meta.get("title", "")).lower()
                if val_str in chunk_doc or chunk_doc in val_str or val_str in meta_doc or val_str in chunk_title:
                    continue
                return False

            elif key == "court":
                chunk_court = str(meta.get("court", "")).lower()
                if val_str in chunk_court or chunk_court in val_str:
                    continue
                return False

            elif key == "year":
                if str(meta.get("year", "")) == str(val):
                    continue
                return False

            else:
                if key in chunk and str(chunk[key]).lower() == val_str:
                    continue
                if key in meta and str(meta[key]).lower() == val_str:
                    continue
                return False

        return True

    def clear(self) -> None:
        """Clear stored chunks from memory, BM25 index, and ORM database (if active)."""
        self._memory_chunks.clear()
        self._memory_embeddings.clear()
        self._bm25_index = BM25Index()
        if self._is_db_active and self._session_factory is not None:
            try:
                from app.models.chunk import DocumentChunk

                with self._session_factory() as session:
                    session.query(DocumentChunk).delete()
                    session.commit()
            except Exception as exc:
                logger.warning("Failed to clear document_chunks in DB: %s", exc)
