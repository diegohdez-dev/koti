"""The provider-independent interface every LLM adapter implements."""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

EmbeddingKind = Literal["document", "query"]


@dataclass
class LLMResponse:
    data: dict
    raw_text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int  # everything billed as output, thinking included
    thinking_tokens: int


class LLMError(RuntimeError):
    """The provider failed or returned something that is not valid JSON."""


class LLMTransientError(LLMError):
    """The model is busy (503), timed out (504) or had a server error: trying again later may work."""


class LLMQuotaError(LLMError):
    """The quota or rate limit of this model is used up (429).

    One status code, two situations:
    - a per-minute limit: the provider says "try again in 7s", and waiting fixes it;
    - a daily quota: "retry in 13h". Waiting does not help, but another model has its own quota.
    retry_after holds the seconds the provider asked for, when it says so.
    """

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after if retry_after is not None else parse_retry_after(message)


def parse_retry_after(text: str) -> float | None:
    """Seconds in 'try again in 1m2.5s', 'retry in 13h23m1.3s' or 'retry in 40s'; None if absent."""
    match = re.search(r"(?:try again|retry) in ((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", text, re.IGNORECASE)
    if not match or not match.group(1):
        return None
    parts = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", match.group(1))
    hours, minutes, seconds = (float(g) if g else 0.0 for g in parts.groups())
    return hours * 3600 + minutes * 60 + seconds


# --- Tool calling (stage 3) ---------------------------------------------------------
# The model never runs a tool: it answers "call this tool with these arguments", our code
# runs it and sends the result back. These neutral types keep the rest of the app
# independent of how each provider encodes that conversation.


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON Schema of the arguments


@dataclass
class ToolCall:
    id: str | None
    name: str
    args: dict


@dataclass
class ToolResult:
    call: ToolCall
    result: dict


@dataclass
class ToolTurn:
    calls: list[ToolCall]
    text: str | None
    input_tokens: int
    output_tokens: int  # thinking included
    thinking_tokens: int
    model: str  # the model that answered (it can be the fallback model)


class ToolSession(ABC):
    """One conversation where the model may ask for tools.

    Each provider keeps the history in its own format inside the session (Gemini, for
    example, needs its 'thought signatures' sent back untouched).
    """

    @abstractmethod
    def send_user(self, text: str) -> ToolTurn:
        """Send a user message and return what the model wants to do next."""

    @abstractmethod
    def send_tool_results(self, results: list[ToolResult]) -> ToolTurn:
        """Send the results of the tools the model asked for."""


class LLMClient(ABC):
    provider: str
    model: str
    embedding_model: str
    embedding_dimensions: int

    @abstractmethod
    def generate_json(self, *, system: str, prompt: str, schema: type[BaseModel]) -> LLMResponse:
        """Ask the model for a JSON object that follows `schema`."""

    @abstractmethod
    def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        """Return one vector per text.

        `kind` says whether the texts are documents to store or a question to search with;
        each provider marks that difference in its own way.
        """

    def start_tool_session(self, *, system: str, tools: list[ToolSpec], force_tool: bool) -> ToolSession:
        """Start a conversation with tools. `force_tool` = the model must always call one.

        Optional: an adapter without tool support still works for stages 1 and 2.
        """
        raise LLMError(f"El proveedor {self.provider} todavía no soporta herramientas en esta app.")
