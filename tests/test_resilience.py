"""Tests for app/llm/resilience.py with fake models: no network, no quota, no real waiting.

Run: .venv\\Scripts\\python -m pytest
"""

import pytest
from pydantic import BaseModel

from app.llm.base import (
    LLMClient, LLMError, LLMQuotaError, LLMResponse, LLMTransientError, ToolSession, ToolTurn,
)
from app.llm.resilience import ResilientClient, RetryPolicy


class Answer(BaseModel):
    text: str


class FakeClient(LLMClient):
    """A model that fails with the given errors, in order, and then answers."""

    provider = "fake"
    embedding_model = "fake-embedding"
    embedding_dimensions = 3

    def __init__(self, model: str, failures: list[Exception] | None = None):
        self.model = model
        self.failures = list(failures or [])
        self.calls = 0

    def _maybe_fail(self):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)

    def generate_json(self, *, system, prompt, schema):
        self._maybe_fail()
        return LLMResponse({"text": "ok"}, '{"text": "ok"}', self.provider, self.model, 10, 5, 0)

    def embed(self, texts, kind):
        self._maybe_fail()
        return [[0.0, 0.0, 1.0] for _ in texts]

    def start_tool_session(self, *, system, tools, force_tool):
        return FakeSession(self)


class FakeSession(ToolSession):
    def __init__(self, client: FakeClient):
        self.client = client

    def _turn(self):
        self.client._maybe_fail()
        return ToolTurn([], None, 10, 5, 0, self.client.model)

    def send_user(self, text):
        return self._turn()

    def send_tool_results(self, results):
        return self._turn()


def busy():
    return LLMTransientError("503 UNAVAILABLE")


def resilient(primary, fallback=None):
    waits = []
    client = ResilientClient(primary, fallback, RetryPolicy(attempts=3, base_delay=2), sleep=waits.append)
    return client, waits


def ask(client):
    return client.generate_json(system="s", prompt="p", schema=Answer)


def test_busy_model_is_retried_with_growing_waits():
    primary = FakeClient("main", [busy(), busy()])
    client, waits = resilient(primary)
    assert ask(client).model == "main"
    assert primary.calls == 3
    assert waits == [2, 4]


def test_switches_to_fallback_when_main_stays_busy():
    primary, backup = FakeClient("main", [busy()] * 3), FakeClient("backup")
    client, waits = resilient(primary, backup)
    response = ask(client)
    assert response.model == "backup"  # the cost will use the backup's price
    assert primary.calls == 3 and backup.calls == 1


def test_quota_goes_straight_to_fallback_without_waiting():
    primary, backup = FakeClient("main", [LLMQuotaError("429")]), FakeClient("backup")
    client, waits = resilient(primary, backup)
    assert ask(client).model == "backup"
    assert primary.calls == 1 and waits == []


def test_permanent_errors_are_not_retried():
    primary, backup = FakeClient("main", [LLMError("401 invalid key")]), FakeClient("backup")
    client, _ = resilient(primary, backup)
    with pytest.raises(LLMError, match="401"):
        ask(client)
    assert primary.calls == 1 and backup.calls == 0


def test_error_when_every_model_fails():
    client, _ = resilient(FakeClient("main", [busy()] * 3), FakeClient("backup", [busy()] * 3))
    with pytest.raises(LLMTransientError):
        ask(client)


def test_embeddings_never_switch_model():
    primary, backup = FakeClient("main", [busy()] * 3), FakeClient("backup")
    client, _ = resilient(primary, backup)
    with pytest.raises(LLMTransientError):
        client.embed(["hola"], kind="query")
    assert backup.calls == 0  # its vectors would not be comparable with the stored ones


def test_tool_session_can_switch_model_only_on_the_first_message():
    primary, backup = FakeClient("main", [busy()] * 3), FakeClient("backup")
    client, _ = resilient(primary, backup)
    session = client.start_tool_session(system="s", tools=[], force_tool=True)
    assert session.send_user("hola").model == "backup"

    backup.failures = [busy()] * 3  # the conversation now belongs to the backup model
    with pytest.raises(LLMTransientError):
        session.send_tool_results([])
    assert primary.calls == 3  # the main model was not tried again mid-conversation


def test_tool_session_retries_later_messages_with_the_same_model():
    primary = FakeClient("main")
    client, waits = resilient(primary)
    session = client.start_tool_session(system="s", tools=[], force_tool=True)
    session.send_user("hola")
    primary.failures = [busy()]
    assert session.send_tool_results([]).model == "main"
    assert waits == [2]


def test_retry_after_is_read_from_provider_messages():
    from app.llm.base import parse_retry_after

    assert parse_retry_after("Rate limit reached ... Please try again in 7.38s.") == 7.38
    assert parse_retry_after("Please try again in 1m2.5s") == 62.5
    assert parse_retry_after("Please retry in 13h23m1.308784803s.") == 13 * 3600 + 23 * 60 + 1.308784803
    assert parse_retry_after("429 RESOURCE_EXHAUSTED") is None


def test_per_minute_limit_waits_what_the_provider_asked_and_retries_the_same_model():
    primary, backup = FakeClient("main", [LLMQuotaError("TPM limit. Please try again in 7.5s")]), FakeClient("backup")
    client, waits = resilient(primary, backup)
    assert ask(client).model == "main"
    assert waits == [8.5] and backup.calls == 0


def test_daily_quota_switches_models_without_waiting():
    primary = FakeClient("main", [LLMQuotaError("Quota exceeded. Please retry in 13h23m1s.")])
    backup = FakeClient("backup")
    client, waits = resilient(primary, backup)
    assert ask(client).model == "backup" and waits == []


def test_rate_limit_waits_do_not_use_up_the_busy_retries():
    limit = LLMQuotaError("Please try again in 5s")
    primary = FakeClient("main", [limit, busy(), limit, limit, busy(), limit])
    client, waits = resilient(primary)
    assert ask(client).model == "main"
    assert waits == [6, 2, 6, 6, 4, 6]  # 4 waits for the limit, 2 growing retries for 503


def test_embeddings_can_come_from_another_provider():
    # Stage 5: a company whose chat runs on Groq still gets Gemini embeddings
    chat, embedder = FakeEmbedClient("groq"), FakeEmbedClient("gemini")
    client = ResilientClient(chat, embedder=embedder)
    assert client.embed(["hola"], "document") == [[1.0]]
    assert embedder.calls == 1 and chat.calls == 0
    assert client.embedding_model == "gemini-embed"


class FakeEmbedClient:
    def __init__(self, provider):
        self.provider, self.model, self.calls = provider, f"{provider}-chat", 0
        self.embedding_model, self.embedding_dimensions = f"{provider}-embed", 1

    def embed(self, texts, kind):
        self.calls += 1
        return [[1.0] for _ in texts]
