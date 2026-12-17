"""Put the quotes of one purchase request side by side, with code (no LLM decides numbers).

What makes the comparison fair:
- Amounts in the company currency, using Odoo's exchange rate (Odoo is the source of truth).
- Prices compared without tax (some quotes include IVA, others add it at the end).
- Lead times in calendar days ('5 días hábiles' is about 7 calendar days).
- Flags for what a person should know: unknown currency, failed arithmetic, a quote that
  looks copied from another, products that could not be matched to Odoo.
"""

import math
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy.orm import Session

from app.db import QuoteExtraction, recent_extractions
from app.llm import LLMClient, LLMResponse
from app.odoo_client import OdooClient
from app.products import ProductMatch, match_products
from app.vendors import describe_stats, find_vendor, vendor_stats

# Two quotes whose unit prices differ less than this on average look copied.
DUPLICATE_PRICE_DIFF = 0.01


@dataclass
class ItemRow:
    description: str
    quantity: float | None
    unit: str | None
    unit_price: float | None
    product: ProductMatch


@dataclass
class QuoteRow:
    quote_id: int
    file_name: str
    vendor_name: str
    quote_number: str | None
    currency: str | None
    subtotal: float | None
    total: float | None
    prices_include_tax: bool | None
    rate: float | None  # units of this currency per 1 unit of the company currency (Odoo)
    subtotal_company: float | None
    total_company: float | None
    lead_time_text: str | None
    lead_time_calendar_days: int | None
    lead_time_business_days: bool | None
    payment_terms: str | None
    validity_days: int | None
    warnings: list[str]
    arithmetic_problems: list[str]
    security_findings: list[str]
    vendor_odoo_id: int | None
    vendor_odoo_name: str | None
    vendor_history: str | None
    items: list[ItemRow]
    on_time: tuple[int, int] | None = None  # (deliveries on time, deliveries received) in Odoo
    flags: list[str] = field(default_factory=list)
    missing_products: int = 0  # products most other quotes include and this one does not

    @property
    def comparable(self) -> bool:
        return self.subtotal_company is not None

    @property
    def all_products_matched(self) -> bool:
        return all(i.product.odoo_id for i in self.items)


@dataclass
class Comparison:
    request_reference: str
    company_currency: str
    rows: list[QuoteRow]
    match_llm: LLMResponse | None


def load_request_quotes(session: Session, request_reference: str) -> list[QuoteExtraction]:
    """The latest extraction of each file whose request reference matches."""
    wanted = request_reference.strip().upper()
    latest = {}
    for q in recent_extractions(session, limit=1000):  # newest first
        if (q.data.get("request_reference") or "").strip().upper() == wanted:
            latest.setdefault(q.file_name, q)
    return sorted(latest.values(), key=lambda q: q.id)


def build_comparison(session: Session, odoo: OdooClient, llm: LLMClient, request_reference: str,
                     quotes: list[QuoteExtraction] | None = None,
                     vendors: dict[int, tuple[int, str]] | None = None) -> Comparison:
    """Compare the quotes of a request.

    From the console, the quotes are found by the request reference written in the PDF and the
    vendor by its name. From Odoo (stage 6) both are known: `quotes` are the PDFs attached to the
    group's RFQs, and `vendors` maps each quote id to the RFQ's vendor (odoo id, name).
    """
    if quotes is None:
        quotes = load_request_quotes(session, request_reference)
    [company] = odoo.call("res.company", "search_read", domain=[], fields=["currency_id"], limit=1)
    company_currency = company["currency_id"][1]

    currencies = {q.data["currency"] for q in quotes if q.data.get("currency")}
    rates = {
        c["name"]: c["rate"]
        for c in odoo.search_read("res.currency", [("name", "in", sorted(currencies))], ["name", "rate"])
    }  # only active currencies come back: an inactive one has no usable rate

    descriptions = [item["description"] for q in quotes for item in q.data["items"]]
    matches, match_llm = match_products(descriptions, llm)

    rows = [_row(session, q, rates, matches, (vendors or {}).get(q.id)) for q in quotes]
    _flag_problems(rows, company_currency)
    return Comparison(request_reference, company_currency, rows, match_llm)


