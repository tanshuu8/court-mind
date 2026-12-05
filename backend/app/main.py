
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import dispose_engines
from app.services.ml_service import load_ml_engine
from app.services.rag_service import preload_sample_judgments

logger = logging.getLogger("courtmind")


def _run_rag_preload_sync() -> None:
    """Run RAG judgment preloading in a worker-thread event loop."""
    asyncio.run(preload_sample_judgments())


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Load ML models and preload RAG judgments during startup."""

    # Initialize ML engine in worker thread
    logger.info("[Startup] Loading CourtMind ML inference engine...")

    try:
        ml_status = await asyncio.to_thread(load_ml_engine)

        if ml_status["status"] == "ready":
            logger.info(
                "[Startup] ML engine ready. Classifier=%s Regressor=%s Features=%d",
                ml_status["classifier_model"],
                ml_status["regressor_model"],
                ml_status["feature_count"],
            )
        else:
            logger.warning(
                "[Startup] ML engine unavailable: %s",
                ml_status.get("message", "Unknown error"),
            )
    except Exception as e:
        logger.exception("[Startup] ML initialization failed: %s", e)

    # Initialize RAG service without blocking the FastAPI event loop
    try:
        logger.info("[Startup] Preloading legal judgments...")
        await asyncio.to_thread(_run_rag_preload_sync)
        logger.info("[Startup] RAG preload complete.")
    except Exception as e:
        logger.warning("[Startup] RAG preload notice: %s", e)

    yield

    logger.info("[Shutdown] CourtMind backend shutting down.")
    await dispose_engines()


def create_application() -> FastAPI:
    """Application factory for CourtMind FastAPI service."""

    application = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        description=(
            "CourtMind AI Backend — Court Case Delay Intelligence "
            "& Legal Document Analysis."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.FRONTEND_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Mount API routers
    application.include_router(api_router, prefix=settings.API_V1_STR)

    if settings.API_V1_STR != "/api/v1":
        application.include_router(api_router, prefix="/api/v1")

    return application


app = create_application()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
    )
