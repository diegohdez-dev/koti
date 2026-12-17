"""Signed notices between Odoo and Koti (stage 6).

The contract shared with the Odoo module (repo koti-odoo, module koti_purchase):

    POST /webhooks/odoo
    X-Koti-Company: <company slug in Koti>   (stage 5: says whose secret checks the signature)
    X-Koti-Timestamp: <unix seconds>
    X-Koti-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>.<raw body>" with the shared secret>
    body: JSON, one of the events in app.api

Why each part:
- HMAC: only someone with the secret can produce the signature, and changing one byte of the
  body breaks it. The secret itself never travels.
- The timestamp is signed too and must be recent: a captured notice cannot be replayed later.
  Within that window, a replay hits the same idempotency key and is not processed twice.
- compare_digest: compares in constant time, so the answer time does not leak the signature.
"""

import hashlib
import hmac
import time

COMPANY_HEADER = "X-Koti-Company"
SIGNATURE_HEADER = "X-Koti-Signature"
TIMESTAMP_HEADER = "X-Koti-Timestamp"
MAX_AGE_SECONDS = 300


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify(secret: str, timestamp: str | None, signature: str | None, body: bytes,
           now: float | None = None) -> str | None:
    """None if the notice is authentic and recent; otherwise the reason, in Spanish."""
    if not timestamp or not signature:
        return "falta la firma"
    try:
        age = (now if now is not None else time.time()) - int(timestamp)
    except ValueError:
        return "marca de tiempo inválida"
    if abs(age) > MAX_AGE_SECONDS:
        return "aviso vencido (más de 5 minutos)"
    if not hmac.compare_digest(sign(secret, timestamp, body), signature):
        return "firma inválida"
    return None
