"""Theoretical cost of an LLM call, using each model's paid-tier price.

On Gemini's free tier the real cost is zero; this tells us what the same call
would cost on the paid tier. Prices are USD per 1 million tokens (Standard tier,
output includes thinking tokens). Source: https://ai.google.dev/gemini-api/docs/pricing,
checked on 2026-12-11.
"""

from datetime import date
from decimal import Decimal

# model -> list of (valid from, input price, output price), oldest first
PRICES_PER_MILLION = {
    "gemini-3.8-flash": [
        (date.min, Decimal("0.75"), Decimal("3.75")),
        (date(2027, 1, 1), Decimal("1.50"), Decimal("7.50")),
    ],
    "gemini-3.6-flash": [
        (date.min, Decimal("0.75"), Decimal("3.75")),
        (date(2027, 1, 1), Decimal("1.50"), Decimal("7.50")),
    ],
    # Groq, Developer plan prices from console.groq.com/docs/models, read on 2026-12-14.
    "openai/gpt-oss-120b": [
        (date.min, Decimal("0.33"), Decimal("0.71")),
    ],
    "openai/gpt-oss-20b": [
        (date.min, Decimal("0.17"), Decimal("0.36")),
    ],
    # Embeddings are billed on input only. Price from aistudio.google.com/docs/pricing,
    # read on 2026-12-14 through a summary of the page: verify it on the live page.
    "gemini-embedding-2": [
        (date.min, Decimal("0.20"), Decimal("0")),
    ],
}

ONE_MILLION = Decimal(1_000_000)


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int, on: date | None = None) -> Decimal | None:
    """Return the cost in USD, or None if we don't know this model's price."""
    periods = PRICES_PER_MILLION.get(model)
    if not periods:
        return None
    on = on or date.today()
    _start, input_price, output_price = [p for p in periods if p[0] <= on][-1]
    return (input_tokens * input_price + output_tokens * output_price) / ONE_MILLION
