"""Activate MXN in the Odoo test database and give it an example exchange rate.

Uses Odoo's external JSON-2 API (same client as the app). Safe to run twice: it only
creates the rate if MXN has none for that date.

    .venv\\Scripts\\python scripts\\setup_odoo_currency.py [rate]

The rate is how many MXN equal 1 USD (the test company's currency). The default, 18.00,
is an example value for testing, not a real market rate.
"""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.companies import company_from_argv, working_for  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.odoo_client import OdooClient  # noqa: E402

EXAMPLE_RATE = 18.00


def main() -> None:
    rate = float(sys.argv[1]) if len(sys.argv) > 1 else EXAMPLE_RATE
    odoo = OdooClient.from_settings(get_settings())

    [mxn] = odoo.call("res.currency", "search_read", domain=[("name", "=", "MXN")],
                      fields=["active"], context={"active_test": False})
    if not mxn["active"]:
        odoo.call("res.currency", "write", ids=[mxn["id"]], vals={"active": True})
        print("MXN activada.")

    today = date.today().isoformat()
    existing = odoo.search_read("res.currency.rate", [("currency_id", "=", mxn["id"]), ("name", "=", today)], ["rate"])
    if existing:
        print(f"MXN ya tiene tipo de cambio para {today}: {existing[0]['rate']} MXN por USD.")
    else:
        odoo.call("res.currency.rate", "create", vals_list=[{"currency_id": mxn["id"], "name": today, "rate": rate}])
        print(f"Tipo de cambio creado: {rate} MXN por USD ({today}).")

    [check] = odoo.search_read("res.currency", [("id", "=", mxn["id"])], ["rate", "inverse_rate"])
    print(f"Odoo dice: 1 USD = {check['rate']} MXN; 1 MXN = {check['inverse_rate']:.6f} USD")


if __name__ == "__main__":
    with working_for(company_from_argv(sys.argv)):  # stage 5: python ... --company empresa-b
        main()
