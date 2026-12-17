"""The AI models Koti offers, and the check of a company's own keys (BYOK).

Decision (2026-12-14): Gemini as the main provider and Groq as backup or free option.
- The Gemini key is always required: it makes the embeddings (app.llm.EMBEDDING_PROVIDER)
  and is the main model, or the backup when the company picks Groq.
- The Groq key is optional with a Gemini model: given, Koti falls back to Groq when Gemini
  is busy or out of quota. It is required when the company picks the free Groq model.
Other providers (OpenAI, Claude) are a future improvement: see PROJECT-PLAN.md, stage 5.

Keys are checked by listing the provider's models: it costs nothing and proves the key
works and can use the chosen model.
"""

from dataclasses import asdict, dataclass

import httpx

from app.llm import EMBEDDING_PROVIDER


@dataclass(frozen=True)
class CatalogModel:
    id: str  # what Odoo sends back: "<provider>:<model>"
    provider: str
    model: str
    label: str  # shown in Odoo, in Spanish
    fallback_model: str | None  # same provider, used when the main one is busy
    keys: tuple[str, ...]  # providers whose key the company must give
    optional_keys: tuple[str, ...]  # providers whose key, if given, becomes the backup
    free: bool  # the provider has a free plan for this model

    def public(self) -> dict:
        return asdict(self)


CATALOG = [
    CatalogModel("gemini:gemini-3.8-flash", "gemini", "gemini-3.8-flash",
                 "Gemini 3.8 Flash (Google), recomendado", "gemini-3.6-flash", ("gemini",), ("groq",), True),
    CatalogModel("gemini:gemini-3.6-flash", "gemini", "gemini-3.6-flash",
                 "Gemini 3.6 Flash (Google)", None, ("gemini",), ("groq",), True),
    CatalogModel("groq:openai/gpt-oss-120b", "groq", "openai/gpt-oss-120b",
                 "GPT-OSS 120B en Groq (gratis, con límites por minuto)", "openai/gpt-oss-20b",
                 ("groq", EMBEDDING_PROVIDER), (), True),
]
BY_ID = {m.id: m for m in CATALOG}

KEY_LABELS = {"gemini": "Google Gemini (aistudio.google.com)", "groq": "Groq (console.groq.com)"}


class KeyError_(ValueError):
    """A key that does not work, with the reason in Spanish."""


def available_models(provider: str, api_key: str, timeout: float = 15.0) -> set[str]:
    """The model ids this key can use. Raises KeyError_ if the key is rejected."""
    try:
        if provider == "gemini":
            # The key goes in a header, never in the URL (URLs end up in logs).
            response = httpx.get("https://generativelanguage.googleapis.com/v1beta/models",
                                 headers={"x-goog-api-key": api_key}, params={"pageSize": 1000}, timeout=timeout)
        elif provider == "groq":
            response = httpx.get("https://api.groq.com/openai/v1/models",
                                 headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)
        else:
            raise KeyError_(f"proveedor desconocido: {provider}")
    except httpx.HTTPError as exc:
        raise KeyError_(f"no se pudo consultar a {provider}: {exc}") from exc
    if response.status_code in (400, 401, 403):
        raise KeyError_(f"la clave de {provider} no es válida")
    if response.status_code >= 400:
        raise KeyError_(f"{provider} respondió {response.status_code} al revisar la clave")
    if provider == "gemini":
        return {m["name"].removeprefix("models/") for m in response.json().get("models", [])}
    return {m["id"] for m in response.json().get("data", [])}


def check_keys(choice: CatalogModel, keys: dict[str, str | None], embedding_model: str) -> None:
    """Raise KeyError_ unless every key the choice needs is given, valid, and can use its model."""
    for provider in choice.keys + choice.optional_keys:
        key = keys.get(provider)
        if not key:
            if provider in choice.optional_keys:
                continue  # no backup: fine
            raise KeyError_(f"falta la clave de {KEY_LABELS[provider]}")
        models = available_models(provider, key)
        if provider == choice.provider and choice.model not in models:
            raise KeyError_(f"la clave de {provider} no tiene acceso al modelo {choice.model}")
        if provider == EMBEDDING_PROVIDER and embedding_model not in models:
            raise KeyError_(f"la clave de {provider} no tiene acceso al modelo de búsqueda {embedding_model}")