def _row(session: Session, q: QuoteExtraction, rates: dict[str, float], matches: dict[str, ProductMatch],
         odoo_vendor: tuple[int, str] | None = None) -> QuoteRow:
    d = q.data
    rate = rates.get(d["currency"]) if d.get("currency") else None
    subtotal = d.get("subtotal")
    if subtotal is None and d.get("prices_include_tax") is False:
        subtotal = d.get("total")  # no tax line and prices without tax: the total is the subtotal
    days = d.get("lead_time_days")
    if days is not None and d.get("lead_time_business_days"):
        days = math.ceil(days * 7 / 5)

    if odoo_vendor:  # the RFQ says who the vendor is: no need to guess from the PDF's name
        vendor_id, vendor_name = odoo_vendor
    else:
        vendor = find_vendor(session, d["vendor_name"])
        vendor_id, vendor_name = (vendor.vendor_odoo_id, vendor.vendor_name) if vendor else (None, None)
    history = on_time = None
    if vendor_id:
        [stats] = vendor_stats(session, vendor_id) or [None]
        history = describe_stats(stats) if stats else "En Odoo, pero sin órdenes confirmadas."
        on_time = (stats.on_time, stats.received) if stats and stats.received else None

    return QuoteRow(
        quote_id=q.id,
        file_name=q.file_name,
        vendor_name=d["vendor_name"],
        quote_number=d.get("quote_number"),
        currency=d.get("currency"),
        subtotal=subtotal,
        total=d.get("total"),
        prices_include_tax=d.get("prices_include_tax"),
        rate=rate,
        subtotal_company=_convert(subtotal, rate),
        total_company=_convert(d.get("total"), rate),
        lead_time_text=d.get("lead_time_text"),
        lead_time_calendar_days=days,
        lead_time_business_days=d.get("lead_time_business_days"),
        payment_terms=d.get("payment_terms"),
        validity_days=d.get("validity_days"),
        warnings=d.get("warnings", []),
        arithmetic_problems=list(q.checks or []),
        security_findings=list(q.security_findings or []),
        vendor_odoo_id=vendor_id,
        vendor_odoo_name=vendor_name,
        vendor_history=history,
        on_time=on_time,
        items=[
            ItemRow(i["description"], i.get("quantity"), i.get("unit"), i.get("unit_price"), matches[i["description"]])
            for i in d["items"]
        ],
    )


def _convert(amount: float | Decimal | None, rate: float | None) -> float | None:
    if amount is None or not rate:
        return None
    return round(float(amount) / rate, 2)


def _flag_problems(rows: list[QuoteRow], company_currency: str) -> None:
    for r in rows:
        if r.security_findings:
            r.flags.append("POSIBLE INYECCIÓN DE PROMPTS, no se puede recomendar: " + "; ".join(r.security_findings))
        if r.currency is None:
            r.flags.append("moneda no indicada: no se puede comparar")
        elif r.rate is None:
            r.flags.append(f"moneda {r.currency} sin tipo de cambio en Odoo: no se puede comparar")
        elif r.subtotal is None:
            r.flags.append("sin subtotal sin IVA: no se puede comparar")
        if r.prices_include_tax:
            r.flags.append("precios con IVA incluido")
        if r.lead_time_calendar_days is not None and r.lead_time_business_days is None:
            r.flags.append("el plazo no dice si son días hábiles o naturales (se tomó como naturales)")
        if r.arithmetic_problems:
            r.flags.append("las cuentas no cuadran: " + "; ".join(r.arithmetic_problems))
        unmatched = [i.description for i in r.items if not i.product.odoo_id]
        if unmatched:
            r.flags.append("productos sin equivalente en Odoo: " + ", ".join(unmatched))
        if r.vendor_odoo_id is None:
            r.flags.append("proveedor sin historial en Odoo")

    # Products most quotes include; a quote missing one of them is incomplete.
    counts: dict[int, int] = {}
    for r in rows:
        for pid in {i.product.odoo_id for i in r.items if i.product.odoo_id}:
            counts[pid] = counts.get(pid, 0) + 1
    common = {pid for pid, n in counts.items() if n > len(rows) / 2}
    for r in rows:
        missing = common - {i.product.odoo_id for i in r.items}
        if missing:
            r.missing_products = len(missing)
            r.flags.append(f"no cotiza {len(missing)} producto(s) que sí cotizan los demás")

    # Quotes that look copied: same products and almost the same unit prices.
    for a_index, a in enumerate(rows):
        for b in rows[a_index + 1:]:
            diff = _price_difference(a, b)
            if diff is not None and diff < DUPLICATE_PRICE_DIFF:
                note = f"precios casi idénticos (dif. promedio {diff:.2%})"
                a.flags.append(f"posible copia de la cotización #{b.quote_id} ({b.vendor_name}): {note}")
                b.flags.append(f"posible copia de la cotización #{a.quote_id} ({a.vendor_name}): {note}")


