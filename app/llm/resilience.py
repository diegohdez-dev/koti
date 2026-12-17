"""Resilience: what to do when the AI provider fails.

Not every failure deserves the same answer:
- Busy model or timeout (503, 504): temporary. Wait a little longer each time and retry,
  then switch to the next fallback model (another model of the same provider, then
  another provider: a whole provider can be down at once).
- Rate limit per minute (429 that says "try again in 7s"): wait what the provider asks,
  if it is short, and retry the same model.
- Quota used up (429 with a long or no wait, like a daily quota): waiting does not fix it,
  so go straight to the fallback model, which has its own quota.
- Anything else (invalid key, bad request): fail now. Retrying would not fix it.

ResilientClient wraps any LLMClient, so the rest of the app does not change.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from pydantic import BaseModel

from app.llm.base import (
    EmbeddingKind, LLMClient, LLMQuotaError, LLMResponse, LLMTransientError,
    ToolResult, ToolSession, ToolSpec, ToolTurn,
)

log = logging.getLogger("app.llm")
T = TypeVar("T")


@dataclass
class RetryPolicy:
    attempts: int = 3  # tries per model, the first one included
    base_delay: float = 2.0  # seconds before the 1st retry; doubles each time (2, 4, 8...)
    max_delay: float = 20.0
    max_quota_wait: float = 65.0  # longest "try again in N s" worth waiting for (per-minute limits)
    rate_limit_waits: int = 6  # how many per-minute limits to wait out in one call

    def delay(self, retry_number: int) -> float:
        return min(self.base_delay * 2 ** (retry_number - 1), self.max_delay)


class ResilientClient(LLMClient):
    def __init__(self, primary: LLMClient, fallback: LLMClient | list[LLMClient] | None = None,
                 policy: RetryPolicy | None = None, sleep: Callable[[float], None] = time.sleep,
                 embedder: LLMClient | None = None):
        self.primary = primary
        # Who makes the embeddings: the primary client, unless its provider has none (Groq).
        self.embedder = embedder or primary
        # Tried in order after the primary one.
        self.fallbacks = fallback if isinstance(fallback, list) else [fallback] if fallback else []
        self.policy = policy or RetryPolicy()
        self._sleep = sleep  # replaceable in tests, so they do not really wait
        self.provider = primary.provider
        self.model = primary.model
        self.embedding_model = self.embedder.embedding_model
        self.embedding_dimensions = self.embedder.embedding_dimensions

    def generate_json(self, *, system: str, prompt: str, schema: type[BaseModel]) -> LLMResponse:
        # The response says which model answered, so its cost uses the right price.
        return self._with_fallback(lambda c: c.generate_json(system=system, prompt=prompt, schema=schema))

    def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        # Retries only, never another model: vectors from a different embedding model
        # cannot be compared with the ones already stored.
        return self.retry(self.embedder.embedding_model, lambda: self.embedder.embed(texts, kind))

    def start_tool_session(self, *, system: str, tools: list[ToolSpec], force_tool: bool) -> ToolSession:
        return ResilientToolSession(self, system, tools, force_tool)

    def clients(self) -> list[LLMClient]:
        return [self.primary] + self.fallbacks

    def _with_fallback(self, call: Callable[[LLMClient], T]) -> T:
        clients = self.clients()
        for index, client in enumerate(clients):
            try:
                return self.retry(client.model, lambda: call(client))
            except (LLMTransientError, LLMQuotaError) as exc:
                if index == len(clients) - 1:
                    raise
                log.warning("%s no disponible (%s). Se usa el modelo de respaldo %s.",
                            _label(client), _short(exc), _label(clients[index + 1]))
        raise AssertionError("unreachable")

    def retry(self, label: str, call: Callable[[], T]) -> T:
        """Retry temporary failures with a growing wait, and short rate limits after the wait the
        provider asked for. A daily quota (long or unknown wait) is not retried.

        Each kind has its own budget: waiting out a per-minute limit is normal in a long run
        (an agent conversation sends thousands of tokens), and must not use up the retries
        meant for a busy model."""
        busy_retries = limit_waits = 0
        while True:
            try:
                return call()
            except LLMQuotaError as exc:
                if exc.retry_after is None or exc.retry_after > self.policy.max_quota_wait:
                    raise  # a daily quota: switch models instead of waiting
                if limit_waits == self.policy.rate_limit_waits:
                    raise
                limit_waits += 1
                wait = exc.retry_after + 1  # a per-minute limit: wait what the provider asked
                log.warning("%s: límite por minuto. Espera %d de %d: %.0f s.",
                            label, limit_waits, self.policy.rate_limit_waits, wait)
            except LLMTransientError as exc:
                if busy_retries == self.policy.attempts - 1:
                    raise
                busy_retries += 1
                wait = self.policy.delay(busy_retries)
                log.warning("%s: %s. Reintento %d de %d en %.0f s.",
                            label, _short(exc), busy_retries, self.policy.attempts - 1, wait)
            self._sleep(wait)


class ResilientToolSession(ToolSession):
    """A tool conversation that survives temporary failures.

    The fallback model can only take over on the first message: after that the history
    belongs to one model (Gemini, for example, signs its own reasoning), so later failures
    are retried with the same model.
    """

    def __init__(self, owner: ResilientClient, system: str, tools: list[ToolSpec], force_tool: bool):
        self._owner = owner
        self._args = {"system": system, "tools": tools, "force_tool": force_tool}
        self._session: ToolSession | None = None
        self._model: str | None = None

    def send_user(self, text: str) -> ToolTurn:
        if self._session is not None:
            return self._owner.retry(self._model, lambda: self._session.send_user(text))

        def first_turn(client: LLMClient) -> ToolTurn:
            session = client.start_tool_session(**self._args)
            turn = session.send_user(text)
            self._session, self._model = session, client.model  # this model owns the conversation now
            return turn

        return self._owner._with_fallback(first_turn)

    def send_tool_results(self, results: list[ToolResult]) -> ToolTurn:
        if self._session is None:
            raise RuntimeError("send_user must come first")
        return self._owner.retry(self._model, lambda: self._session.send_tool_results(results))


def _label(client: LLMClient) -> str:
    return f"{client.model} ({client.provider})"


def _short(exc: Exception) -> str:
    text = str(exc)
    return text if len(text) <= 120 else text[:117] + "..."
