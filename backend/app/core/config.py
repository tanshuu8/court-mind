import json
import os
import re
from pathlib import Path
from typing import List, Union
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_project_root = Path(__file__).resolve().parents[3]
_backend_root = Path(__file__).resolve().parents[2]
_env_candidates = (
    str(_project_root / ".env"),
    str(_backend_root / ".env"),
)
_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def _expand_env_refs(value: str, fallback_map: dict) -> str:
    """Expand ${VAR} placeholders using fallback_map or os.environ."""
    def _repl(match: re.Match) -> str:
        key = match.group(1)
        if key in fallback_map and fallback_map[key]:
            return str(fallback_map[key])
        return os.environ.get(key, match.group(0))
    return _ENV_VAR_RE.sub(_repl, value)


class Settings(BaseSettings):
    """Application Settings using Pydantic BaseSettings."""

    model_config = SettingsConfigDict(
        env_file=_env_candidates,
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Project Metadata
    PROJECT_NAME: str = "CourtMind Backend"
    VERSION: str = "0.1.0"
    API_V1_STR: str = "/api"
    DEBUG: bool = True
    ENVIRONMENT: str = "development"

    # CORS Origins
    FRONTEND_ORIGINS: Union[str, List[str]] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    @field_validator("FRONTEND_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str):
            raw = v.strip()
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        return [str(i).strip() for i in parsed if str(i).strip()]
                except json.JSONDecodeError:
                    pass
            return [i.strip() for i in raw.split(",") if i.strip()]
        if isinstance(v, list):
            return [str(i).strip() for i in v if str(i).strip()]
        return ["http://localhost:5173", "http://127.0.0.1:5173"]

    # Database Configuration
    POSTGRES_USER: str = "courtmind_user"
    POSTGRES_PASSWORD: str = "courtmind_password"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "courtmind_db"
    DATABASE_URL: str = "postgresql+asyncpg://courtmind_user:courtmind_password@localhost:5432/courtmind_db"
    VECTOR_DATABASE_URL: str = "postgresql://courtmind_user:courtmind_password@localhost:5432/courtmind_db"

    @model_validator(mode="after")
    def expand_database_urls(self) -> "Settings":
        vars_map = {
            "POSTGRES_USER": self.POSTGRES_USER,
            "POSTGRES_PASSWORD": self.POSTGRES_PASSWORD,
            "POSTGRES_HOST": self.POSTGRES_HOST,
            "POSTGRES_PORT": str(self.POSTGRES_PORT),
            "POSTGRES_DB": self.POSTGRES_DB,
        }
        self.DATABASE_URL = _expand_env_refs(self.DATABASE_URL, vars_map)
        self.VECTOR_DATABASE_URL = _expand_env_refs(self.VECTOR_DATABASE_URL, vars_map)
        return self

    # LLM Generation Settings (Groq primary, Google Gemini secondary)
    LLM_PROVIDER: str = "groq"
    LLM_MODEL_NAME: str = ""
    GROQ_API_KEY: str = ""
    GROQ_MODEL_NAME: str = "qwen/qwen3.8-27b"
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL_NAME: str = "gemini-3.5-flash"
    LLM_API_KEY: str = ""
    LLM_TEMPERATURE: float = 0.1
    LLM_TIMEOUT: float = 60.0
    LLM_MAX_RETRIES: int = 2
    LLM_MAX_OUTPUT_TOKENS: int = 600

    # Embedding Settings
    EMBEDDING_PROVIDER: str = "sentence-transformers"
    EMBEDDING_MODEL: str = "sentence-transformers/all-MiniLM-L6-v2"
    EMBEDDING_DIMENSION: int = 384

    # External Legal Search Provider (Mode B Optional Search)
    EXTERNAL_SEARCH_PROVIDER: str = "none"
    EXTERNAL_SEARCH_API_KEY: str = ""

    # Storage & Upload Limits
    PDF_STORAGE_DIR: str = "./data/stored_documents"
    MAX_UPLOAD_SIZE_MB: int = 50

    @field_validator("PDF_STORAGE_DIR", mode="after")
    @classmethod
    def resolve_pdf_storage_dir(cls, v: str) -> str:
        path = Path(v)
        if not path.is_absolute():
            path = (_project_root / path).resolve()
        return str(path)

    @property
    def active_llm_model(self) -> str:
        """Resolve the active model name for the configured LLM provider."""
        provider = self.LLM_PROVIDER.lower().strip()
        if self.LLM_MODEL_NAME and self.LLM_MODEL_NAME.strip():
            return self.LLM_MODEL_NAME.strip()
        if provider == "groq":
            return self.GROQ_MODEL_NAME.strip() or "qwen/qwen3.8-27b"
        if provider == "gemini":
            return self.GEMINI_MODEL_NAME.strip() or "gemini-3.5-flash"
        return "qwen/qwen3.8-27b"

    @property
    def active_llm_api_key(self) -> str:
        """Resolve the API key for the configured LLM provider."""
        provider = self.LLM_PROVIDER.lower().strip()
        if provider == "groq":
            return (self.GROQ_API_KEY or self.LLM_API_KEY).strip()
        if provider == "gemini":
            return (self.GEMINI_API_KEY or self.LLM_API_KEY).strip()
        return self.LLM_API_KEY.strip()


settings = Settings()
