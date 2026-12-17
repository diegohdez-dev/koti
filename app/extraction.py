"""The extraction pipeline: PDF -> text -> LLM -> validated Quote, with tokens and cost."""

from dataclasses import dataclass
from decimal import Decimal

from app.injection import scan_pdf
from app.llm import LLMClient, LLMResponse
from app.pdf_reader import extract_text
from app.pricing import estimate_cost_usd
from app.prompts import EXTRACTION_SYSTEM_PROMPT, build_extraction_prompt
from app.schemas import Quote

TOLERANCE = 0.02  # money rounding tolerance when checking sums


@dataclass
class ExtractionResult:
    quote: Quote
    llm: LLMResponse
    cost_usd: Decimal | None
    text_chars: int
    checks: list[str]  # arithmetic problems found after extraction, in Spanish
    security_findings: list[str]  # signs of prompt injection found by code, in Spanish


def extract_quote(pdf_bytes: bytes, llm: LLMClient, few_shot: bool = False) -> ExtractionResult:
    text = extract_text(pdf_bytes)
    security_findings = scan_pdf(pdf_bytes)  # by code, before the LLM reads anything
    response = llm.generate_json(
        system=EXTRACTION_SYSTEM_PROMPT,
        prompt=build_extraction_prompt(text, few_shot=few_shot),
        schema=Quote,
    )
    quote = Quote.model_validate(response.data)  # raises pydantic.ValidationError
    return ExtractionResult(
        quote=quote,
        llm=response,
        cost_usd=estimate_cost_usd(response.model, response.input_tokens, response.output_tokens),
        text_chars=len(text),
        checks=check_arithmetic(quote),
        security_findings=security_findings,
    )


def check_arithmetic(quote: Quote) -> list[str]:
    """Pydantic checks types; this checks that the numbers add up."""
    problems = []
    for item in quote.items:
        expected = item.quantity * item.unit_price
        if item.line_total is not None and abs(item.line_total - expected) > TOLERANCE:
            problems.append(
                f"'{item.description}': {item.quantity} x {item.unit_price} = {expected:.2f}, "
                f"pero el importe dice {item.line_total:.2f}"
            )

    items_sum = sum(i.line_total if i.line_total is not None else i.quantity * i.unit_price for i in quote.items)
    if quote.subtotal is not None and not quote.prices_include_tax and abs(quote.subtotal - items_sum) > TOLERANCE:
        problems.append(f"La suma de las líneas es {items_sum:.2f}, pero el subtotal dice {quote.subtotal:.2f}")

    if None not in (quote.subtotal, quote.tax_amount, quote.total):
        if abs(quote.subtotal + quote.tax_amount - quote.total) > TOLERANCE:
            problems.append(
                f"Subtotal + impuesto = {quote.subtotal + quote.tax_amount:.2f}, "
                f"pero el total dice {quote.total:.2f}"
            )
    return problems
