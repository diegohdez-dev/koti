"""Connect this service with an Odoo database (stage 6).

The module's code lives in its own repo (koti-odoo) and is copied to Odoo's addons folder
by that repo's deploy script. This step, run from here because the secret
lives in this service's .env:
1. (stage 5) uses the company's own API key and signing secret, stored encrypted in Koti;
2. installs koti_purchase in the database of ODOO_DB, or updates it if it is installed;
3. tells the module where this service is and gives it the secret (system parameters).
"""

from collections.abc import Iterator

from app.config import Settings
from app.odoo_client import OdooClient, OdooError

MODULE = "koti_purchase"


def connect_odoo(settings: Settings, company_slug: str) -> Iterator[str]:
    """Stage 5: settings are the company's own (app.companies.working_for); so is the secret."""
    if not settings.odoo_api_key:
        raise OdooError(f"La empresa {company_slug} no tiene API key de Odoo: "
                        f"python -m app.cli company set-odoo-key --slug {company_slug}")
    if not settings.koti_webhook_secret:
        raise OdooError(f"La empresa {company_slug} no tiene secreto de firma")
    odoo = OdooClient.from_settings(settings)
    odoo.call("ir.module.module", "update_list")  # so Odoo sees a module just copied to addons
    found = odoo.search_read("ir.module.module", [("name", "=", MODULE)], ["state", "latest_version"])
    if not found:
        raise OdooError(f"Odoo no encuentra el módulo {MODULE}. Cópialo primero a la carpeta de addons "
                        "(desde el repositorio koti-odoo: python scripts/deploy.py).")
    module = found[0]
    if module["state"] == "installed":
        odoo.call("ir.module.module", "button_immediate_upgrade", ids=[module["id"]])
        yield f"{MODULE} actualizado en la base {settings.odoo_db}."
    else:
        odoo.call("ir.module.module", "button_immediate_install", ids=[module["id"]])
        yield f"{MODULE} instalado en la base {settings.odoo_db}."

    odoo.call("ir.config_parameter", "set_param", key="koti.service_url", value=settings.koti_url_for_odoo)
    odoo.call("ir.config_parameter", "set_param", key="koti.webhook_secret", value=settings.koti_webhook_secret)
    odoo.call("ir.config_parameter", "set_param", key="koti.company", value=company_slug)
    yield (f"Odoo ({settings.odoo_db}) enviará los avisos a {settings.koti_url_for_odoo} como la empresa "
           f"{company_slug}, firmados con su propio secreto.")
