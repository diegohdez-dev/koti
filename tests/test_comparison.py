"""The comparison table the agent reads: price differences only against complete quotes."""

from app.comparison import Comparison, ItemRow, QuoteRow, _flag_problems, comparison_text
from app.products import ProductMatch

BOLT = ProductMatch("Tornillo", 1, "Hex bolt 1/2 in", 0.1, "igual", [])
GLOVES = ProductMatch("Guantes", 3, "Nitrile gloves (box of 100)", 0.1, "igual", [])


def row(quote_id, vendor, subtotal, products):
    return QuoteRow(
        quote_id=quote_id, file_name="x.pdf", vendor_name=vendor, quote_number=f"Q-{quote_id}", currency="USD",
        subtotal=subtotal, total=subtotal * 1.16, prices_include_tax=False, rate=1.0, subtotal_company=subtotal,
        total_company=subtotal * 1.16, lead_time_text="5 días", lead_time_calendar_days=5,
        lead_time_business_days=False, payment_terms="contado", validity_days=10, warnings=[],
        arithmetic_problems=[], security_findings=[], vendor_odoo_id=quote_id, vendor_odoo_name=vendor,
        vendor_history="ok", items=[ItemRow(p.description, 10, "pza", 1.0, p) for p in products],
    )


def test_an_incomplete_quote_is_not_the_price_baseline():
    rows = [row(1, "Completa cara", 1764.0, [BOLT, GLOVES]),
            row(2, "Completa barata", 1602.0, [BOLT, GLOVES]),
            row(3, "Sin guantes", 990.0, [BOLT])]
    _flag_problems(rows, "USD")
    text = comparison_text(Comparison("SC-X", "USD", rows, None))

    assert "#2 Completa barata (cotización Q-2): subtotal sin IVA 1,602.00 USD (la más barata)" in text
    assert "+10.1%" in text  # 1764 vs 1602, not +78.2% vs the incomplete 990
    assert "78" not in text
    assert "incompleta: no cotiza 1 producto(s)" in text
    # complete quotes first, then the incomplete one
    assert text.index("#2 ") < text.index("#1 ") < text.index("#3 ")
