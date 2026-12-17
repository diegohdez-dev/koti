"""Record every call to the AI provider: what it was for, which model, tokens and cost.

The adapters (gemini.py) report each successful call here. What happens with it is up to
the application: the CLI stores it in the llm_calls table. Without a recorder (tests)
nothing is stored. Failed calls are not recorded: they report no tokens.

    with usage_scope("comparacion", "SC-2026-014"):
        run_comparison(...)   # every call inside is labeled with this operation and reference
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from app.pricing import estimate_cost_usd


@dataclass(frozen=True)
class Scope:
    operation: str  # extraccion, comparacion, sync, pregunta...
    reference: str | None  # the PDF or the purchase request
    scope_id: str  # one id per run: tells two comparisons of the same request apart


@dataclass(frozen=True)
class LLMCall:
    scope: Scope
    kind: str  # "json", "agente" or "embedding"
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None


_current: ContextVar[Scope] = ContextVar("llm_usage_scope", default=Scope("sin etiqueta", None, "-"))
_recorder: Callable[[LLMCall], None] | None = None


def set_recorder(recorder: Callable[[LLMCall], None] | None) -> None:
    global _recorder
    _recorder = recorder


@contextmanager
def usage_scope(operation: str, reference: str | None = None) -> Iterator[Scope]:
    scope = Scope(operation, reference, uuid4().hex[:12])
    token = _current.set(scope)
    try:
        yield scope
    finally:
        _current.reset(token)


def record(kind: str, model: str, input_tokens: int, output_tokens: int = 0) -> None:
    if _recorder is None:
        return
    call = LLMCall(_current.get(), kind, model, input_tokens, output_tokens,
                   estimate_cost_usd(model, input_tokens, output_tokens))
    try:
        _recorder(call)
    except Exception:  # bookkeeping must never break the real work
        pass
