"""The worker (stage 6): takes jobs from the queue one by one and does the slow part.

Run with:  python -m app.cli worker          (keeps running)
           python -m app.cli worker --once   (does what is queued and stops)

Errors:
- the AI or Odoo is down: the job is retried later (up to jobs.MAX_ATTEMPTS);
- the PDF has no text or what it refers to was deleted: it fails for good at once;
- when a job fails for good, the buyer is told in Odoo.
"""

import logging
import time

import httpx
from pydantic import ValidationError
from sqlalchemy import select

from app import jobs
from app.companies import get_company, working_for
from app.config import get_settings
from app.db import Job, SessionLocal, init_db
from app.llm import LLMError, get_llm_client
from app.llm.usage import usage_scope
from app.odoo_client import OdooClient, OdooError
from app.odoo_flow import Deferred, Gone, handle_compare, handle_extract, handle_sync, post_message
from app.pdf_reader import EmptyPdfTextError

log = logging.getLogger("koti.worker")

HANDLERS = {"extract": handle_extract, "compare": handle_compare, "sync": handle_sync}
TEMPORARY = (LLMError, OdooError, httpx.HTTPError)  # worth trying again later


def run_worker(once: bool = False, poll_seconds: float = 2.0) -> int:
    init_db()
    with SessionLocal() as session:
        if released := jobs.release_stale(session):
            log.warning("%d trabajo(s) abandonados volvieron a la cola", released)
    processed = 0
    while True:
        with SessionLocal() as session:
            job = jobs.claim_next(session)
            if job is None:
                if once and not _waiting(session):
                    return processed
                time.sleep(poll_seconds)
                continue
            process(session, job)
            processed += 1


def _waiting(session) -> bool:
    """True if a deferred job is still queued for later (--once waits for it)."""
    return session.scalars(select(Job.id).where(Job.status.in_(["queued", "running"])).limit(1)).first() is not None


def process(job_session, job: Job) -> None:
    """Do one job as its company: its Odoo, its AI provider, and only its rows (Row-Level Security)."""
    company = get_company(company_id=job.company_id)
    with working_for(company):
        settings = get_settings()
        llm, odoo = get_llm_client(settings), OdooClient.from_settings(settings)
        with SessionLocal() as session:
            _process(job_session, session, job, llm, odoo, company.slug)


def _process(job_session, session, job: Job, llm, odoo: OdooClient, slug: str) -> None:
    label = f"{slug}: {job.kind} #{job.id}"
    reference = {"extract": f"adjunto {job.payload.get('attachment_id')}", "compare": f"grupo {job.payload.get('group_id')}",
                 "sync": "historial"}[job.kind]
    try:
        with usage_scope({"extract": "extraccion", "compare": "comparacion", "sync": "sincronizacion"}[job.kind], reference):
            result = HANDLERS[job.kind](session, odoo, llm, job.payload)
    except Deferred as exc:
        print(f"{label}: en espera ({exc})", flush=True)
        jobs.defer(job_session, job, exc.seconds, str(exc))
        return
    except (Gone, EmptyPdfTextError, ValidationError) as exc:
        _failed(job_session, job, odoo, _reason(exc), retry=False)
        return
    except TEMPORARY as exc:
        _failed(job_session, job, odoo, str(exc), retry=True)
        return
    except Exception as exc:  # a bug: keep the worker alive, keep the job for a person to look at
        log.exception("error inesperado en %s", label)
        _failed(job_session, job, odoo, f"error inesperado: {exc}", retry=False)
        return
    jobs.finish(job_session, job, result)
    print(f"{label}: listo {result}", flush=True)


def _reason(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "la IA devolvió datos que no cumplen el esquema"
    return str(exc)


def _failed(session, job: Job, odoo: OdooClient, error: str, retry: bool) -> None:
    again = jobs.fail(session, job, error, retry)
    print(f"{job.kind} #{job.id}: {'se reintentará' if again else 'FALLÓ'} ({error})", flush=True)
    if again:
        return
    try:  # tell the buyer; if Odoo is what failed, this fails too and the job keeps the error
        if job.kind == "extract" and job.payload.get("order_id"):
            post_message(odoo, job.payload["order_id"], "Koti no pudo leer el PDF", [error])
        elif job.kind == "compare":
            odoo.call("purchase.order", "koti_set_result", ids=[job.payload["order_id"]], state="error",
                      title=f"Koti no pudo comparar: {error}", lines=[], recommended_order_id=False)
    except TEMPORARY as exc:
        log.warning("no se pudo avisar a Odoo del error de %s #%d: %s", job.kind, job.id, exc)
