"""Database access with SQLAlchemy: connection, table definition and helpers."""

from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint,
                        create_engine, event, func, select, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import (DeclarativeBase, Mapped, ORMExecuteState, Session, declared_attr, mapped_column,
                            sessionmaker, with_loader_criteria)

from app.config import env_settings, get_settings
from app.extraction import ExtractionResult
from app.tenant import current_company_id, require_company_id

APP_ROLE = "koti_app"  # what the application runs as: not a superuser, so Row-Level Security applies


def _sqlalchemy_url(url: str) -> str:
    # .env uses the standard postgresql:// URL; SQLAlchemy needs to know the driver (psycopg 3).
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


# Two engines on the same database:
# - admin_engine: the database owner. Creates tables and policies, and reads across companies
#   only where that is the point (the list of companies, total cost per company).
# - engine: everything else. Each connection switches to the koti_app role, which is not a
#   superuser nor the owner, so PostgreSQL enforces the Row-Level Security policies on it.
#   (In production the app would log in directly as a role like this one.)
admin_engine = create_engine(_sqlalchemy_url(env_settings().database_url))
engine = create_engine(_sqlalchemy_url(env_settings().database_url))


@event.listens_for(engine, "connect")
def _run_as_app_role(dbapi_connection, connection_record):
    with dbapi_connection.cursor() as cursor:
        cursor.execute(f"SET ROLE {APP_ROLE}")
    dbapi_connection.commit()


SessionLocal = sessionmaker(engine, expire_on_commit=False)
AdminSession = sessionmaker(admin_engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Company(Base):
    """Stage 5: a customer company, with its own Odoo and its own AI provider.

    Secrets are stored encrypted (app.crypto); the columns ending in _enc are never plain text.
    This table has no Row-Level Security: it is how a notice is matched to its company.
    """

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    odoo_url: Mapped[str] = mapped_column(String(255))
    odoo_db: Mapped[str] = mapped_column(String(100))
    # Odoo's own unique id of the database: how a reconnecting Odoo is recognized
    odoo_db_uuid: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    odoo_api_key_enc: Mapped[str | None] = mapped_column(Text)
    webhook_secret_enc: Mapped[str | None] = mapped_column(Text)

    llm_provider: Mapped[str] = mapped_column(String(50))
    llm_model: Mapped[str] = mapped_column(String(100))
    llm_fallback_model: Mapped[str | None] = mapped_column(String(100))
    llm_backup_provider: Mapped[str | None] = mapped_column(String(50))
    llm_backup_model: Mapped[str | None] = mapped_column(String(100))
    gemini_api_key_enc: Mapped[str | None] = mapped_column(Text)  # also used for embeddings
    groq_api_key_enc: Mapped[str | None] = mapped_column(Text)


class TenantMixin:
    """Every table with company data: the column, stamped automatically with the active company."""

    @declared_attr
    def company_id(cls) -> Mapped[int]:
        return mapped_column(Integer, ForeignKey("companies.id"), index=True, default=require_company_id)


class QuoteExtraction(TenantMixin, Base):
    """One extracted quote: key fields as columns, the full JSON in `data`."""

    __tablename__ = "quote_extractions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    file_name: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)

    vendor_name: Mapped[str] = mapped_column(String(255))
    quote_number: Mapped[str | None] = mapped_column(String(100))
    currency: Mapped[str | None] = mapped_column(String(3))
    total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    llm_provider: Mapped[str] = mapped_column(String(50))
    llm_model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    thinking_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))

    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    checks: Mapped[list] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    # Signs of prompt injection found by code in the PDF (stage 4). Null = never scanned.
    security_findings: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    # Stage 6: where the PDF came from when Odoo sent it (null for PDFs read from disk)
    odoo_order_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    odoo_attachment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)