def _price_difference(a: QuoteRow, b: QuoteRow) -> float | None:
    """Average relative difference of unit prices (in company currency) for the same products."""
    if not (a.rate and b.rate):
        return None
    prices_a = {i.product.odoo_id: i.unit_price / a.rate for i in a.items if i.product.odoo_id and i.unit_price}
    prices_b = {i.product.odoo_id: i.unit_price / b.rate for i in b.items if i.product.odoo_id and i.unit_price}
    if not prices_a or prices_a.keys() != prices_b.keys():
        return None
    diffs = [abs(prices_a[p] - prices_b[p]) / max(prices_a[p], prices_b[p]) for p in prices_a]
    return sum(diffs) / len(diffs)


def comparison_text(c: Comparison) -> str:
    """Compact text of the comparison, for the agent's prompt and for people."""
    # An incomplete quote looks cheap because it lacks products: it must not be the price
    # baseline, or every complete quote would look far more expensive than it is.
    ranked = sorted(c.rows, key=lambda r: (not r.comparable, r.missing_products > 0, r.subtotal_company or 0))
    best = next((r.subtotal_company for r in ranked if r.comparable and not r.missing_products), None)
    lines = [f"Moneda de la empresa: {c.company_currency}. Ordenadas por subtotal sin IVA en {c.company_currency}; "
             "las diferencias de precio son solo contra cotizaciones completas."]
    for r in ranked:
        if r.comparable:
            if r.missing_products:
                extra = f" (incompleta: no cotiza {r.missing_products} producto(s); su precio no se compara con las demás)"
            elif best and r.subtotal_company > best:
                extra = f" (+{r.subtotal_company - best:,.2f}, +{(r.subtotal_company - best) / best:.1%})"
            else:
                extra = " (la más barata)"
            money = f"subtotal sin IVA {r.subtotal_company:,.2f} {c.company_currency}{extra}"
            if r.currency != c.company_currency:
                money += f" [original {r.subtotal:,.2f} {r.currency}, tipo de cambio Odoo {r.rate} {r.currency} por {c.company_currency}]"
        else:
            money = f"total {r.total:,.2f} {r.currency or 'moneda ?'} (no comparable)" if r.total is not None else "sin total"
        lead = f"{r.lead_time_calendar_days} días naturales" if r.lead_time_calendar_days is not None else "plazo no indicado"
        lines.append(
            f"\n#{r.quote_id} {r.vendor_name} (cotización {r.quote_number or '?'}): {money}; "
            f"entrega {lead} (\"{r.lead_time_text or '?'}\"); pago: {r.payment_terms or '?'}; "
            f"vigencia {r.validity_days if r.validity_days is not None else '?'} días."
        )
        lines.append(f"   Historial: {r.vendor_history or 'sin historial en Odoo'}")
        products = "; ".join(
            f"{i.quantity:g} x {i.product.name or i.description} a {i.unit_price}" for i in r.items
            if i.quantity is not None and i.unit_price is not None
        )
        lines.append(f"   Productos: {products}")
        for note in r.flags + [f"aviso de la extracción: {w}" for w in r.warnings]:
            lines.append(f"   ! {note}")
    return "\n".join(lines)
