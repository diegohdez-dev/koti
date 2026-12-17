"""What the worker does for each job that came from Odoo (stage 6).

- extract: read the PDF attached to an RFQ, extract it and tell the buyer in the RFQ's chatter.
- compare: compare every quote of the group of alternative RFQs, run the agent, fill the
  recommended vendor's RFQ and show the recommendation on the group.

Messages in Odoo are written by the module koti_purchase (methods koti_post_message and
koti_set_result): it builds the HTML safely, this service only sends plain text.
"""

import base64
import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import jobs
from app.agent import CompareResult, run_comparison
from app.config import get_settings
from app.db import QuoteExtraction, find_by_sha256, save_extraction
from app.extraction import extract_quote
from app.llm import LLMClient
from app.odoo_client import OdooClient
from app.purchase_order import fill_rfq

NOTE_HEADER = "Koti (IA) llenó esta RFQ con la cotización del proveedor. Revisar antes de confirmar."


class Deferred(Exception):
    """The job is not ready yet; try again in `seconds`."""

    def __init__(self, reason: str, seconds: int = 20):
        super().__init__(reason)
        self.seconds = seconds


class Gone(Exception):
    """What the job refers to no longer exists in Odoo: retrying will not help."""


def post_message(odoo: OdooClient, order_id: int, title: str, lines: list[str]) -> None:
    odoo.call("purchase.order", "koti_post_message", ids=[order_id], title=title, lines=lines)


# --- sync ----------------------------------------------------------------------------------

def handle_sync(session: Session, odoo: OdooClient, llm: LLMClient, payload: dict) -> dict:
    """After connecting (or when asked): bring the purchase history and products, with embeddings."""
    from app.history import sync_history
    from app.products import sync_products

    history = sync_history(odoo, llm, full=True)
    products = sync_products(odoo, llm)
    return {"orders": history.fetched, "products": products.fetched}


# --- extract -------------------------------------------------------------------------------

def handle_extract(session: Session, odoo: OdooClient, llm: LLMClient, payload: dict) -> dict:
    found = odoo.search_read("ir.attachment", [("id", "=", payload["attachment_id"])],
                             ["name", "datas", "res_model", "res_id"])
    if not found or found[0]["res_model"] != "purchase.order":
        raise Gone(f"el adjunto #{payload['attachment_id']} ya no está en una RFQ")
    attachment = found[0]
    pdf = base64.b64decode(attachment["datas"])
    sha256 = hashlib.sha256(pdf).hexdigest()
    order_id = attachment["res_id"]

    previous = find_by_sha256(session, sha256)
    if previous:
        # The same file was already read (from the console or another RFQ): reuse it, no AI call.
        row = _copy_for_odoo(session, previous, attachment["name"], order_id, payload["attachment_id"])
        reused = True
    else:
        result = extract_quote(pdf, llm, few_shot=get_settings().extraction_few_shot)
        row = save_extraction(session, attachment["name"], sha256, result,
                              odoo_order_id=order_id, odoo_attachment_id=payload["attachment_id"])
        reused = False

    lines = describe_extraction(row)
    older = session.scalars(select(QuoteExtraction.file_name).where(
        QuoteExtraction.odoo_order_id == order_id, QuoteExtraction.odoo_attachment_id < payload["attachment_id"])).all()
    if older:
        lines.append(f"Reemplaza a {', '.join(dict.fromkeys(older))} en la comparación: Koti usa el PDF más reciente de cada RFQ.")
    post_message(odoo, order_id, f"Koti leyó {attachment['name']}", lines)
    return {"extraction_id": row.id, "reused": reused}


def _copy_for_odoo(session: Session, source: QuoteExtraction, file_name: str,
                   order_id: int, attachment_id: int) -> QuoteExtraction:
    row = QuoteExtraction(
        file_name=file_name, file_sha256=source.file_sha256, vendor_name=source.vendor_name,
        quote_number=source.quote_number, currency=source.currency, total=source.total,
        llm_provider=source.llm_provider, llm_model=source.llm_model,
        input_tokens=0, output_tokens=0, thinking_tokens=0, cost_usd=0,  # no new AI call
        data=source.data, checks=source.checks, security_findings=source.security_findings,
        odoo_order_id=order_id, odoo_attachment_id=attachment_id,
    )
    session.add(row)
    session.commit()
    return row


