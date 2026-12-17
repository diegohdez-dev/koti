"""Groq adapter: a second provider, used as the last fallback when Gemini is down.

Groq's API follows OpenAI's chat completions format, so plain httpx is enough: no SDK.
Two limits shape this adapter:
- Groq has no embedding models. Embeddings always come from the primary client (Gemini):
  vectors from another model could not be compared with the ones already stored.
- Strict JSON schema mode needs every field listed as required and no extra fields,
  so the Pydantic schema is adapted before it is sent (strict_schema).
"""

import json
from copy import deepcopy

import httpx
from pydantic import BaseModel

from app.llm import usage
from app.llm.base import (
    EmbeddingKind, LLMClient, LLMError, LLMQuotaError, LLMResponse, LLMTransientError,
    ToolCall, ToolResult, ToolSession, ToolSpec, ToolTurn,
)

BASE_URL = "https://api.groq.com/openai/v1"
REQUEST_TIMEOUT_S = 90.0
# 498 = Groq's "capacity exceeded" for its flex tier: temporary, like a 503.
TRANSIENT_STATUS = {498, 500, 502, 503, 504}
UNSUPPORTED_KEYWORDS = {"default", "format", "title"}


def strict_schema(schema: dict) -> dict:
    """Adapt a Pydantic JSON schema to strict mode: no $refs, every property required,
    no additional properties, and no keywords strict mode rejects. Pydantic still
    validates the answer afterwards (dates, for example), so nothing is lost."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(deepcopy(defs[node["$ref"].split("/")[-1]]))
        out = {k: walk(v) for k, v in node.items() if k not in UNSUPPORTED_KEYWORDS and k != "$defs"}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(schema)


def _error_from_response(response: httpx.Response, what: str) -> LLMError:
    try:
        detail = response.json().get("error", {}).get("message", "")
    except ValueError:
        detail = response.text[:200]
    message = f"{what}: {response.status_code}: {detail}"
    if response.status_code == 429:
        header = response.headers.get("retry-after")
        return LLMQuotaError(message, float(header) if header and header.replace(".", "", 1).isdigit() else None)
    if response.status_code in TRANSIENT_STATUS:
        return LLMTransientError(message)
    return LLMError(message)  # 400, 401, 403...: waiting will not fix it


class _Api:
    """One POST to /chat/completions, with our error kinds."""

    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=BASE_URL, timeout=REQUEST_TIMEOUT_S, transport=transport,
                                  headers={"Authorization": f"Bearer {api_key}"})

    def chat(self, body: dict, what: str) -> dict:
        try:
            response = self._http.post("/chat/completions", json=body)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise LLMTransientError(f"{what}: sin respuesta a tiempo o sin conexión ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise _error_from_response(response, what)
        data = response.json()
        if not data.get("choices"):
            raise LLMTransientError(f"{what}: respuesta vacía.")
        return data


def _tokens(data: dict) -> tuple[int, int, int]:
    """(input, output, reasoning). Reasoning tokens are already inside completion_tokens."""
    u = data.get("usage") or {}
    reasoning = (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    return u.get("prompt_tokens", 0), u.get("completion_tokens", 0), reasoning


class GroqClient(LLMClient):
    provider = "groq"

    def __init__(self, api_key: str, model: str, transport: httpx.BaseTransport | None = None):
        self.model = model
        self.embedding_model = "none"  # Groq offers no embeddings
        self.embedding_dimensions = 0
        self._api = _Api(api_key, transport)

    def generate_json(self, *, system: str, prompt: str, schema: type[BaseModel]) -> LLMResponse:
        data = self._api.chat({
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "strict": True, "schema": strict_schema(schema.model_json_schema()),
            }},
        }, f"Groq ({self.model}) falló")
        raw_text = data["choices"][0]["message"].get("content") or ""
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise LLMError(f"Groq no devolvió JSON válido: {raw_text[:200]!r}") from exc
        input_tokens, output_tokens, reasoning = _tokens(data)
        usage.record("json", self.model, input_tokens, output_tokens)
        return LLMResponse(data=parsed, raw_text=raw_text, provider=self.provider, model=self.model,
                           input_tokens=input_tokens, output_tokens=output_tokens, thinking_tokens=reasoning)

    def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        raise LLMError("Groq no ofrece embeddings: se generan siempre con el proveedor principal.")

    def start_tool_session(self, *, system: str, tools: list[ToolSpec], force_tool: bool) -> ToolSession:
        return GroqToolSession(self._api, self.model, system, tools, force_tool)


class GroqToolSession(ToolSession):
    """A conversation with tools in OpenAI's format: the model answers with tool_calls,
    and each result goes back as a message with role "tool"."""

    def __init__(self, api: _Api, model: str, system: str, tools: list[ToolSpec], force_tool: bool):
        self._api = api
        self._model = model
        self._messages: list[dict] = [{"role": "system", "content": system}]
        self._tools = [{"type": "function", "function": {
            "name": t.name, "description": t.description, "parameters": t.parameters,
        }} for t in tools]
        self._tool_choice = "required" if force_tool else "auto"

    def send_user(self, text: str) -> ToolTurn:
        return self._send([{"role": "user", "content": text}])

    def send_tool_results(self, results: list[ToolResult]) -> ToolTurn:
        return self._send([
            {"role": "tool", "tool_call_id": r.call.id, "content": json.dumps(r.result, ensure_ascii=False, default=str)}
            for r in results
        ])

    def _send(self, new_messages: list[dict]) -> ToolTurn:
        data = self._api.chat({
            "model": self._model, "messages": self._messages + new_messages,
            "tools": self._tools, "tool_choice": self._tool_choice,
        }, f"Groq ({self._model}) falló")
        message = data["choices"][0]["message"]
        try:
            calls = [ToolCall(id=c["id"], name=c["function"]["name"],
                              args=json.loads(c["function"].get("arguments") or "{}"))
                     for c in message.get("tool_calls") or []]
        except json.JSONDecodeError as exc:
            raise LLMTransientError(f"Groq ({self._model}) pidió una herramienta con argumentos que no son JSON.") from exc

        # Like the Gemini session: the new messages join the history only after a good
        # answer, so a failed send can be retried without repeating them.
        assistant = {"role": "assistant", "content": message.get("content")}
        if message.get("tool_calls"):
            assistant["tool_calls"] = message["tool_calls"]
        self._messages += new_messages + [assistant]

        input_tokens, output_tokens, reasoning = _tokens(data)
        usage.record("agente", self._model, input_tokens, output_tokens)
        return ToolTurn(calls=calls, text=message.get("content") or None, input_tokens=input_tokens,
                        output_tokens=output_tokens, thinking_tokens=reasoning, model=self._model)
