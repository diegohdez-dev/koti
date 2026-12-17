"""Stage 6: the signed notices and the API that receives them."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import api
from app.webhooks import COMPANY_HEADER, SIGNATURE_HEADER, TIMESTAMP_HEADER, sign, verify

SECRET = "secreto-de-prueba"


def test_signature_matches_the_odoo_module():
    # The same vector is in koti-odoo (koti_purchase/tests/test_koti.py): both sides sign alike.
    assert sign(SECRET, "1765000000", b'{"event":"compare.requested","db":"x"}') == \
        "sha256=a70467df323ff1005b59d6ef1629b9be62a9c7faa3265d307424ee10dc8862de"


def test_verify_rejects_tampering_old_notices_and_missing_signatures():
    body, ts = b'{"a":1}', "1765000000"
    good = sign(SECRET, ts, body)
    assert verify(SECRET, ts, good, body, now=1765000010) is None
    assert verify(SECRET, ts, good, b'{"a":2}', now=1765000010) == "firma inválida"
    assert verify("otro", ts, good, body, now=1765000010) == "firma inválida"
    assert verify(SECRET, ts, good, body, now=1765000000 + 301) == "aviso vencido (más de 5 minutos)"
    assert verify(SECRET, None, None, body) == "falta la firma"


class FakeCompany:
    def __init__(self, id_, slug, db, secret):
        self.id, self.slug, self.db, self.secret = id_, slug, db, secret


COMPANIES = {"empresa-a": FakeCompany(1, "empresa-a", "quote_comparator", SECRET),
             "empresa-b": FakeCompany(2, "empresa-b", "koti_empresa_b", "secreto-de-b")}


@pytest.fixture
def client(monkeypatch):
    from app.companies import CompanyError
    from app.config import env_settings

    def get_company(slug):
        if slug not in COMPANIES:
            raise CompanyError(slug)
        return COMPANIES[slug]

    monkeypatch.setattr(api, "get_company", get_company)
    monkeypatch.setattr(api, "company_settings", lambda c: env_settings().model_copy(
        update={"koti_webhook_secret": c.secret, "odoo_db": c.db}))
    known: dict[str, int] = {}
    enqueued_for: list[int] = []

    class FakeJob:
        def __init__(self, id_):
            self.id, self.status = id_, "queued"

    def enqueue(session, kind, key, payload, company_id):  # what the unique key does in PostgreSQL
        enqueued_for.append(company_id)
        created = key not in known
        known.setdefault(key, len(known) + 1)
        return FakeJob(known[key]), created

    monkeypatch.setattr(api.jobs, "enqueue", enqueue)
    monkeypatch.setattr(api, "SessionLocal", lambda: _NullSession())
    test_client = TestClient(api.app)
    test_client.enqueued_for = enqueued_for
    return test_client


class _NullSession:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def post(client, payload, secret=SECRET, timestamp=None, company="empresa-a"):
    body = json.dumps(payload).encode()
    ts = timestamp or str(int(time.time()))
    return client.post("/webhooks/odoo", content=body, headers={
        COMPANY_HEADER: company, TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign(secret, ts, body)})


ATTACHED = {"event": "attachment.created", "db": "quote_comparator", "attachment_id": 41, "order_id": 16, "checksum": "abc"}


def test_same_notice_twice_is_one_job(client):
    first, second = post(client, ATTACHED), post(client, ATTACHED)
    assert first.status_code == 202 and first.json()["duplicate"] is False
    assert second.status_code == 200 and second.json() == {**first.json(), "duplicate": True}


def test_new_content_in_the_same_attachment_is_new_work(client):
    assert post(client, ATTACHED).json()["job_id"] != post(client, {**ATTACHED, "checksum": "otro"}).json()["job_id"]


def test_double_click_is_one_comparison(client):
    click = {"event": "compare.requested", "db": "quote_comparator", "group_id": 3, "order_id": 16,
             "attachments": [{"id": 41, "checksum": "a"}, {"id": 42, "checksum": "b"}]}
    reordered = {**click, "order_id": 17, "attachments": list(reversed(click["attachments"]))}
    assert post(client, click).json()["job_id"] == post(client, reordered).json()["job_id"]
    more_pdfs = {**click, "attachments": click["attachments"] + [{"id": 43, "checksum": "c"}]}
    assert post(client, more_pdfs).json()["duplicate"] is False


def test_bad_signature_old_notice_and_unknown_database_are_rejected(client):
    assert post(client, ATTACHED, secret="otro").status_code == 401
    assert post(client, ATTACHED, timestamp=str(int(time.time()) - 600)).status_code == 401
    assert post(client, {**ATTACHED, "db": "otra_base"}).status_code == 403
    assert post(client, {"event": "otra.cosa", "db": "quote_comparator"}).status_code == 422


def test_a_company_cannot_send_notices_as_another(client):
    # Stage 5 "romperlo": company A signs with its own secret but says it is company B
    assert post(client, ATTACHED, secret=SECRET, company="empresa-b").status_code == 401
    # B, correctly signed, about A's Odoo database: rejected too
    assert post(client, ATTACHED, secret="secreto-de-b", company="empresa-b").status_code == 403
    # unknown company: the same answer as a bad signature (names are not revealed)
    assert post(client, ATTACHED, company="no-existe").json() == {"detail": "empresa desconocida o firma inválida"}


def test_jobs_are_stamped_with_the_signing_company(client):
    post(client, ATTACHED)
    post(client, {**ATTACHED, "db": "koti_empresa_b"}, secret="secreto-de-b", company="empresa-b")
    assert client.enqueued_for == [1, 2]
