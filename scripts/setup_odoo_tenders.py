"""Stage 6: put the three purchase requests in Odoo as groups of alternative RFQs.

In Odoo 19 a call for tenders is a group of alternative RFQs (purchase.order.group): one
RFQ per vendor, all for the same products, compared with "Compare Product Lines". This
script creates, in the ODOO_DB database only:
- the fictional vendors that do not exist yet;
- for each request (SC-2026-014, -015, -016) one draft RFQ per vendor that sent a quote,
  with the requested products and quantities (price 0: the vendor's quote fills it), all
  in one group and with the request reference in "Source document" (origin).

With --attach it also attaches each vendor's PDF to its RFQ. Do that once the connector
module and the service are running: attaching is what triggers the automatic extraction.

    .venv\\Scripts\\python scripts\\setup_odoo_tenders.py
    .venv\\Scripts\\python scripts\\setup_odoo_tenders.py --attach
    .venv\\Scripts\\python scripts\\setup_odoo_tenders.py --company empresa-b --only SC-2026-016 --attach

Idempotent: running it again creates nothing that already exists.
"""

import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.companies import company_from_argv, working_for  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.odoo_client import OdooClient  # noqa: E402
from generate_sample_quotes import OUTPUT_DIR, QUOTES, REQUEST_REF  # noqa: E402

# What the buyer asked for in each request (Odoo product name, quantity).
REQUESTS = {
    "SC-2026-014": [("Steel sheet 2 mm", 50), ("Hex bolt 1/2 in", 2000), ("Nitrile gloves (box of 100)", 100)],
    "SC-2026-015": [("Packing tape 48 mm", 500), ("PVC flange 2 in", 150)],
    "SC-2026-016": [("Hex bolt 1/2 in", 3000), ("Nitrile gloves (box of 100)", 80)],
}


def vendor_id(odoo: OdooClient, name: str) -> int:
    found = odoo.search_read("res.partner", [("name", "=", name)], ["id"])
    if found:
        return found[0]["id"]
    [new_id] = odoo.call("res.partner", "create", vals_list=[{"name": name, "is_company": True, "supplier_rank": 1}])
    print(f"  proveedor nuevo: {name} (#{new_id})")
    return new_id


def main(attach: bool) -> None:
    odoo = OdooClient.from_settings(get_settings())
    products = {p["name"]: p["id"] for p in odoo.search_read("product.product", [("purchase_ok", "=", True)], ["name"])}

    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    for request, lines in REQUESTS.items():
        if only and request != only:
            continue
        quotes = [q for q in QUOTES if q.get("request", REQUEST_REF) == request]
        print(f"\n{request}: {len(quotes)} proveedores")
        orders = []
        for quote in quotes:
            partner = vendor_id(odoo, quote["vendor"])
            existing = odoo.search_read("purchase.order", [("origin", "=", request), ("partner_id", "=", partner),
                                                           ("state", "!=", "cancel")], ["id", "name"])
            if existing:
                order = existing[0]
            else:
                [new_id] = odoo.call("purchase.order", "create", vals_list=[{
                    "partner_id": partner,
                    "origin": request,
                    "order_line": [(0, 0, {"product_id": products[name], "product_qty": qty, "price_unit": 0})
                                   for name, qty in lines],
                }])
                order = odoo.search_read("purchase.order", [("id", "=", new_id)], ["id", "name"])[0]
                print(f"  RFQ {order['name']} para {quote['vendor']}")
            orders.append((order, quote))

        ids = [o["id"] for o, _ in orders]
        groups = {r["purchase_group_id"][0] for r in odoo.search_read("purchase.order", [("id", "in", ids)],
                                                                       ["purchase_group_id"]) if r["purchase_group_id"]}
        if len(groups) != 1:
            [group] = odoo.call("purchase.order.group", "create", vals_list=[{}])
            odoo.call("purchase.order", "write", ids=ids, vals={"purchase_group_id": group})
            print(f"  {len(ids)} RFQ agrupadas como alternativas")

        if attach:
            for order, quote in orders:
                if odoo.search_read("ir.attachment", [("res_model", "=", "purchase.order"), ("res_id", "=", order["id"]),
                                                      ("name", "=", quote["file"])], ["id"]):
                    continue
                pdf = (OUTPUT_DIR / quote["file"]).read_bytes()
                odoo.call("ir.attachment", "create", vals_list=[{
                    "name": quote["file"], "datas": base64.b64encode(pdf).decode(), "mimetype": "application/pdf",
                    "res_model": "purchase.order", "res_id": order["id"],
                }])
                print(f"  adjunto {quote['file']} en {order['name']}")


if __name__ == "__main__":
    with working_for(company_from_argv(sys.argv)):  # stage 5: python ... --company empresa-b
        main(attach="--attach" in sys.argv)
