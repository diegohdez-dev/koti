"""Application settings, read from environment variables and the .env file."""

from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    llm_provider: str = "gemini"
    llm_model: str
    llm_fallback_model: str | None = None  # used when llm_model is busy or out of quota
    # Last fallback, from another provider: used when the whole main provider is down.
    llm_backup_provider: str | None = None  # "groq" or empty
    llm_backup_model: str | None = None
    groq_api_key: str | None = None
    gemini_api_key: str | None = None
    anthropic_api_key: str | None = None
    extraction_few_shot: bool = False  # add solved examples to the extraction prompt (stage 4)
    embedding_model: str = "gemini-embedding-2"
    embedding_dimensions: int = 768
    database_url: str

    odoo_url: str
    odoo_db: str
    odoo_api_key: str | None = None

    # Stage 6: the HTTP service Odoo calls. The secret signs every notice (HMAC); Odoo has a copy.
    koti_webhook_secret: str | None = None
    koti_host: str = "127.0.0.1"
    koti_port: int = 8090
    # The address Odoo uses to reach this service (from inside its Docker container)
    koti_url_for_odoo: str = "http://host.docker.internal:8090"


    # Stage 5: encrypts each company's secrets stored in the database. Only lives here.
    koti_master_key: str | None = None
    koti_company: str | None = None  # default company (slug) for console commands
    # Development only: accept Odoo addresses on this machine or a private network.
    # In production it must stay false (see app.onboarding.check_url).
    koti_allow_private_odoo: bool = False


@lru_cache
def env_settings() -> Settings:
    """The settings of .env, the same for every company."""
    return Settings()


# Stage 5: while working for a company, its own Odoo and AI settings replace the ones in .env.
_company_settings: ContextVar[Settings | None] = ContextVar("company_settings", default=None)


def get_settings() -> Settings:
    return _company_settings.get() or env_settings()


get_settings.cache_clear = env_settings.cache_clear  # kept for code that re-reads .env
