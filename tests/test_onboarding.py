"""Stage 5: self-service connection from Odoo (proof of control + the company's own keys)."""

import uuid

import pytest
from sqlalchemy import delete, select

from app import onboarding
from app.catalog import KeyError_
from app.crypto import decrypt
from app.db import AdminSession, Company, Job
from app.onboarding import OnboardingError, RegisterRequest, check_rate, check_url

try:
    from app.db import init_db
    init_db()
    DB_OK = True
except Exception:  # noqa: BLE001
    DB_OK = False


def request(**changes) -> RegisterRequest:
    values = dict(odoo_url="http://localhost:8075", db="odoo_prueba", db_uuid=f"uuid-{uuid.uuid4().hex}",
                  company_name="Ferretería Ñandú S.A.", odoo_api_key="clave-odoo", model_id="groq:openai/gpt-oss-120b",
                  ai_keys={"groq": "gsk_x", "gemini": "AIza_x"})
    return RegisterRequest(**{**values, **changes})


@pytest.fixture
def fake_world(monkeypatch):
    """An Odoo that answers koti_identity, and providers that accept any key."""
    world = {"identity": None, "bad_key": None}

    class FakeOdoo:
        def __init__(self, url, db, key, timeout=20):
            self.key = key

        def call(self, model, method, **kw):
            return world["identity"]

    def check_keys(choice, keys, embedding_model):
        for provider in choice.keys + tuple(p for p in choice.optional_keys if keys.get(p)):
            if not keys.get(provider) or provider == world["bad_key"]:
                raise KeyError_(f"la clave de {provider} no es válida")

    monkeypatch.setattr(onboarding, "OdooClient", FakeOdoo)
    monkeypatch.setattr(onboarding, "check_keys", check_keys)
    monkeypatch.setattr(onboarding, "env_settings", lambda: type("S", (), {
        "koti_allow_private_odoo": True, "embedding_model": "gemini-embedding-2"})())
    onboarding._attempts.clear()
    created: list[str] = []
    yield world, created
    with AdminSession() as session:
        ids = session.scalars(select(Company.id).where(Company.odoo_db_uuid.in_(created))).all()
        session.execute(delete(Job).where(Job.company_id.in_(ids)))
        session.execute(delete(Company).where(Company.id.in_(ids)))
        session.commit()


def identity_for(req, purchase_user=True):
    return {"db": req.db, "db_uuid": req.db_uuid, "company": req.company_name, "purchase_user": purchase_user}


@pytest.mark.skipif(not DB_OK, reason="PostgreSQL no disponible")
def test_an_odoo_connects_by_itself_and_reconnects_with_a_new_secret(fake_world):
    world, created = fake_world
    req = request()
    world["identity"] = identity_for(req)
    created.append(req.db_uuid)

    first = onboarding.register(req, "1.2.3.4")
    assert first.slug.startswith("ferreteria-nandu-s-a-") and not first.reconnected
    with AdminSession() as session:
        company = session.scalars(select(Company).where(Company.odoo_db_uuid == req.db_uuid)).one()
        assert (company.llm_provider, company.llm_model) == ("groq", "openai/gpt-oss-120b")
        assert company.groq_api_key_enc != "gsk_x" and decrypt(company.groq_api_key_enc) == "gsk_x"  # encrypted
        assert session.scalars(select(Job).where(Job.company_id == company.id, Job.kind == "sync")).first()

    again = onboarding.register(req.model_copy(update={"model_id": "gemini:gemini-3.8-flash"}), "1.2.3.4")
    assert again.reconnected and again.slug == first.slug          # same Odoo, same company
    assert again.webhook_secret != first.webhook_secret             # the old secret stops working


@pytest.mark.skipif(not DB_OK, reason="PostgreSQL no disponible")
def test_an_odoo_cannot_register_as_another(fake_world):
    world, _ = fake_world
    req = request()
    world["identity"] = {**identity_for(req), "db_uuid": "uuid-de-otra-empresa"}
    with pytest.raises(OnboardingError, match="responde otro Odoo"):
        onboarding.register(req, "1.2.3.4")


@pytest.mark.skipif(not DB_OK, reason="PostgreSQL no disponible")
def test_refusals_the_admin_can_act_on(fake_world):
    world, _ = fake_world
    req = request()
    world["identity"] = identity_for(req, purchase_user=False)
    with pytest.raises(OnboardingError, match="Compras / Usuario"):
        onboarding.register(req, "1.2.3.4")
    world["identity"], world["bad_key"] = identity_for(req), "gemini"
    with pytest.raises(OnboardingError, match="gemini no es válida"):
        onboarding.register(req, "1.2.3.4")
    with pytest.raises(OnboardingError, match="catálogo"):
        onboarding.register(request(model_id="openai:gpt-9"), "1.2.3.4")


def test_rate_limit_per_address():
    onboarding._attempts.clear()
    for i in range(onboarding.MAX_ATTEMPTS_PER_HOUR):
        check_rate("5.6.7.8", now=1000 + i)
    with pytest.raises(OnboardingError, match="Demasiados"):
        check_rate("5.6.7.8", now=1100)
    check_rate("5.6.7.8", now=1000 + 3601 + onboarding.MAX_ATTEMPTS_PER_HOUR)  # an hour later: allowed again


def test_private_addresses_are_refused_in_production():
    for url in ["https://localhost:8069", "https://127.0.0.1", "https://192.168.1.10", "https://10.0.0.5"]:
        with pytest.raises(OnboardingError):
            check_url(url, allow_private=False)
    with pytest.raises(OnboardingError, match="https"):
        check_url("http://odoo.example.com", allow_private=False)
    with pytest.raises(OnboardingError):
        check_url("file:///etc/passwd", allow_private=True)
    check_url("http://host.docker.internal:8075", allow_private=True)  # development


def test_groq_is_optional_backup_with_gemini_and_required_when_chosen(monkeypatch):
    from app import catalog

    checked = []
    monkeypatch.setattr(catalog, "available_models", lambda p, k: checked.append(p) or {
        "gemini": {"gemini-3.8-flash", "gemini-embedding-2"}, "groq": {"openai/gpt-oss-120b"}}[p])
    gemini, groq = catalog.BY_ID["gemini:gemini-3.8-flash"], catalog.BY_ID["groq:openai/gpt-oss-120b"]

    catalog.check_keys(gemini, {"gemini": "g"}, "gemini-embedding-2")  # no backup: fine
    assert checked == ["gemini"]
    catalog.check_keys(gemini, {"gemini": "g", "groq": "q"}, "gemini-embedding-2")  # backup given: checked too
    assert checked[-2:] == ["gemini", "groq"]
    with pytest.raises(KeyError_, match="Google Gemini"):  # the Gemini key is always required
        catalog.check_keys(groq, {"groq": "q"}, "gemini-embedding-2")
