"""Koti's HTTP API (stage 6): the door Odoo knocks on. It is not a web page.

It only checks the notice, stores a job and answers at once (202). The slow work, reading
PDFs and running the agent, happens in the worker (app.worker), so Odoo never waits for the AI.

Run with:  python -m app.cli serve
"""

import hashlib
import json
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from app import jobs
from app.catalog import CATALOG, KEY_LABELS
from app.companies import CompanyError, company_settings, get_company, working_for
from app.onboarding import OnboardingError, RegisterRequest, disconnect, register
from app.db import SessionLocal
from app.webhooks import COMPANY_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER, verify


class AttachmentCreated(BaseModel):
    """A PDF was attached to an RFQ: extract it."""

    event: Literal["attachment.created"]
    db: str
    attachment_id: int
    order_id: int
    checksum: str


class StatusRequested(BaseModel):
    """The "Probar conexión" button: answered at once, no job."""

    event: Literal["company.status"]
    db: str


class DisconnectRequested(BaseModel):
    """The "Desconectar" button."""

    event: Literal["company.disconnect"]
    db: str


class AttachmentRef(BaseModel):
    id: int
    checksum: str


class CompareRequested(BaseModel):
    """The buyer pressed "Comparar con Koti" on one of the alternative RFQs."""

    event: Literal["compare.requested"]
    db: str
    group_id: int  # the group of alternative RFQs (purchase.order.group)
    order_id: int  # the RFQ where the button was pressed
    attachments: list[AttachmentRef]  # every PDF attached to the group's RFQs at that moment
    requested_by: str | None = None


OdooEvent = TypeAdapter(Annotated[AttachmentCreated | CompareRequested | StatusRequested | DisconnectRequested,
                                   Field(discriminator="event")])

app = FastAPI(title="Koti", description="Comparador de cotizaciones con IA: avisos desde Odoo")


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/catalog")
def catalog() -> dict:
    """The models a company can choose from Odoo, and which keys each one needs."""
    return {"models": [m.public() for m in CATALOG], "key_labels": KEY_LABELS}


@app.post("/companies/register")
async def register_company(request: Request, body: RegisterRequest) -> dict:
    """Self-service connection from Odoo: no approval, protected by proof of control + BYOK."""
    address = request.client.host if request.client else "?"
    try:
        result = await run_in_threadpool(register, body, address)
    except OnboardingError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"company": result.slug, "webhook_secret": result.webhook_secret, "reconnected": result.reconnected,
            "message": f"{result.name} quedó conectada a Koti. Estamos leyendo tu historial de compras."}


def company_status(company) -> dict:
    """What "Probar conexión" shows: Koti can reach this Odoo, and what the company has spent."""
    from datetime import date

    from sqlalchemy import func, select

    from app.config import get_settings
    from app.db import Job, LlmCall
    from app.odoo_client import OdooClient

    with working_for(company):
        try:
            OdooClient.from_settings(get_settings()).call("purchase.order", "koti_identity")
            odoo_ok = True
        except Exception:  # noqa: BLE001 - any failure means Koti cannot reach this Odoo
            odoo_ok = False
        with SessionLocal() as session:
            month = date.today().replace(day=1)
            cost = session.scalar(select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.created_at >= month))
            calls = session.scalar(select(func.count()).select_from(LlmCall).where(LlmCall.created_at >= month))
            last_sync = session.scalars(select(Job).where(Job.company_id == company.id, Job.kind == "sync")
                                        .order_by(Job.id.desc()).limit(1)).first()
    return {"company": company.slug, "model": f"{company.llm_provider}/{company.llm_model}",
            "odoo_reachable": odoo_ok, "month_calls": calls, "month_cost_usd": float(cost),
            "last_sync": {"status": last_sync.status, "at": last_sync.updated_at.isoformat(),
                          "result": last_sync.result, "error": last_sync.error} if last_sync else None}


def job_for(event: AttachmentCreated | CompareRequested) -> tuple[str, str, dict]:
    """(kind, idempotency key, payload) for an event."""
    payload = event.model_dump()
    if isinstance(event, AttachmentCreated):
        return "extract", jobs.extract_key(event.db, event.attachment_id, event.checksum), payload
    # Same group and the same PDFs = the same comparison: a double click, or a click with
    # nothing new attached, gets the job that already exists instead of a second AI run.
    pdfs = json.dumps(sorted((a.id, a.checksum) for a in event.attachments))
    digest = hashlib.sha256(pdfs.encode()).hexdigest()[:16]
    return "compare", f"compare:{event.db}:{event.group_id}:{digest}", payload


@app.post("/webhooks/odoo", status_code=202)
async def odoo_webhook(request: Request, response: Response) -> dict:
    slug = request.headers.get(COMPANY_HEADER)
    try:
        company = await run_in_threadpool(get_company, slug) if slug else None
    except CompanyError:
        company = None
    # Same answer for "no such company" and "bad signature": the API does not tell an
    # outsider which company names exist.
    settings = company_settings(company) if company else None
    if not settings or not settings.koti_webhook_secret:
        raise HTTPException(401, "empresa desconocida o firma inválida")

    body = await request.body()  # the raw bytes: the signature covers exactly what was sent
    problem = verify(settings.koti_webhook_secret, request.headers.get(TIMESTAMP_HEADER),
                     request.headers.get(SIGNATURE_HEADER), body)
    if problem:
        raise HTTPException(401, problem)

    try:
        event = OdooEvent.validate_json(body)
    except ValidationError as exc:
        raise HTTPException(422, f"aviso con formato inválido: {exc.errors()[:2]}") from exc
    if event.db != settings.odoo_db:
        # Signed by this company, but about another Odoo database: never mix them.
        raise HTTPException(403, f"la base de datos {event.db!r} no es la de esta empresa")

    if isinstance(event, StatusRequested):
        return await run_in_threadpool(company_status, company)
    if isinstance(event, DisconnectRequested):
        await run_in_threadpool(disconnect, company.id)
        return {"disconnected": True}

    kind, key, payload = job_for(event)

    def store():
        with SessionLocal() as session:
            job, created = jobs.enqueue(session, kind, key, payload, company_id=company.id)
            return job.id, job.status, created

    job_id, status, created = await run_in_threadpool(store)
    if not created:
        response.status_code = 200  # already known: nothing new to do
    return {"job_id": job_id, "status": status, "duplicate": not created}
