"""Groq adapter against a fake server (httpx.MockTransport): no network, no API key."""

import json

import httpx
import pytest

from app.agent import Recommendation
from app.llm import LLMError, LLMQuotaError, LLMTransientError, ToolCall, ToolResult, ToolSpec, usage
from app.llm.groq import GroqClient, strict_schema
from app.llm.resilience import ResilientClient, RetryPolicy
from app.rag import RagAnswer
from app.schemas import Quote


def fake_server(*answers):
    """Answer each request with the next (status, body); keep what was sent."""
    sent, queue = [], list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        status, body = queue.pop(0)
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, json=body)

    return sent, httpx.MockTransport(handler)


def completion(content=None, tool_calls=None, prompt=100, completion_tokens=40, reasoning=10):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion_tokens,
                      "completion_tokens_details": {"reasoning_tokens": reasoning}}}


def objects(node):
    if isinstance(node, dict):
        if node.get("type") == "object":
            yield node
        for v in node.values():
            yield from objects(v)
    elif isinstance(node, list):
        for v in node:
            yield from objects(v)


@pytest.mark.parametrize("model", [Quote, RagAnswer, Recommendation])
def test_strict_schema_requires_every_field_and_forbids_extras(model):
    schema = strict_schema(model.model_json_schema())
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema
    assert '"format"' not in json.dumps(schema)  # quote_date: Pydantic validates it afterwards
    for obj in objects(schema):
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


def test_generate_json_sends_a_strict_schema_and_records_usage():
    answer = {"answer": "Cumple a tiempo.", "cited_orders": ["P00007"], "enough_data": True}
    sent, transport = fake_server((200, completion(json.dumps(answer))))
    calls = []
    usage.set_recorder(calls.append)
    try:
        response = GroqClient("test-key", "openai/gpt-oss-120b", transport).generate_json(
            system="s", prompt="p", schema=RagAnswer)
    finally:
        usage.set_recorder(None)
    assert response.data == answer and response.provider == "groq"
    assert (response.input_tokens, response.output_tokens, response.thinking_tokens) == (100, 40, 10)
    assert sent[0]["response_format"]["json_schema"]["strict"] is True
    assert [(c.kind, c.model) for c in calls] == [("json", "openai/gpt-oss-120b")]


@pytest.mark.parametrize("status, kind", [(429, LLMQuotaError), (503, LLMTransientError),
                                          (498, LLMTransientError), (401, LLMError)])
def test_http_errors_become_our_error_kinds(status, kind):
    _, transport = fake_server((status, {"error": {"message": "nope"}}))
    with pytest.raises(kind) as info:
        GroqClient("k", "m", transport).generate_json(system="s", prompt="p", schema=RagAnswer)
    assert type(info.value) is kind


def test_timeout_is_temporary():
    _, transport = fake_server((0, httpx.ReadTimeout("slow")))
    with pytest.raises(LLMTransientError):
        GroqClient("k", "m", transport).generate_json(system="s", prompt="p", schema=RagAnswer)


def test_groq_has_no_embeddings():
    with pytest.raises(LLMError):
        GroqClient("k", "m").embed(["x"], "document")


def test_tool_conversation_in_openai_format():
    tool_call = {"id": "call_1", "type": "function",
                 "function": {"name": "get_exchange_rate", "arguments": '{"currency": "MXN"}'}}
    sent, transport = fake_server((200, completion(tool_calls=[tool_call])),
                                  (200, completion(content="listo")))
    spec = ToolSpec("get_exchange_rate", "Tipo de cambio", {"type": "object", "properties": {"currency": {"type": "string"}}})
    session = GroqClient("k", "m", transport).start_tool_session(system="sys", tools=[spec], force_tool=True)

    turn = session.send_user("Compara")
    assert turn.calls == [ToolCall("call_1", "get_exchange_rate", {"currency": "MXN"})]
    assert sent[0]["tool_choice"] == "required"

    session.send_tool_results([ToolResult(turn.calls[0], {"rate": 18.0})])
    history = sent[1]["messages"]
    assert [m["role"] for m in history] == ["system", "user", "assistant", "tool"]
    assert history[2]["tool_calls"] == [tool_call]
    assert history[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"rate": 18.0}'}


def test_a_failed_send_does_not_enter_the_history():
    sent, transport = fake_server((503, {}), (200, completion(content="ok")))
    session = GroqClient("k", "m", transport).start_tool_session(system="sys", tools=[], force_tool=False)
    with pytest.raises(LLMTransientError):
        session.send_user("hola")
    session.send_user("hola")
    assert [m["role"] for m in sent[1]["messages"]] == ["system", "user"]  # "hola" only once


class Down:
    """A client that always fails with the given error."""

    def __init__(self, name, error):
        self.provider, self.model, self.error = "gemini", name, error
        self.embedding_model, self.embedding_dimensions = "gemini-embedding-2", 768

    def generate_json(self, **_):
        raise self.error


def test_whole_provider_down_falls_through_to_groq():
    _, transport = fake_server((200, completion(json.dumps({"answer": "a", "cited_orders": [], "enough_data": True}))))
    chain = ResilientClient(Down("gemini-3.8-flash", LLMTransientError("503")),
                            [Down("gemini-3.6-flash", LLMQuotaError("429")), GroqClient("k", "openai/gpt-oss-120b", transport)],
                            RetryPolicy(attempts=2), sleep=lambda _s: None)
    response = chain.generate_json(system="s", prompt="p", schema=RagAnswer)
    assert response.provider == "groq" and response.model == "openai/gpt-oss-120b"
    assert chain.embedding_model == "gemini-embedding-2"  # embeddings stay with the main provider
