"""Self-service connection of an Odoo to Koti (stage 5): nobody at Koti approves anything.

The Odoo module (koti_purchase) sends, over HTTPS in production:
- where its Odoo is, its database name and its unique id (database.uuid);
- the API key of the "Koti" user the module just created (purchase rights only);
- the model the company chose from the catalog, and its own AI keys.

Why open registration is safe:
- Proof of control: Koti calls that Odoo back with that API key and asks who it is. Only an
  administrator of that Odoo can create a key that answers, and the answer must carry the
  same database id. Nobody can register, or take over, an Odoo that is not theirs.
- BYOK: every AI call is paid with the company's own keys, checked before anything is created.
- Limits: a few attempts per address per hour; addresses of private networks are refused in
  production (otherwise Koti could be used to probe its own network: SSRF).
"""

import ipaddress
import re
import secrets
import socket
import time
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass
from urllib.parse import urlparse

from pydantic import BaseModel, Field
from sqlalchemy import select

from app import jobs
from app.catalog import BY_ID, KeyError_, check_keys
from app.config import env_settings
from app.crypto import encrypt
from app.db import AdminSession, Company, SessionLocal
from app.odoo_client import OdooClient, OdooError


class RegisterRequest(BaseModel):
    odoo_url: str = Field(description="How Koti reaches this Odoo")
    db: str
    db_uuid: str
    company_name: str
    odoo_api_key: str
    model_id: str  # an id from the catalog
    ai_keys: dict[str, str] = Field(default_factory=dict)  # provider -> key


@dataclass
class Registered:
    slug: str
    webhook_secret: str
    reconnected: bool
    name: str


class OnboardingError(ValueError):
    """A refusal the person in Odoo can act on (message in Spanish)."""


# --- limits -----------------------------------------------------------------------------

MAX_ATTEMPTS_PER_HOUR = 10
_attempts: dict[str, deque] = defaultdict(deque)


def check_rate(address: str, now: float | None = None) -> None:
    """In memory: enough for one server. Several servers would keep this in PostgreSQL or Redis."""
    now = now or time.time()
    window = _attempts[address]
    while window and now - window[0] > 3600:
        window.popleft()
    if len(window) >= MAX_ATTEMPTS_PER_HOUR:
        raise OnboardingError("Demasiados intentos de conexión desde esta dirección; espera una hora.")
    window.append(now)


def check_url(url: str, allow_private: bool) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise OnboardingError("La dirección de Odoo debe empezar con http:// o https://")
    if allow_private:
        return  # development: Odoo runs on this machine or in Docker
    if parsed.scheme != "https":
        raise OnboardingError("La dirección de Odoo debe usar https://")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parsed.hostname, parsed.port or 443)}
    except socket.gaierror as exc:
        raise OnboardingError(f"No se encontró el servidor {parsed.hostname}") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise OnboardingError("La dirección de Odoo apunta a una red privada: Koti no puede usarla")


# --- registration -----------------------------------------------------------------------

def register(request: RegisterRequest, client_address: str) -> Registered:
    settings = env_settings()
    check_rate(client_address)
    choice = BY_ID.get(request.model_id)
    if choice is None:
        raise OnboardingError("Ese modelo no está en el catálogo de Koti.")
    check_url(request.odoo_url, settings.koti_allow_private_odoo)

    # 1. Proof of control: that Odoo, with that key, says it is that database.
    try:
        odoo = OdooClient(request.odoo_url, request.db, request.odoo_api_key, timeout=20)
        identity = odoo.call("purchase.order", "koti_identity")
    except (OdooError, OSError) as exc:
        raise OnboardingError(
            f"Koti no pudo entrar a tu Odoo en {request.odoo_url} ({exc}). Revisa que esa dirección sea accesible "
            "desde internet; un técnico puede cambiarla en «Dirección de este Odoo» (modo desarrollador).") from exc
    if identity.get("db_uuid") != request.db_uuid or identity.get("db") != request.db:
        raise OnboardingError(
            f"En {request.odoo_url} responde otro Odoo, no este. Un técnico debe corregir «Dirección de este Odoo» "
            "(modo desarrollador).")
    if not identity.get("purchase_user"):
        raise OnboardingError("El usuario Koti necesita el permiso Compras / Usuario.")

    # 2. BYOK: the company's keys work and can use the chosen model.
    try:
        check_keys(choice, request.ai_keys, settings.embedding_model)
    except KeyError_ as exc:
        raise OnboardingError(f"Clave de IA: {exc}.") from exc

    # 3. Create the company, or update it if this Odoo was connected before.
    secret = secrets.token_urlsafe(32)  # a new one on every connection: the old one stops working
    keys = {p: request.ai_keys.get(p) for p in choice.keys + choice.optional_keys}
    keys = {p: keys.get(p) for p in ("gemini", "groq")}  # a key for a provider it does not use is not kept
    with AdminSession() as session:
        company = session.scalars(select(Company).where(Company.odoo_db_uuid == request.db_uuid)).first()
        reconnected = company is not None
        if company is None:
            company = Company(slug=_new_slug(session, request.company_name), odoo_db_uuid=request.db_uuid)
            session.add(company)
        company.name = request.company_name[:255]
        company.active = True
        company.odoo_url, company.odoo_db = request.odoo_url, request.db
        company.odoo_api_key_enc = encrypt(request.odoo_api_key)
        company.webhook_secret_enc = encrypt(secret)
        company.llm_provider, company.llm_model = choice.provider, choice.model
        company.llm_fallback_model = choice.fallback_model
        # Another provider as backup only if the company gave a key for it
        other = next((p for p in ("gemini", "groq") if p != choice.provider and keys.get(p)), None)
        company.llm_backup_provider = other
        company.llm_backup_model = {"gemini": "gemini-3.6-flash", "groq": "openai/gpt-oss-120b"}.get(other)
        company.gemini_api_key_enc, company.groq_api_key_enc = encrypt(keys["gemini"]), encrypt(keys["groq"])
        session.commit()
        slug, company_id = company.slug, company.id

    # 4. First sync of the history and products, in the background.
    with SessionLocal() as session:
        jobs.enqueue(session, "sync", f"sync:{request.db_uuid}:{int(time.time())}",
                     {"db": request.db, "reason": "conexión"}, company_id=company_id)
    return Registered(slug=slug, webhook_secret=secret, reconnected=reconnected, name=request.company_name)


def disconnect(company_id: int) -> None:
    """The company left: its keys are erased, its data stays (hidden by Row-Level Security)."""
    with AdminSession() as session:
        company = session.get(Company, company_id)
        company.active = False
        company.odoo_api_key_enc = company.webhook_secret_enc = None
        company.gemini_api_key_enc = company.groq_api_key_enc = None
        session.commit()


def _new_slug(session, name: str) -> str:
    base = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:30] or "empresa"
    while True:
        slug = f"{base}-{secrets.token_hex(2)}"  # names can repeat between companies; slugs cannot
        if not session.scalars(select(Company).where(Company.slug == slug)).first():
            return slug
