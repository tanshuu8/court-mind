"""CourtMind Backend — services package."""
from .ml_service import get_ml_engine, load_ml_engine, run_prediction, get_ml_status
from .rag_service import (
    get_document_registry,
    get_ingestion_pipeline,
    get_rag_pipeline,
    get_retriever,
    is_document_indexed,
    preload_sample_judgments,
    register_document,
)
from .storage_service import (
    BaseStorageService,
    InvalidPDFError,
    LocalFileStorageService,
    StorageError,
    StoragePathTraversalError,
    StoredFileInfo,
    get_storage_service,
)

__all__ = [
    "get_ml_engine",
    "load_ml_engine",
    "run_prediction",
    "get_ml_status",
    "get_rag_pipeline",
    "get_ingestion_pipeline",
    "get_retriever",
    "get_document_registry",
    "register_document",
    "is_document_indexed",
    "preload_sample_judgments",
    "BaseStorageService",
    "LocalFileStorageService",
    "StoredFileInfo",
    "StorageError",
    "InvalidPDFError",
    "StoragePathTraversalError",
    "get_storage_service",
]
