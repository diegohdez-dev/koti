"""Gemini adapter, using Google's official google-genai SDK."""

import json

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.llm import usage
from app.llm.base import (
    EmbeddingKind, LLMClient, LLMError, LLMQuotaError, LLMResponse, LLMTransientError,
    ToolCall, ToolResult, ToolSession, ToolSpec, ToolTurn,
)

EMBED_BATCH_SIZE = 50
REQUEST_TIMEOUT_MS = 90_000


def _llm_error(exc: Exception, what: str) -> LLMError:
    """Translate an SDK or network error into our own kinds, so retries can tell them apart."""
    if isinstance(exc, errors.APIError):
        message = f"{what}: {exc.code} {exc.status}: {exc.message}"
        if exc.code == 429:
            return LLMQuotaError(message)
        if exc.code in (500, 502, 503, 504):
            return LLMTransientError(message)
        return LLMError(message)  # 400, 401, 403...: waiting will not fix it
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return LLMTransientError(f"{what}: sin respuesta a tiempo o sin conexión ({type(exc).__name__})")
    return LLMError(f"{what}: {exc}")


class GeminiClient(LLMClient):
    provider = "gemini"

    def __init__(self, api_key: str, model: str, embedding_model: str, embedding_dimensions: int):
        self.model = model
        self.embedding_model = embedding_model
        self.embedding_dimensions = embedding_dimensions
        # A time limit per request, and no retries inside the SDK: our resilience layer
        # (app/llm/resilience.py) decides when to retry and when to switch models.
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(
            timeout=REQUEST_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1),
        ))

    def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        # gemini-embedding-2 does not accept task_type: the task goes as a text prefix.
        if kind == "query":
            texts = [f"task: question answering | query: {t}" for t in texts]
        else:
            texts = [f"title: none | text: {t}" for t in texts]

        vectors = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            batch = texts[start:start + EMBED_BATCH_SIZE]
            try:
                response = self._client.models.embed_content(
                    model=self.embedding_model,
                    # One Content per text. A plain list of strings would be merged
                    # into a single embedding by gemini-embedding-2.
                    contents=[types.Content(parts=[types.Part(text=t)]) for t in batch],
                    config=types.EmbedContentConfig(output_dimensionality=self.embedding_dimensions),
                )
            except Exception as exc:
                raise _llm_error(exc, f"Gemini ({self.embedding_model}) falló al generar embeddings") from exc
            if len(response.embeddings) != len(batch):
                raise LLMError(f"Se pidieron {len(batch)} embeddings y llegaron {len(response.embeddings)}")
            vectors += [e.values for e in response.embeddings]
            tokens = response.usage_metadata.prompt_token_count if response.usage_metadata else None
            usage.record("embedding", self.embedding_model, tokens or 0)
        return vectors

    def generate_json(self, *, system: str, prompt: str, schema: type[BaseModel]) -> LLMResponse:
        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_json_schema=schema.model_json_schema(),
                ),
            )
        except Exception as exc:  # network, quota, invalid key...
            raise _llm_error(exc, f"Gemini ({self.model}) falló") from exc

        raw_text = response.text or ""
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise LLMError(f"Gemini no devolvió JSON válido: {raw_text[:200]!r}") from exc

        meta = response.usage_metadata
        thinking = meta.thoughts_token_count or 0
        output = (meta.candidates_token_count or 0) + thinking
        usage.record("json", self.model, meta.prompt_token_count or 0, output)
        return LLMResponse(
            data=data,
            raw_text=raw_text,
            provider=self.provider,
            model=self.model,
            input_tokens=meta.prompt_token_count or 0,
            output_tokens=output,
            thinking_tokens=thinking,
        )

    def start_tool_session(self, *, system: str, tools: list[ToolSpec], force_tool: bool) -> ToolSession:
        return GeminiToolSession(self._client, self.model, system, tools, force_tool)


class GeminiToolSession(ToolSession):
    def __init__(self, client: genai.Client, model: str, system: str, tools: list[ToolSpec], force_tool: bool):
        self._client = client
        self._model = model
        self._contents: list[types.Content] = []
        self._config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=[
                types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
                for t in tools
            ])],
            # ANY = the model must answer with a tool call; it finishes by calling the
            # tool that submits the final answer.
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                mode="ANY" if force_tool else "AUTO",
            )),
            # We run the tools ourselves, so the SDK must not try to call Python functions.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    # The new message joins the history only if the model answers, so a failed send can be
    # retried without repeating the message.

    def send_user(self, text: str) -> ToolTurn:
        return self._generate(types.Content(role="user", parts=[types.Part(text=text)]))

    def send_tool_results(self, results: list[ToolResult]) -> ToolTurn:
        parts = [
            types.Part(function_response=types.FunctionResponse(id=r.call.id, name=r.call.name, response=r.result))
            for r in results
        ]
        return self._generate(types.Content(role="user", parts=parts))

    def _generate(self, message: types.Content) -> ToolTurn:
        try:
            response = self._client.models.generate_content(
                model=self._model, contents=self._contents + [message], config=self._config,
            )
        except Exception as exc:
            raise _llm_error(exc, f"Gemini ({self._model}) falló") from exc
        if not response.candidates or response.candidates[0].content is None:
            raise LLMTransientError(f"Gemini ({self._model}) devolvió una respuesta vacía.")

        # Keep the model's turn exactly as it came (it carries the thought signatures).
        self._contents += [message, response.candidates[0].content]
        calls = [ToolCall(id=fc.id, name=fc.name, args=dict(fc.args or {})) for fc in (response.function_calls or [])]
        text = "".join(p.text for p in response.candidates[0].content.parts or [] if p.text and not p.thought) or None
        meta = response.usage_metadata
        thinking = meta.thoughts_token_count or 0
        output = (meta.candidates_token_count or 0) + thinking
        usage.record("agente", self._model, meta.prompt_token_count or 0, output)
        return ToolTurn(
            calls=calls,
            text=text,
            input_tokens=meta.prompt_token_count or 0,
            output_tokens=output,
            thinking_tokens=thinking,
            model=self._model,
        )
