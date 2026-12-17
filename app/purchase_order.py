"""Create the recommended purchase order in Odoo as a draft RFQ (solicitud de cotización).

This is a fixed step of the flow, not a tool of the LLM: the model can recommend, but
only this code writes to Odoo, after checking the quote is safe to turn into an order.
The order is never confirmed here: a person confirms it in Odoo.
"""

import html
from dataclasses import dataclass
from datetime import date, timedelta

from app.comparison import QuoteRow
from app.odoo_client import OdooClient

ORIGIN_PREFIX = "Koti"


@dataclass
class DraftResult:
    odoo_id: int
    name: str
    created: bool  # False = nothing new was written (the request already had an order)
    vendor_name: str
    amount_untaxed: float
    amount_total: float
    currency: str
    checks: list[str]  # differences between the order Odoo computed and the quote


def draft_blockers(row: QuoteRow) -> list[str]:
    """Reasons why this quote must not become an order automatically (empty = OK)."""
    blockers = []
    if row.security_findings:
        blockers.append("la cotización contiene instrucciones dirigidas a la IA: debe revisarla una persona")
    if row.vendor_odoo_id is None:
        blockers.append("el proveedor no existe en Odoo: darlo de alta primero")
    if not row.all_products_matched:
        blockers.append("hay productos sin equivalente en Odoo")
    if row.rate is None:  # no currency, or a currency that is not active in Odoo
        blockers.append("la moneda no está indicada o no está activa en Odoo")
    if row.prices_include_tax is not False:
        blockers.append("no está claro que los precios sean sin IVA")
    if row.arithmetic_problems:
        blockers.append("las cuentas de la cotización no cuadran")
    if any(i.quantity is None or i.unit_price is None for i in row.items):
        blockers.append("faltan cantidades o precios en algún renglón")
    return blockers


def create_draft_rfq(odoo: OdooClient, row: QuoteRow, request_reference: str, note_lines: list[str]) -> DraftResult:
    origin = f"{ORIGIN_PREFIX} {request_reference}"
    partner_ref = row.quote_number or f"cotización #{row.quote_id}"

    # One order per purchase request: running the comparison again, even if the agent now
    # recommends someone else, must not create a second one. A cancelled order does not count.
    existing = odoo.search_read(
        "purchase.order", [("origin", "=", origin), ("state", "!=", "cancel")], ["name"], order="id",
    )
    if existing:
        return _read_result(odoo, existing[0]["id"], created=False)

    [order_id] = odoo.call("purchase.order", "create", vals_list=[{
        **_quote_values(odoo, row, note_lines, partner_ref),
        "partner_id": row.vendor_odoo_id,
        "origin": origin,
    }])
    return _with_checks(_read_result(odoo, order_id, created=True), row)


def fill_rfq(odoo: OdooClient, order_id: int, row: QuoteRow, note_lines: list[str]) -> DraftResult:
    """Stage 6: write the recommended quote into the vendor's RFQ that already exists in Odoo.

    The RFQ was created by the buyer with the requested products and no prices; its lines are
    replaced with what the vendor quoted. Nothing is confirmed: the buyer confirms in Odoo,
    and Odoo then offers to cancel the alternative RFQs.
    """
    [order] = odoo.search_read("purchase.order", [("id", "=", order_id)], ["state", "name"])
    if order["state"] not in ("draft", "sent"):
        result = _read_result(odoo, order_id, created=False)
        result.checks.append(f"{order['name']} ya no es una solicitud de cotización: no se modificó")
        return result
    values = _quote_values(odoo, row, note_lines, row.quote_number or f"cotización #{row.quote_id}")
    values["order_line"] = [[5, 0, 0]] + values["order_line"]  # 5 = remove the lines it had
    odoo.call("purchase.order", "write", ids=[order_id], vals=values)
    return _with_checks(_read_result(odoo, order_id, created=True), row)


def _quote_values(odoo: OdooClient, row: QuoteRow, note_lines: list[str], partner_ref: str) -> dict:
    [currency] = odoo.search_read("res.currency", [("name", "=", row.currency)], ["id"])
    planned = date.today() + timedelta(days=row.lead_time_calendar_days or 0)
    lines = [
        [0, 0, {
            "product_id": item.product.odoo_id,
            "name": item.description,  # the supplier's wording, so the buyer can check it
            "product_qty": item.quantity,
            "price_unit": item.unit_price,
            "date_planned": f"{planned.isoformat()} 12:00:00",
        }]
        for item in row.items
    ]
    return {
        "partner_ref": partner_ref,
        "currency_id": currency["id"],
        "order_line": lines,
        "note": "".join(f"<p>{html.escape(line)}</p>" for line in note_lines),
    }


def _with_checks(result: DraftResult, row: QuoteRow) -> DraftResult:
    # Odoo applies its own taxes and rounding: tell the buyer if the totals differ from the quote.
    for label, odoo_amount, quote_amount in [("sin impuestos", result.amount_untaxed, row.subtotal),
                                             ("con impuestos", result.amount_total, row.total)]:
        if quote_amount is not None and abs(odoo_amount - float(quote_amount)) > 0.02:
            result.checks.append(f"total {label}: Odoo calcula {odoo_amount:,.2f} y la cotización dice "
                                 f"{float(quote_amount):,.2f} (revisar impuestos y precios)")
    return result


def _read_result(odoo: OdooClient, order_id: int, created: bool) -> DraftResult:
    [order] = odoo.search_read("purchase.order", [("id", "=", order_id)],
                               ["name", "amount_untaxed", "amount_total", "currency_id", "partner_id"])
    return DraftResult(
        odoo_id=order_id, name=order["name"], created=created, vendor_name=order["partner_id"][1],
        amount_untaxed=order["amount_untaxed"], amount_total=order["amount_total"],
        currency=order["currency_id"][1], checks=[],
    )