def describe_extraction(row: QuoteExtraction) -> list[str]:
    d = row.data
    total = f"{float(d['total']):,.2f}" if d.get("total") is not None else "?"
    lines = [
        f"Proveedor en el PDF: {d['vendor_name']} | cotización {d.get('quote_number') or '?'}",
        f"Total {total} {d.get('currency') or '(moneda no indicada)'} | {len(d['items'])} producto(s)"
        f" | entrega {d.get('lead_time_text') or '?'}",
    ]
    lines += [f"Advertencia: {w}" for w in d.get("warnings", [])]
    lines += [f"Las cuentas no cuadran: {c}" for c in row.checks or []]
    lines += [f"POSIBLE INYECCIÓN DE PROMPTS: {f}" for f in row.security_findings or []]
    return lines


# --- compare -------------------------------------------------------------------------------

def handle_compare(session: Session, odoo: OdooClient, llm: LLMClient, payload: dict) -> dict:
    db, group_id = payload["db"], payload["group_id"]
    orders = odoo.search_read("purchase.order", [("purchase_group_id", "=", group_id), ("state", "!=", "cancel")],
                              ["name", "partner_id", "origin"])
    if not orders:
        raise Gone(f"el grupo de RFQ #{group_id} ya no existe")
    by_id = {o["id"]: o for o in orders}

    quotes, unreadable = [], []
    for ref in payload["attachments"]:
        quote = _latest_for_attachment(session, ref["id"])
        if quote is not None:
            if quote.odoo_order_id in by_id:
                quotes.append(quote)
            continue
        # Not extracted yet. Its notice may have been lost (Odoo down, network): the comparison
        # does not depend on it, it asks for the extraction itself and waits.
        key = jobs.extract_key(db, ref["id"], ref["checksum"])
        job = jobs.find(session, key)
        if job is None:
            jobs.enqueue(session, "extract", key, {"event": "attachment.created", "db": db, "attachment_id": ref["id"],
                                                   "order_id": None, "checksum": ref["checksum"]})
            raise Deferred(f"faltaba extraer el adjunto #{ref['id']}; se pidió su extracción")
        if job.status in ("queued", "running"):
            raise Deferred(f"esperando la extracción del adjunto #{ref['id']}")
        unreadable.append(f"adjunto #{ref['id']}: {job.error or 'no se pudo leer'}")

    if not quotes:
        raise Gone("ninguna cotización de este grupo se pudo leer")
    quotes, replaced = newest_per_rfq(quotes, by_id)
    unreadable += replaced

    vendors = {q.id: tuple(by_id[q.odoo_order_id]["partner_id"]) for q in quotes}
    order_of_quote = {q.id: q.odoo_order_id for q in quotes}
    reference = next((o["origin"] for o in orders if o["origin"]), f"grupo de RFQ #{group_id}")

    result = run_comparison(
        llm, odoo, reference, quotes=quotes, vendors=vendors, note_header=NOTE_HEADER,
        draft_writer=lambda row, notes: fill_rfq(odoo, order_of_quote[row.quote_id], row, notes),
    )
    state, title, summary, lines, recommended = report_lines(result, order_of_quote, unreadable)
    odoo.call("purchase.order", "koti_set_result", ids=[payload["order_id"]], state=state, title=title,
              lines=lines, recommended_order_id=recommended or False, summary=summary)
    return {"run_id": result.run_id, "state": state, "recommended_order_id": recommended}


def newest_per_rfq(quotes: list[QuoteExtraction], orders: dict[int, dict]) -> tuple[list[QuoteExtraction], list[str]]:
    """One quote per RFQ: the newest PDF (highest attachment id) replaces the older ones, as when a
    vendor sends a corrected quote. Returns the quotes to compare and a note for each one left out."""
    newest: dict[int, QuoteExtraction] = {}
    for q in sorted(quotes, key=lambda q: q.odoo_attachment_id or 0):
        newest[q.odoo_order_id] = q
    left_out = [q for q in quotes if newest[q.odoo_order_id] is not q]
    notes = [f"{orders[q.odoo_order_id]['name']}: se ignoró {q.file_name}; Koti usa el PDF más reciente "
             f"({newest[q.odoo_order_id].file_name})" for q in left_out]
    return sorted(newest.values(), key=lambda q: q.id), notes


