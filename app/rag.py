"""RAG: answer questions about vendors with the purchase history.

1. Embed the question.
2. pgvector returns the purchase orders whose text is closest in meaning.
3. SQL computes exact numbers for the vendors in those orders.
4. The LLM writes the answer using only that context, and cites the orders.
"""

from dataclasses import dataclass
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.db import PurchaseHistory, SessionLocal
from app.llm import LLMClient, LLMResponse
from app.pricing import estimate_cost_usd
from app.prompts import RAG_SYSTEM_PROMPT, build_rag_prompt
from app.vendors import describe_stats, vendor_stats

TOP_K = 6


class RagAnswer(BaseModel):
    answer: str = Field(description="Answer in Spanish, based only on the context.")
    cited_orders: list[str] = Field(description="Purchase order numbers (e.g. P00007) used for the answer.")
    enough_data: bool = Field(description="False if the context does not contain the information asked for.")


@dataclass
class RetrievedOrder:
    name: str
    vendor_name: str
    distance: float  # cosine distance: 0 = same meaning, 2 = opposite
    chunk_text: str


@dataclass
class AskResult:
    answer: RagAnswer
    retrieved: list[RetrievedOrder]
    vendor_facts: list[str]
    invented_citations: list[str]  # cited orders that were not in the context
    llm: LLMResponse
    cost_usd: Decimal | None


def retrieve(question: str, llm: LLMClient, k: int = TOP_K) -> list[RetrievedOrder]:
    [query_vector] = llm.embed([question], kind="query")
    distance = PurchaseHistory.embedding.cosine_distance(query_vector).label("distance")
    with SessionLocal() as session:
        rows = session.execute(
            select(PurchaseHistory.name, PurchaseHistory.vendor_name, PurchaseHistory.chunk_text, distance)
            .where(PurchaseHistory.embedding.is_not(None))
            .order_by(distance)
            .limit(k)
        ).all()
    return [RetrievedOrder(r.name, r.vendor_name, float(r.distance), r.chunk_text) for r in rows]


def ask(question: str, llm: LLMClient, k: int = TOP_K) -> AskResult:
    retrieved = retrieve(question, llm, k)

    # Exact numbers for every vendor that showed up in the retrieved orders.
    vendor_names = {r.vendor_name for r in retrieved}
    with SessionLocal() as session:
        facts = [describe_stats(s) for s in vendor_stats(session) if s.vendor_name in vendor_names]

    response = llm.generate_json(
        system=RAG_SYSTEM_PROMPT,
        prompt=build_rag_prompt(question, facts, [r.chunk_text for r in retrieved]),
        schema=RagAnswer,
    )
    answer = RagAnswer.model_validate(response.data)
    context_orders = {r.name for r in retrieved}
    return AskResult(
        answer=answer,
        retrieved=retrieved,
        vendor_facts=facts,
        invented_citations=[o for o in answer.cited_orders if o not in context_orders],
        llm=response,
        cost_usd=estimate_cost_usd(response.model, response.input_tokens, response.output_tokens),
    )
