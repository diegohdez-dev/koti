"""Sync the purchase history from Odoo into PostgreSQL, one text chunk + embedding per order."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select

from app.db import PurchaseHistory, SessionLocal
from app.llm import LLMClient
from app.odoo_client import OdooClient

ORDER_FIELDS = [
    "name", "partner_id", "state", "date_order", "date_planned", "effective_date",
    "currency_id", "amount_total", "payment_term_id", "order_line", "write_date",
]
LINE_FIELDS = ["order_id", "product_id", "product_qty", "qty_received", "price_unit"]
ODOO_DATETIME = "%Y-%m-%d %H:%M:%S"


@dataclass
class SyncReport:
    fetched: int = 0
    created: int = 0
    updated: int = 0
    embedded: int = 0


def sync_history(odoo: OdooClient, llm: LLMClient, full: bool = False, reembed: bool = False) -> SyncReport:
    report = SyncReport()
    with SessionLocal() as session:
        domain = [("state", "in", ["purchase", "done", "cancel"])]
        last_write = None if full else session.scalar(select(func.max(PurchaseHistory.odoo_write_date)))
        if last_write:
            # Changed since last sync, plus orders still waiting for delivery: receiving goods
            # does not always touch the order's write_date.
            open_ids = list(session.scalars(
                select(PurchaseHistory.odoo_id).where(PurchaseHistory.date_received.is_(None))
            ))
            domain = domain + ["|", ("write_date", ">", last_write.strftime(ODOO_DATETIME)), ("id", "in", open_ids)]

        orders = odoo.search_read("purchase.order", domain, ORDER_FIELDS, order="id")
        report.fetched = len(orders)
        lines_by_order = _fetch_lines(odoo, [o["id"] for o in orders])

        for order in orders:
            row = session.scalar(select(PurchaseHistory).where(PurchaseHistory.odoo_id == order["id"]))
            values = _row_values(order, lines_by_order.get(order["id"], []))
            if row is None:
                row = PurchaseHistory(odoo_id=order["id"], **values)
                session.add(row)
                report.created += 1
            else:
                if row.chunk_text != values["chunk_text"]:
                    row.embedding = None  # text changed: the old vector no longer describes it
                for key, value in values.items():
                    setattr(row, key, value)
                report.updated += 1
        session.flush()

        # Embed only what is missing or stale, to save tokens.
        query = select(PurchaseHistory)
        if not reembed:
            query = query.where(
                (PurchaseHistory.embedding.is_(None)) | (PurchaseHistory.embedding_model != llm.embedding_model)
            )
        pending = list(session.scalars(query))
        if pending:
            vectors = llm.embed([row.chunk_text for row in pending], kind="document")
            for row, vector in zip(pending, vectors):
                row.embedding = vector
                row.embedding_model = llm.embedding_model
            report.embedded = len(pending)

        session.commit()
    return report


def _fetch_lines(odoo: OdooClient, order_ids: list[int]) -> dict[int, list[dict]]:
    if not order_ids:
        return {}
    lines = odoo.search_read("purchase.order.line", [("order_id", "in", order_ids)], LINE_FIELDS, order="id")
    grouped: dict[int, list[dict]] = {}
    for line in lines:
        grouped.setdefault(_m2o_id(line["order_id"]), []).append({
            "product": _m2o_name(line["product_id"]),
            "quantity": line["product_qty"],
            "received": line["qty_received"],
            "unit_price": line["price_unit"],
        })
    return grouped


def _row_values(order: dict, lines: list[dict]) -> dict:
    planned = _parse_dt(order["date_planned"])
    received = _parse_dt(order["effective_date"])
    days_late = (received.date() - planned.date()).days if received and planned else None
    values = {
        "name": order["name"],
        "vendor_odoo_id": _m2o_id(order["partner_id"]),
        "vendor_name": _m2o_name(order["partner_id"]),
        "state": order["state"],
        "date_order": _parse_dt(order["date_order"]),
        "date_planned": planned,
        "date_received": received,
        "days_late": days_late,
        "currency": _m2o_name(order["currency_id"]),
        "amount_total": order["amount_total"],
        "payment_terms": _m2o_name(order["payment_term_id"]),
        "lines": lines,
        "odoo_write_date": _parse_dt(order["write_date"]),
    }
    values["chunk_text"] = build_chunk_text(values)
    return values


def build_chunk_text(v: dict) -> str:
    """The text that gets embedded: one short, self-contained paragraph per order."""
    products = "; ".join(
        f"{line['product']} x{line['quantity']:g} a {line['unit_price']:g} {v['currency'] or ''}".strip()
        for line in v["lines"]
    )
    planned = v["date_planned"].date().isoformat() if v["date_planned"] else "sin fecha"

    if v["state"] == "cancel":
        delivery = "Orden cancelada."
    elif v["date_received"] is None:
        delivery = f"Entrega prometida para el {planned}; todavía no se ha recibido."
    elif v["days_late"] > 0:
        delivery = f"Entrega prometida para el {planned}, recibida el {v['date_received'].date()}: {_days(v['days_late'])} tarde."
    elif v["days_late"] < 0:
        delivery = f"Entrega prometida para el {planned}, recibida el {v['date_received'].date()}: {_days(-v['days_late'])} antes."
    else:
        delivery = f"Entrega prometida para el {planned}, recibida a tiempo."

    ordered = v["date_order"].date().isoformat() if v["date_order"] else "sin fecha"
    return (
        f"Orden de compra {v['name']} al proveedor {v['vendor_name']}, pedida el {ordered}. "
        f"Productos: {products}. {delivery} "
        f"Total {v['amount_total']:,.2f} {v['currency'] or ''}. "
        f"Condiciones de pago: {v['payment_terms'] or 'no especificadas'}."
    )


def _days(n: int) -> str:
    return "1 día" if n == 1 else f"{n} días"


def _parse_dt(value) -> datetime | None:
    return datetime.strptime(value, ODOO_DATETIME) if value else None


def _m2o_id(value) -> int | None:
    # Many2one fields come as [id, "display name"] or as a bare id, or False when empty.
    if isinstance(value, list):
        return value[0]
    return value or None


def _m2o_name(value) -> str | None:
    return value[1] if isinstance(value, list) else None