def _latest_for_attachment(session: Session, attachment_id: int) -> QuoteExtraction | None:
    return session.scalars(select(QuoteExtraction).where(QuoteExtraction.odoo_attachment_id == attachment_id)
                           .order_by(QuoteExtraction.id.desc()).limit(1)).first()


def report_lines(result: CompareResult, order_of_quote: dict[int, int],
                 unreadable: list[str]) -> tuple[str, str, str, list[str], int | None]:
    """(state, title, summary paragraph, key facts, recommended order id) for the group in Odoo.

    Short on purpose (2026-12-16): a buyer reads a title, one paragraph and a few facts. The
    agent's full reasons and risks stay in the run (agent_runs) for whoever needs them.
    """
    rec = result.recommendation
    lines: list[str] = []
    recommended = order_of_quote.get(rec.recommended_quote_id) if rec and rec.recommended_quote_id else None
    confidence = f" Confianza {rec.confidence}." if rec else ""
    if result.error:
        state, title = "error", f"Koti no pudo terminar la comparación: {result.error}"
    elif result.draft and result.draft.created:
        d = result.draft
        state = "done"
        title = f"Koti recomienda a {d.vendor_name} ({d.name}), ya llena con su cotización.{confidence}"
    elif result.draft:
        state, title = "blocked", f"Koti recomienda a {result.draft.vendor_name}, pero no modificó su RFQ.{confidence}"
    else:
        who = rec.recommended_vendor if rec and rec.recommended_vendor else "ninguna cotización"
        state, title = "blocked", f"Koti recomienda {who}, pero no llenó ninguna RFQ: " + "; ".join(result.blockers)

    summary = rec.summary if rec else ""
    row = next((r for r in result.comparison.rows if rec and r.quote_id == rec.recommended_quote_id), None)
    if row:
        lines += key_facts(row, result.comparison)
    if rec and rec.alternatives:
        lines.append("Descartadas: " + " · ".join(f"{a.vendor_name} ({a.why_not.rstrip('.')})" for a in rec.alternatives))
    if rec and rec.risks:
        lines.append(f"Riesgo principal: {rec.risks[0]}")
    if result.draft:
        lines += [f"Revisar: {c}" for c in result.draft.checks]
    lines += [u if ": se ignoró " in u else f"No se pudo leer el {u}" for u in unreadable]
    cost = f"{result.cost_usd:.4f} USD" if result.cost_usd is not None else "costo desconocido"
    lines.append(f"Corrida #{result.run_id} · {', '.join(result.models)} · {cost}")
    return state, title, summary, lines, recommended


def key_facts(row, comparison) -> list[str]:
    """Price against the cheapest complete quote, delivery, payment and history: the numbers a
    buyer checks first. Only quotes that offer everything and have no security findings count."""
    facts = []
    if row.subtotal_company is not None:
        peers = [r for r in comparison.rows if r.comparable and not r.missing_products and not r.security_findings]
        cheapest = min(peers, key=lambda r: r.subtotal_company, default=None)
        price = f"Precio: {row.subtotal_company:,.2f} {comparison.company_currency} sin impuestos"
        if cheapest is None or cheapest.quote_id == row.quote_id:
            price += ", la más barata de las cotizaciones completas" if len(peers) > 1 else ""
        else:
            extra = (row.subtotal_company / cheapest.subtotal_company - 1) * 100
            price += f", {extra:.0f}% más que la más barata ({cheapest.vendor_name})"
        facts.append(price)
    terms = []
    if row.lead_time_text:
        terms.append(f"Entrega: {row.lead_time_text}")
    if row.payment_terms:
        terms.append(f"Pago: {row.payment_terms}")
    if row.on_time:
        terms.append(f"Historial: {row.on_time[0]} de {row.on_time[1]} entregas a tiempo")
    if terms:
        facts.append(" · ".join(terms))
    return facts