class PurchaseHistory(TenantMixin, Base):
    """One Odoo purchase order, copied locally, with its text chunk and embedding (stage 2)."""

    __tablename__ = "purchase_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    odoo_id: Mapped[int] = mapped_column(Integer)  # unique per company (two Odoos can both have order #5)
    name: Mapped[str] = mapped_column(String(64))
    vendor_odoo_id: Mapped[int] = mapped_column(Integer, index=True)
    vendor_name: Mapped[str] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(32))
    date_order: Mapped[datetime | None] = mapped_column(DateTime)
    date_planned: Mapped[datetime | None] = mapped_column(DateTime)
    date_received: Mapped[datetime | None] = mapped_column(DateTime)
    days_late: Mapped[int | None] = mapped_column(Integer)  # negative = early; null = not received
    currency: Mapped[str | None] = mapped_column(String(3))
    amount_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    payment_terms: Mapped[str | None] = mapped_column(String(255))
    lines: Mapped[list] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    odoo_write_date: Mapped[datetime] = mapped_column(DateTime)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    chunk_text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(get_settings().embedding_dimensions))
    embedding_model: Mapped[str | None] = mapped_column(String(100))

    __table_args__ = (
        UniqueConstraint("company_id", "odoo_id", name="uq_purchase_history_company_odoo"),
        # HNSW index for fast cosine-distance search (pays off with thousands of rows).
        Index(
            "ix_purchase_history_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class OdooProduct(TenantMixin, Base):
    """A purchasable Odoo product, with an embedding to match quote lines to it (stage 3)."""

    __tablename__ = "odoo_products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    odoo_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    default_code: Mapped[str | None] = mapped_column(String(64))
    uom_name: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(default=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    chunk_text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(get_settings().embedding_dimensions))
    embedding_model: Mapped[str | None] = mapped_column(String(100))

    __table_args__ = (UniqueConstraint("company_id", "odoo_id", name="uq_odoo_products_company_odoo"),)


class LlmCall(TenantMixin, Base):
    """One successful call to the AI provider (stage 4: cost per quote and per comparison)."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    operation: Mapped[str] = mapped_column(String(50), index=True)
    reference: Mapped[str | None] = mapped_column(String(255), index=True)
    scope_id: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))


def save_llm_call(call) -> None:
    """Recorder for app.llm.usage: one row per call, in its own short transaction."""
    if current_company_id() is None:
        return  # e.g. a test run outside any company: nothing to charge it to
    with SessionLocal() as session:
        session.add(LlmCall(
            operation=call.scope.operation, reference=call.scope.reference, scope_id=call.scope.scope_id,
            kind=call.kind, model=call.model, input_tokens=call.input_tokens,
            output_tokens=call.output_tokens, cost_usd=call.cost_usd,
        ))
        session.commit()


class ComparisonRun(TenantMixin, Base):
    """One run of the comparison agent: what it recommended, which tools it used, what it cost."""

    __tablename__ = "comparison_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    request_reference: Mapped[str] = mapped_column(String(64), index=True)
    quote_ids: Mapped[list] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    llm_provider: Mapped[str] = mapped_column(String(50))
    llm_model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    recommendation: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    tool_log: Mapped[list] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    draft_odoo_id: Mapped[int | None] = mapped_column(Integer)
    draft_name: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(Text)  # what happened, in Spanish


class Job(Base):
    """Stage 6: one piece of background work asked for by Odoo (extract a PDF, compare a request).

    `key` is unique: the same notice received twice finds the job that already exists, so it is
    never processed twice (idempotency). The worker takes queued jobs in order.
    """

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    # The queue is shared (the worker serves every company), so no Row-Level Security here;
    # the job only carries ids, and the worker switches to the job's company to do it.
    company_id: Mapped[int] = mapped_column(Integer, ForeignKey("companies.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # "extract" or "compare"
    key: Mapped[str] = mapped_column(String(200), unique=True)
    payload: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
    status: Mapped[str] = mapped_column(String(20), index=True, default="queued")  # queued, running, done, failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    result: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


TENANT_TABLES = ["quote_extractions", "purchase_history", "odoo_products", "llm_calls", "comparison_runs"]


@event.listens_for(Session, "after_begin")
def _tell_postgres_the_company(session, transaction, connection):
    # Transaction-local (true): when the connection goes back to the pool, the setting goes too.
    # No company = empty setting = the policies match no row.
    company_id = current_company_id()
    connection.execute(text("SELECT set_config('koti.company_id', :c, true)"),
                       {"c": str(company_id) if company_id is not None else ""})


@event.listens_for(Session, "do_orm_execute")
def _filter_by_company(state: ORMExecuteState):
    # The code layer: every ORM query on a company table gets "WHERE company_id = <active>".
    # Raw SQL (text()) does not pass through here; Row-Level Security still covers it.
    company_id = current_company_id()
    if state.is_select and company_id is not None:
        state.statement = state.statement.options(
            with_loader_criteria(TenantMixin, lambda cls: cls.company_id == company_id, include_aliases=True))


# Raise it whenever init_db's migration changes, so existing databases run it once more.
SCHEMA_VERSION = 1


def init_db() -> None:
    """Create missing tables, and add the columns that later stages introduced.

    Every command calls this, so it must be cheap and harmless while the worker runs. The
    migration takes strong locks (ALTER TABLE, policies): it runs only when the database is
    behind SCHEMA_VERSION, and it gives up after a few seconds instead of making every other
    query wait behind it (2026-12-15: a `jobs` command froze a running comparison this way).
    """
    Base.metadata.create_all(admin_engine)
    with admin_engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS koti_schema (version INTEGER NOT NULL)")
        if (conn.exec_driver_sql("SELECT max(version) FROM koti_schema").scalar() or 0) >= SCHEMA_VERSION:
            return
    with admin_engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
        # A tiny migration: create_all never alters a table that already exists.
        conn.exec_driver_sql("ALTER TABLE quote_extractions ADD COLUMN IF NOT EXISTS security_findings JSONB")
        conn.exec_driver_sql("ALTER TABLE quote_extractions ADD COLUMN IF NOT EXISTS odoo_order_id INTEGER")
        conn.exec_driver_sql("ALTER TABLE quote_extractions ADD COLUMN IF NOT EXISTS odoo_attachment_id INTEGER")
        _migrate_to_companies(conn)
        conn.exec_driver_sql("DELETE FROM koti_schema")
        conn.exec_driver_sql(f"INSERT INTO koti_schema (version) VALUES ({SCHEMA_VERSION})")


def _migrate_to_companies(conn) -> None:
    """Stage 5: company_id on every company table, Row-Level Security, and the koti_app role.

    Rows from before stage 5 belong to the first company (created by `company init`).
    Every statement is safe to run again.
    """
    conn.exec_driver_sql("ALTER TABLE companies ADD COLUMN IF NOT EXISTS odoo_db_uuid VARCHAR(64)")
    conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_companies_odoo_db_uuid ON companies (odoo_db_uuid)")
    first = conn.exec_driver_sql("SELECT min(id) FROM companies").scalar()
    for table in TENANT_TABLES + ["jobs"]:
        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS company_id INTEGER REFERENCES companies(id)")
        conn.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS ix_{table}_company_id ON {table} (company_id)")
        if first is not None:
            conn.exec_driver_sql(f"UPDATE {table} SET company_id = {first} WHERE company_id IS NULL")
            conn.exec_driver_sql(f"ALTER TABLE {table} ALTER COLUMN company_id SET NOT NULL")
    # odoo_id was unique for the whole table; now only within a company
    for table, constraint in [("purchase_history", "uq_purchase_history_company_odoo"),
                              ("odoo_products", "uq_odoo_products_company_odoo")]:
        conn.exec_driver_sql(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_odoo_id_key")
        exists = conn.exec_driver_sql(f"SELECT 1 FROM pg_constraint WHERE conname = '{constraint}'").scalar()
        if not exists:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD CONSTRAINT {constraint} UNIQUE (company_id, odoo_id)")

    if not conn.exec_driver_sql(f"SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}'").scalar():
        conn.exec_driver_sql(f"CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS")
    conn.exec_driver_sql(f"GRANT {APP_ROLE} TO CURRENT_USER")
    conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}")
    conn.exec_driver_sql(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")

    for table in TENANT_TABLES:
        conn.exec_driver_sql(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql(f"DROP POLICY IF EXISTS company_isolation ON {table}")
        # USING: which rows can be read, updated or deleted. WITH CHECK: which rows can be written.
        conn.exec_driver_sql(f"""
            CREATE POLICY company_isolation ON {table}
            USING (company_id = nullif(current_setting('koti.company_id', true), '')::int)
            WITH CHECK (company_id = nullif(current_setting('koti.company_id', true), '')::int)""")


def save_extraction(session: Session, file_name: str, file_sha256: str, result: ExtractionResult,
                    odoo_order_id: int | None = None, odoo_attachment_id: int | None = None) -> QuoteExtraction:
    quote = result.quote
    row = QuoteExtraction(
        file_name=file_name,
        file_sha256=file_sha256,
        vendor_name=quote.vendor_name,
        quote_number=quote.quote_number,
        currency=quote.currency,
        total=quote.total,
        llm_provider=result.llm.provider,
        llm_model=result.llm.model,
        input_tokens=result.llm.input_tokens,
        output_tokens=result.llm.output_tokens,
        thinking_tokens=result.llm.thinking_tokens,
        cost_usd=result.cost_usd,
        data=quote.model_dump(mode="json"),
        checks=result.checks,
        security_findings=result.security_findings,
        odoo_order_id=odoo_order_id,
        odoo_attachment_id=odoo_attachment_id,
    )
    session.add(row)
    session.commit()
    return row


def find_by_sha256(session: Session, file_sha256: str) -> QuoteExtraction | None:
    return session.scalars(
        # the newest: it was read with the latest prompt
        select(QuoteExtraction).where(QuoteExtraction.file_sha256 == file_sha256).order_by(QuoteExtraction.id.desc()).limit(1)
    ).first()


def recent_extractions(session: Session, limit: int = 50) -> list[QuoteExtraction]:
    return list(session.scalars(select(QuoteExtraction).order_by(QuoteExtraction.id.desc()).limit(limit)))
