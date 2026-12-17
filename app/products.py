"""Match the product lines of a quote ('Lámina acero 2mm') to Odoo products ('Steel sheet 2 mm').

Two steps, because embeddings alone are not enough:
1. Embeddings + pgvector find the 3 closest Odoo products (fast, cheap, works across languages).
2. The LLM confirms which candidate is the same product, or says none is. Measured on our data,
   'Lámina de aluminio 2 mm' is as close to 'Steel sheet 2 mm' (0.16) as a real match like
   'GUANTE NITRILO AZUL' to the gloves: a distance threshold cannot tell steel from aluminium.
"""

from dataclasses import dataclass

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.db import OdooProduct, SessionLocal
from app.llm import LLMClient, LLMResponse
from app.odoo_client import OdooClient
from app.prompts import PRODUCT_MATCH_SYSTEM_PROMPT, build_product_match_prompt

CANDIDATES = 3
# Beyond this distance a product is not even shown to the LLM as a candidate.
MAX_CANDIDATE_DISTANCE = 0.30


@dataclass
class SyncProductsReport:
    fetched: int = 0
    embedded: int = 0


def sync_products(odoo: OdooClient, llm: LLMClient) -> SyncProductsReport:
    """Copy purchasable products from Odoo and embed the ones whose text changed."""
    report = SyncProductsReport()
    products = odoo.search_read("product.product", [("purchase_ok", "=", True)],
                                ["name", "default_code", "uom_id"], order="id")
    report.fetched = len(products)
    seen = set()
    with SessionLocal() as session:
        for p in products:
            seen.add(p["id"])
            code = p["default_code"] or None
            chunk = f"{p['name']} ({code})" if code else p["name"]
            row = session.scalar(select(OdooProduct).where(OdooProduct.odoo_id == p["id"]))
            if row is None:
                row = OdooProduct(odoo_id=p["id"], chunk_text=chunk, name=p["name"])
                session.add(row)
            elif row.chunk_text != chunk:
                row.embedding = None
            row.name, row.default_code, row.chunk_text, row.active = p["name"], code, chunk, True
            row.uom_name = p["uom_id"][1] if p["uom_id"] else None
        # Products no longer purchasable in Odoo stay in the table but are never matched.
        for row in session.scalars(select(OdooProduct).where(OdooProduct.odoo_id.not_in(seen or {0}))):
            row.active = False
        session.flush()

        pending = list(session.scalars(select(OdooProduct).where(
            (OdooProduct.embedding.is_(None)) | (OdooProduct.embedding_model != llm.embedding_model)
        )))
        if pending:
            # Product names and quote lines are both short descriptions of a thing, so both
            # are embedded as "document": that separated real matches best in our tests.
            for row, vector in zip(pending, llm.embed([r.chunk_text for r in pending], kind="document")):
                row.embedding, row.embedding_model = vector, llm.embedding_model
            report.embedded = len(pending)
        session.commit()
    return report


@dataclass
class Candidate:
    odoo_id: int
    name: str
    distance: float


@dataclass
class ProductMatch:
    description: str
    odoo_id: int | None
    name: str | None
    distance: float | None
    reason: str
    candidates: list[Candidate]


class _MatchDecision(BaseModel):
    line: int = Field(description="Number of the quote line, as given.")
    product_id: int | None = Field(description="Id of the candidate that is the same product, or null if none is.")
    reason: str = Field(description="Very short reason in Spanish.")


class _MatchDecisions(BaseModel):
    decisions: list[_MatchDecision]


def match_products(descriptions: list[str], llm: LLMClient) -> tuple[dict[str, ProductMatch], LLMResponse | None]:
    """Return {description: ProductMatch} for each distinct description."""
    unique = list(dict.fromkeys(descriptions))
    if not unique:
        return {}, None

    vectors = llm.embed(unique, kind="document")
    candidates: list[list[Candidate]] = []
    with SessionLocal() as session:
        for vector in vectors:
            distance = OdooProduct.embedding.cosine_distance(vector).label("distance")
            rows = session.execute(
                select(OdooProduct.odoo_id, OdooProduct.name, distance)
                .where(OdooProduct.active, OdooProduct.embedding.is_not(None))
                .order_by(distance).limit(CANDIDATES)
            ).all()
            candidates.append([Candidate(r.odoo_id, r.name, float(r.distance)) for r in rows
                               if r.distance <= MAX_CANDIDATE_DISTANCE])

    response = llm.generate_json(
        system=PRODUCT_MATCH_SYSTEM_PROMPT,
        prompt=build_product_match_prompt([
            (i, desc, [(c.odoo_id, c.name) for c in cands]) for i, (desc, cands) in enumerate(zip(unique, candidates), 1)
        ]),
        schema=_MatchDecisions,
    )
    decisions = {d.line: d for d in _MatchDecisions.model_validate(response.data).decisions}

    matches = {}
    for i, (desc, cands) in enumerate(zip(unique, candidates), 1):
        decision = decisions.get(i)
        chosen = next((c for c in cands if decision and c.odoo_id == decision.product_id), None)
        if decision is None:
            reason = "El modelo no respondió por esta línea."
        elif decision.product_id is not None and chosen is None:
            reason = f"El modelo eligió un producto que no era candidato (id {decision.product_id}); se descarta."
        else:
            reason = decision.reason
        matches[desc] = ProductMatch(
            description=desc,
            odoo_id=chosen.odoo_id if chosen else None,
            name=chosen.name if chosen else None,
            distance=chosen.distance if chosen else None,
            reason=reason,
            candidates=cands,
        )
    return matches, response
