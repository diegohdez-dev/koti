"""Companies (stage 5): find one, work for one, and register one.

`working_for(company)` is the only way into a company's data: it sets the company for the
database (Row-Level Security + filters) and its own settings (Odoo, AI provider, keys)
for everything that calls get_settings() inside.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import select

from app.config import Settings, _company_settings, env_settings
from app.crypto import decrypt, encrypt
from app.db import AdminSession, Company
from app.tenant import reset_company_id, set_company_id


class CompanyError(RuntimeError):
    pass


def get_company(slug: str | None = None, company_id: int | None = None) -> Company:
    with AdminSession() as session:
        query = select(Company).where(Company.active.is_(True))
        if company_id is not None:
            query = query.where(Company.id == company_id)
        elif slug:
            query = query.where(Company.slug == slug)
        else:
            companies = session.scalars(query).all()
            if len(companies) == 1:
                return companies[0]
            raise CompanyError("Hay varias empresas: elige una con --company o KOTI_COMPANY en .env")
        company = session.scalars(query).first()
    if company is None:
        raise CompanyError(f"No existe la empresa activa {slug or company_id!r}")
    return company


def company_from_argv(argv: list[str]) -> Company:
    """For scripts: the company after --company in the arguments, else KOTI_COMPANY, else the only one."""
    slug = argv[argv.index("--company") + 1] if "--company" in argv else env_settings().koti_company
    return get_company(slug)


def list_companies() -> list[Company]:
    with AdminSession() as session:
        return list(session.scalars(select(Company).order_by(Company.id)))


def company_settings(company: Company) -> Settings:
    """The .env settings with this company's Odoo, AI provider and keys on top."""
    return env_settings().model_copy(update={
        "odoo_url": company.odoo_url,
        "odoo_db": company.odoo_db,
        "odoo_api_key": decrypt(company.odoo_api_key_enc),
        "koti_webhook_secret": decrypt(company.webhook_secret_enc),
        "llm_provider": company.llm_provider,
        "llm_model": company.llm_model,
        "llm_fallback_model": company.llm_fallback_model,
        "llm_backup_provider": company.llm_backup_provider,
        "llm_backup_model": company.llm_backup_model,
        "gemini_api_key": decrypt(company.gemini_api_key_enc),
        "groq_api_key": decrypt(company.groq_api_key_enc),
    })


@contextmanager
def working_for(company: Company) -> Iterator[Company]:
    id_token = set_company_id(company.id)
    settings_token = _company_settings.set(company_settings(company))
    try:
        yield company
    finally:
        _company_settings.reset(settings_token)
        reset_company_id(id_token)


def create_company(slug: str, name: str, odoo_url: str, odoo_db: str, odoo_api_key: str | None,
                   webhook_secret: str, llm_provider: str, llm_model: str, llm_fallback_model: str | None,
                   llm_backup_provider: str | None, llm_backup_model: str | None,
                   gemini_api_key: str | None, groq_api_key: str | None) -> Company:
    with AdminSession() as session:
        if session.scalars(select(Company).where(Company.slug == slug)).first():
            raise CompanyError(f"Ya existe la empresa {slug!r}")
        company = Company(
            slug=slug, name=name, active=True, odoo_url=odoo_url, odoo_db=odoo_db,
            odoo_api_key_enc=encrypt(odoo_api_key), webhook_secret_enc=encrypt(webhook_secret),
            llm_provider=llm_provider, llm_model=llm_model, llm_fallback_model=llm_fallback_model,
            llm_backup_provider=llm_backup_provider, llm_backup_model=llm_backup_model,
            gemini_api_key_enc=encrypt(gemini_api_key), groq_api_key_enc=encrypt(groq_api_key),
        )
        session.add(company)
        session.commit()
        return company


def set_odoo_api_key(slug: str, api_key: str) -> None:
    with AdminSession() as session:
        company = session.scalars(select(Company).where(Company.slug == slug)).one()
        company.odoo_api_key_enc = encrypt(api_key)
        session.commit()
