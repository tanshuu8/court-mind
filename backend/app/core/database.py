from contextlib import contextmanager
import logging
from typing import Any, AsyncGenerator, Dict, Iterator, Optional
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models.base import Base

logger = logging.getLogger("courtmind.database")

# Async engine for FastAPI endpoints
async_engine = None
AsyncSessionLocal = None

try:
    async_url = settings.DATABASE_URL
    async_kwargs: Dict[str, Any] = {"echo": False, "future": True}
    if not async_url.startswith("sqlite"):
        async_kwargs["pool_pre_ping"] = True
    async_engine = create_async_engine(async_url, **async_kwargs)
    AsyncSessionLocal = async_sessionmaker(
        bind=async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
except Exception as exc:
    logger.warning(f"Could not initialize async database engine: {exc}")

# Sync engine for Alembic, startup hydration, and synchronous RAG persistence
sync_engine = None
SyncSessionLocal = None

try:
    sync_url = settings.VECTOR_DATABASE_URL or settings.DATABASE_URL.replace("+asyncpg", "")
    sync_kwargs: Dict[str, Any] = {"echo": False, "future": True}
    if not sync_url.startswith("sqlite"):
        sync_kwargs["pool_pre_ping"] = True
    sync_engine = create_engine(sync_url, **sync_kwargs)
    SyncSessionLocal = sessionmaker(
        bind=sync_engine,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
except Exception as exc:
    logger.warning(f"Could not initialize sync database engine: {exc}")


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency for yielding database session."""
    if AsyncSessionLocal is None:
        raise RuntimeError("Database session factory is not configured.")
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@contextmanager
def get_sync_db() -> Iterator[Session]:
    """Context manager yielding a synchronous SQLAlchemy session with commit/rollback."""
    if SyncSessionLocal is None:
        raise RuntimeError("Sync database session factory is not configured.")
    session = SyncSessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


async def dispose_engines() -> None:
    """Cleanly dispose async and sync SQLAlchemy engines on application shutdown."""
    if async_engine is not None:
        try:
            await async_engine.dispose()
        except Exception as exc:
            logger.warning(f"Error disposing async database engine: {exc}")
    if sync_engine is not None:
        try:
            sync_engine.dispose()
        except Exception as exc:
            logger.warning(f"Error disposing sync database engine: {exc}")


def is_database_ready() -> bool:
    """Return True if sync_engine can connect and core RAG schema tables exist."""
    if sync_engine is None:
        return False
    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1;"))
            insp = inspect(conn)
            return insp.has_table("documents") and insp.has_table("document_chunks")
    except Exception:
        return False


def check_database_connection() -> Dict[str, Any]:
    """Synchronous health check to verify database connectivity."""
    if sync_engine is None:
        return {
            "status": "unavailable",
            "connected": False,
            "error": "Sync engine not configured",
        }
    try:
        with sync_engine.connect() as conn:
            dialect = conn.dialect.name
            query = "SELECT sqlite_version();" if dialect == "sqlite" else "SELECT version();"
            result = conn.execute(text(query))
            row = result.fetchone()
            version_str = row[0] if row else "Unknown"
            return {
                "status": "healthy",
                "connected": True,
                "dialect": dialect,
                "version": version_str,
            }
    except Exception as exc:
        return {
            "status": "unhealthy",
            "connected": False,
            "error": str(exc),
        }


def check_pgvector_extension() -> Dict[str, Any]:
    """Verifies whether the pgvector extension is available and activated."""
    if sync_engine is None:
        return {
            "installed": False,
            "version": None,
            "error": "Database engine not connected",
        }
    try:
        with sync_engine.connect() as conn:
            if conn.dialect.name != "postgresql":
                return {
                    "installed": False,
                    "dialect": conn.dialect.name,
                    "reason": "pgvector is only used on PostgreSQL",
                }
            # Check if extension is installed in current DB
            result = conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector';")
            )
            row = result.fetchone()
            if row:
                return {
                    "installed": True,
                    "version": row[0],
                }

            # If not yet installed, check if available to create
            avail = conn.execute(
                text("SELECT default_version FROM pg_available_extensions WHERE name = 'vector';")
            ).fetchone()
            if avail:
                return {
                    "installed": False,
                    "available_to_install": True,
                    "available_version": avail[0],
                }
            return {
                "installed": False,
                "available_to_install": False,
                "reason": "pgvector binary not installed on PostgreSQL server",
            }
    except Exception as exc:
        return {
            "installed": False,
            "error": str(exc),
        }
