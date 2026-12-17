"""Cost recording: every AI call is labeled with its operation and priced with its model."""

from decimal import Decimal
from types import SimpleNamespace

from app.llm import usage
from app.llm.gemini import GeminiClient


def collect():
    calls = []
    usage.set_recorder(calls.append)
    return calls


def test_calls_are_labeled_with_the_current_scope():
    calls = collect()
    try:
        usage.record("json", "gemini-3.8-flash", 1000, 2000)  # outside any scope
        with usage.usage_scope("comparacion", "SC-2026-014") as first:
            usage.record("agente", "gemini-3.8-flash", 1_000_000, 0)
        with usage.usage_scope("comparacion", "SC-2026-014") as second:
            usage.record("agente", "gemini-3.8-flash", 0, 0)
    finally:
        usage.set_recorder(None)
    assert calls[0].scope.operation == "sin etiqueta"
    assert calls[1].scope.reference == "SC-2026-014" and calls[1].cost_usd == Decimal("0.75")
    assert first.scope_id != second.scope_id  # two runs of the same request are told apart


def test_embeddings_are_priced_on_input_only():
    calls = collect()
    try:
        usage.record("embedding", "gemini-embedding-2", 1_000_000)
        usage.record("json", "modelo-sin-precio", 10, 10)
    finally:
        usage.set_recorder(None)
    assert calls[0].cost_usd == Decimal("0.20")
    assert calls[1].cost_usd is None


def test_a_failing_recorder_never_breaks_the_real_work():
    def broken(_call):
        raise RuntimeError("database down")
    usage.set_recorder(broken)
    try:
        usage.record("json", "gemini-3.8-flash", 1, 1)  # must not raise
    finally:
        usage.set_recorder(None)


def test_gemini_adapter_records_embedding_tokens():
    response = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1]), SimpleNamespace(values=[0.2])],
                               usage_metadata=SimpleNamespace(prompt_token_count=30))
    client = GeminiClient.__new__(GeminiClient)  # no API key, no network
    client.embedding_model, client.embedding_dimensions = "gemini-embedding-2", 768
    client._client = SimpleNamespace(models=SimpleNamespace(embed_content=lambda **_: response))
    calls = collect()
    try:
        with usage.usage_scope("sync"):
            vectors = client.embed(["Hex bolt", "Nitrile gloves"], "document")
    finally:
        usage.set_recorder(None)
    assert vectors == [[0.1], [0.2]]
    assert [(c.kind, c.input_tokens, c.scope.operation) for c in calls] == [("embedding", 30, "sync")]
