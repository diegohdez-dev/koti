"""Pick the LLM adapter from configuration. The rest of the app only uses this."""

import logging

from app.config import Settings
from app.llm.base import (
    LLMClient, LLMError, LLMQuotaError, LLMResponse, LLMTransientError, ToolCall, ToolResult, ToolSpec, ToolTurn,
)

__all__ = [
    "LLMClient", "LLMError", "LLMQuotaError", "LLMResponse", "LLMTransientError",
    "ToolCall", "ToolResult", "ToolSpec", "ToolTurn", "backup_chain", "get_llm_client",
]


EMBEDDING_PROVIDER = "gemini"  # Groq has no embeddings


def get_llm_client(settings: Settings) -> LLMClient:
    """The configured model, wrapped with retries and fallbacks, in this order:
    main model -> fallback model of the same provider -> backup model of another provider.
    Embeddings always come from Gemini: every company's vectors must be comparable with the
    stored ones (same model, same 768 dimensions), whatever provider writes its text."""
    from app.llm.resilience import ResilientClient

    primary = _build(settings, settings.llm_provider, settings.llm_model)
    fallbacks = []
    if settings.llm_fallback_model and settings.llm_fallback_model != settings.llm_model:
        fallbacks.append(_build(settings, settings.llm_provider, settings.llm_fallback_model))
    if settings.llm_backup_provider and settings.llm_backup_model:
        try:
            fallbacks.append(_build(settings, settings.llm_backup_provider, settings.llm_backup_model))
        except LLMError as exc:  # a missing backup must not stop the app
            logging.getLogger("app.llm").warning("Sin respaldo de otro proveedor: %s", exc)
    embedder = None if settings.llm_provider == EMBEDDING_PROVIDER else _build(
        settings, EMBEDDING_PROVIDER, "(solo embeddings)")
    return ResilientClient(primary, fallbacks, embedder=embedder)


def backup_chain(settings: Settings) -> str:
    """'gemini-3.6-flash, openai/gpt-oss-120b (groq)': the fallbacks, for messages."""
    chain = []
    if settings.llm_fallback_model and settings.llm_fallback_model != settings.llm_model:
        chain.append(settings.llm_fallback_model)
    if settings.llm_backup_provider and settings.llm_backup_model:
        chain.append(f"{settings.llm_backup_model} ({settings.llm_backup_provider})")
    return ", ".join(chain)


def _build(settings: Settings, provider: str, model: str) -> LLMClient:
    if provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMError("Falta GEMINI_API_KEY en .env")
        from app.llm.gemini import GeminiClient

        return GeminiClient(
            api_key=settings.gemini_api_key,
            model=model,
            embedding_model=settings.embedding_model,
            embedding_dimensions=settings.embedding_dimensions,
        )
    if provider == "groq":
        if not settings.groq_api_key:
            raise LLMError("Falta GROQ_API_KEY en .env")
        from app.llm.groq import GroqClient

        return GroqClient(api_key=settings.groq_api_key, model=model)

    raise LLMError(f"El proveedor '{provider}' todavía no tiene adaptador. Disponibles: gemini, groq.")
