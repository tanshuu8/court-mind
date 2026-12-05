
from fastapi import APIRouter
from app.api.v1.endpoints import health, rag, ml

api_router = APIRouter()

# System
api_router.include_router(health.router, tags=["System"])

# Legal RAG
api_router.include_router(rag.router, prefix="/rag", tags=["Legal RAG"])

# ML Intelligence
api_router.include_router(ml.router, prefix="/ml", tags=["ML Intelligence"])

# Future feature modules:
# api_router.include_router(cases.router, prefix="/cases", tags=["Case Intelligence"])
# api_router.include_router(documents.router, prefix="/documents", tags=["Legal Document Analysis"])
