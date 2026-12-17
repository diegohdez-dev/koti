"""Minimal client for Odoo's external JSON-2 API (Odoo 19+).

Every call is an HTTP POST to /json/2/<model>/<method> with:
- Authorization: bearer <API key>   (the key also identifies the user)
- X-Odoo-Database: <db>             (needed when the server hosts several databases)
"""

import httpx

from app.config import Settings


class OdooError(RuntimeError):
    pass


class OdooClient:
    def __init__(self, url: str, db: str, api_key: str, timeout: float = 30.0):
        self._http = httpx.Client(
            base_url=f"{url.rstrip('/')}/json/2",
            headers={
                "Authorization": f"bearer {api_key}",
                "X-Odoo-Database": db,
                "Content-Type": "application/json",
            },
            timeout=timeout,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "OdooClient":
        if not settings.odoo_api_key or settings.odoo_api_key.startswith("your-"):
            raise OdooError("Falta ODOO_API_KEY en .env (créala en Odoo: Preferencias > Seguridad de la cuenta)")
        return cls(settings.odoo_url, settings.odoo_db, settings.odoo_api_key)

    def call(self, model: str, method: str, **params):
        try:
            response = self._http.post(f"/{model}/{method}", json=params)
        except httpx.HTTPError as exc:
            raise OdooError(f"No se pudo conectar con Odoo: {exc}") from exc
        if response.status_code != 200:
            try:
                message = response.json().get("message", response.text)
            except ValueError:
                message = response.text
            raise OdooError(f"Odoo respondió {response.status_code} en {model}.{method}: {message[:300]}")
        return response.json()

    def search_read(self, model: str, domain: list, fields: list[str], order: str | None = None) -> list[dict]:
        params = {"domain": domain, "fields": fields}
        if order:
            params["order"] = order
        return self.call(model, "search_read", **params)
