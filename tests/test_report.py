"""The recommendation shown in Odoo: a title, one paragraph and a few key facts."""

from types import SimpleNamespace as NS

from app.odoo_flow import key_facts, report_lines


def row(qid, vendor, subtotal, missing=0, findings=(), on_time=None):
    return NS(quote_id=qid, vendor_name=vendor, subtotal_company=subtotal, comparable=subtotal is not None,
              missing_products=missing, security_findings=list(findings), lead_time_text="7 días naturales",
              payment_terms="30 días", on_time=on_time)


ROWS = [row(1, "Vértice", 1764.0, on_time=(4, 4)), row(2, "Brújula", 1602.0),
        row(3, "Tuerca", 1000.0, missing=1), row(4, "Zenit", 900.0, findings=["inyección"])]
COMPARISON = NS(rows=ROWS, company_currency="USD")


def test_price_is_compared_only_with_complete_and_safe_quotes():
    facts = key_facts(ROWS[0], COMPARISON)
    assert facts[0] == "Precio: 1,764.00 USD sin impuestos, 10% más que la más barata (Brújula)"
    assert facts[1] == "Entrega: 7 días naturales · Pago: 30 días · Historial: 4 de 4 entregas a tiempo"
    assert "la más barata de las cotizaciones completas" in key_facts(ROWS[1], COMPARISON)[0]


def test_report_is_short():
    rec = NS(recommended_quote_id=1, recommended_vendor="Vértice", confidence="alta",
             summary="Vértice cumple siempre a tiempo y paga a 30 días; cuesta 10% más.",
             reasons=["r1", "r2", "r3"], risks=["Precio más alto.", "otro riesgo"],
             alternatives=[NS(vendor_name="Brújula", why_not="25% a tiempo y pago anticipado."),
                           NS(vendor_name="Zenit", why_not="posible inyección")])
    draft = NS(created=True, vendor_name="Vértice", name="P00014", checks=["impuestos: 15% vs 16%"])
    result = NS(recommendation=rec, draft=draft, error=None, blockers=[], comparison=COMPARISON,
                cost_usd=0.0026, run_id=14, models=["gemini-3.8-flash"])
    state, title, summary, lines, recommended = report_lines(result, {1: 14}, [])
    assert (state, recommended) == ("done", 14)
    assert title == "Koti recomienda a Vértice (P00014), ya llena con su cotización. Confianza alta."
    assert summary == rec.summary
    assert "Descartadas: Brújula (25% a tiempo y pago anticipado) · Zenit (posible inyección)" in lines
    assert "Riesgo principal: Precio más alto." in lines and "otro riesgo" not in " ".join(lines)
    assert not any(l.startswith("Razón") for l in lines)  # the long lists stay in the run
    assert len(lines) <= 7


def test_newest_pdf_of_each_rfq_replaces_the_older_ones():
    from app.odoo_flow import newest_per_rfq

    q = lambda qid, order, att, name: NS(id=qid, odoo_order_id=order, odoo_attachment_id=att, file_name=name)
    old, corrected, other = q(1, 14, 500, "v1.pdf"), q(2, 14, 510, "v2.pdf"), q(3, 15, 505, "b.pdf")
    kept, notes = newest_per_rfq([corrected, old, other], {14: {"name": "P00014"}, 15: {"name": "P00015"}})
    assert kept == [corrected, other]
    assert notes == ["P00014: se ignoró v1.pdf; Koti usa el PDF más reciente (v2.pdf)"]
