"""Stage 5: one company never sees nor touches another company's rows.

Runs against the real PostgreSQL (Row-Level Security lives there, not in Python).
Creates two throwaway companies and deletes them at the end.
"""

import uuid

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError

from app.db import AdminSession, Company, QuoteExtraction, SessionLocal, init_db

try:
    init_db()
    DB_OK = True
except Exception:  # noqa: BLE001 - no database: these tests cannot run
    DB_OK = False

pytestmark = pytest.mark.skipif(not DB_OK, reason="PostgreSQL no disponible")


def quote_row(name: str) -> QuoteExtraction:
    return QuoteExtraction(file_name=name, file_sha256="0" * 64, vendor_name="Prueba", llm_provider="test",
                           llm_model="test", input_tokens=0, output_tokens=0, thinking_tokens=0,
                           data={"items": []}, checks=[])


@pytest.fixture
def two_companies():
    from app.companies import working_for

    tag = uuid.uuid4().hex[:8]
    with AdminSession() as admin:
        a = Company(slug=f"test-a-{tag}", name="Prueba A", odoo_url="x", odoo_db="a", llm_provider="gemini", llm_model="m")
        b = Company(slug=f"test-b-{tag}", name="Prueba B", odoo_url="x", odoo_db="b", llm_provider="groq", llm_model="m")
        admin.add_all([a, b])
        admin.commit()
    for company in (a, b):
        with working_for(company), SessionLocal() as session:
            session.add(quote_row(f"{company.slug}.pdf"))
            session.commit()
    yield a, b
    with AdminSession() as admin:  # the owner is not subject to the policies: it can clean up
        admin.execute(delete(QuoteExtraction).where(QuoteExtraction.company_id.in_([a.id, b.id])))
        admin.execute(delete(Company).where(Company.id.in_([a.id, b.id])))
        admin.commit()


def test_each_company_sees_only_its_rows(two_companies):
    from app.companies import working_for

    a, b = two_companies
    with working_for(a), SessionLocal() as session:
        names = session.scalars(select(QuoteExtraction.file_name)).all()
        raw = session.execute(text("SELECT file_name FROM quote_extractions")).scalars().all()
    assert f"{a.slug}.pdf" in names and f"{b.slug}.pdf" not in names
    # Raw SQL skips the ORM filter: Row-Level Security alone still hides B
    assert f"{b.slug}.pdf" not in raw and f"{a.slug}.pdf" in raw


def test_a_company_cannot_change_or_create_rows_of_another(two_companies):
    from app.companies import working_for

    a, b = two_companies
    with working_for(a), SessionLocal() as session:
        # Raw SQL aimed straight at B's row: the policy makes it invisible, so nothing changes
        changed = session.execute(text("UPDATE quote_extractions SET vendor_name = 'hackeado' WHERE company_id = :b"),
                                  {"b": b.id}).rowcount
        session.commit()
        assert changed == 0
        # Writing a row for B while working for A: WITH CHECK rejects it
        row = quote_row("intruso.pdf")
        row.company_id = b.id
        session.add(row)
        with pytest.raises(DBAPIError, match="row-level security"):
            session.commit()
        session.rollback()
    with AdminSession() as admin:
        assert admin.scalar(select(QuoteExtraction.vendor_name).where(QuoteExtraction.company_id == b.id)) == "Prueba"


def test_without_a_company_nothing_is_visible(two_companies):
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(QuoteExtraction)) == 0
