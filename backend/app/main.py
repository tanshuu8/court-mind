import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.services.ml_service import load_ml_engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan handler.
    Loads the ML inference engine once at startup so the first request is fast.
    """
    logger.info("[Startup] Loading CourtMind ML inference engine...")
    ml_status = load_ml_engine()
    if ml_status["status"] == "ready":
        logger.info(
            "[Startup] ML engine ready. Classifier=%s  Regressor=%s  Features=%d",
            ml_status["classifier_model"],
            ml_status["regressor_model"],
            ml_status["feature_count"],
        )
    else:
        logger.warning(
            "[Startup] ML engine UNAVAILABLE: %s. "
            "Run court-mind/ml/train.py to regenerate artifacts. "
            "/api/ml/predict will return 503 until fixed.",
            ml_status["message"],
        )
    yield
    logger.info("[Shutdown] CourtMind backend shutting down.")


def create_application() -> FastAPI:
    """Application factory for CourtMind FastAPI service."""
    application = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        description=(
            "CourtMind AI Backend — Court Case Delay Intelligence & Legal Document Analysis.\n\n"
            "**ML Endpoints** (no database required):\n"
            "- `POST /api/ml/predict` — Predict case delay risk + remaining duration\n"
            "- `GET  /api/ml/status`  — Check ML engine readiness"
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # Configure CORS middleware
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.FRONTEND_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Mount API routers
    application.include_router(api_router, prefix=settings.API_V1_STR)

    return application


app = create_application()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
