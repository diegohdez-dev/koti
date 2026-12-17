"""Seed the Odoo test database with sample purchase data.

Creates fictional vendors, products and received purchase orders, some of them
delivered late, so later stages can measure vendor reliability.

Run it inside the Odoo container with `odoo shell` (see README.md). It uses the
`env` object that `odoo shell` provides, and refuses to run twice.
"""

from datetime import datetime, timedelta

# The project was called quote-comparator: the mark stays, it is how the demo databases
# already seeded are recognized (changing it would seed them twice).
SEED_MARK = "quote-comparator-seed"
TODAY = datetime.now().replace(hour=15, minute=0, second=0, microsecond=0)

VENDORS = [
    # (name, reliability profile, used only to explain the data)
    ("Metales Vértice", "always on time"),
    ("Insumos Brújula", "usually late"),
    ("Ferretería La Tuerca Feliz", "mixed"),
    ("Distribuidora Nébula", "has an overdue open order"),
]

PRODUCTS = [
    # (name, default cost)
    ("Hex bolt 1/2 in", 0.35),
    ("Steel sheet 2 mm", 48.00),
    ("Nitrile gloves (box of 100)", 9.50),
    ("Packing tape 48 mm", 2.10),
    ("PVC flange 2 in", 6.80),
]

# (vendor, product, qty, unit price, ordered N days ago, lead time in days,
#  delivery delay in days or None if not received yet)
ORDERS = [
    ("Metales Vértice", "Steel sheet 2 mm", 40, 47.50, 150, 10, 0),
    ("Metales Vértice", "Hex bolt 1/2 in", 2000, 0.33, 120, 7, -1),
    ("Metales Vértice", "Steel sheet 2 mm", 25, 48.20, 75, 10, 0),
    ("Metales Vértice", "Hex bolt 1/2 in", 1500, 0.34, 30, 7, 0),
    ("Insumos Brújula", "Nitrile gloves (box of 100)", 60, 8.90, 140, 5, 9),
    ("Insumos Brújula", "Packing tape 48 mm", 300, 1.95, 100, 5, 0),
    ("Insumos Brújula", "Nitrile gloves (box of 100)", 80, 8.70, 60, 5, 12),
    ("Insumos Brújula", "Steel sheet 2 mm", 30, 44.00, 35, 10, 4),
    ("Ferretería La Tuerca Feliz", "PVC flange 2 in", 120, 6.50, 110, 6, 0),
    ("Ferretería La Tuerca Feliz", "Hex bolt 1/2 in", 1000, 0.36, 70, 4, 2),
    ("Ferretería La Tuerca Feliz", "Packing tape 48 mm", 200, 2.05, 25, 4, 0),
    ("Distribuidora Nébula", "PVC flange 2 in", 80, 6.95, 90, 8, 0),
    ("Distribuidora Nébula", "Nitrile gloves (box of 100)", 50, 9.20, 20, 7, None),
]

# Stage 5: company B gets a different history on purpose, so the same quotes can lead to a
# different recommendation. There Vértice and Brújula swap places: Brújula is the reliable one.
# Run with the line  SEED_VARIANT = "b"  before this script (see README.md).
if globals().get("SEED_VARIANT") == "b":
    _swap = {"Metales Vértice": "Insumos Brújula", "Insumos Brújula": "Metales Vértice"}
    ORDERS = [(_swap.get(v, v), *rest) for v, *rest in ORDERS]


def seed(env):
    if env["purchase.order"].search_count([("origin", "=", SEED_MARK)]):
        print("Seed data already exists; nothing to do.")
        return

    vendors = {
        name: env["res.partner"].create({"name": name, "is_company": True, "supplier_rank": 1})
        for name, _profile in VENDORS
    }
    products = {
        name: env["product.product"].create({
            "name": name,
            "type": "consu",
            "is_storable": True,
            "purchase_ok": True,
            "standard_price": cost,
        })
        for name, cost in PRODUCTS
    }

    for vendor, product, qty, price, days_ago, lead_days, delay in ORDERS:
        ordered_at = TODAY - timedelta(days=days_ago)
        planned_at = ordered_at + timedelta(days=lead_days)

        order = env["purchase.order"].create({
            "partner_id": vendors[vendor].id,
            "origin": SEED_MARK,
            "order_line": [(0, 0, {
                "product_id": products[product].id,
                "product_qty": qty,
                "price_unit": price,
                "date_planned": planned_at,
            })],
        })
        order.button_confirm()
        order.write({"date_order": ordered_at, "date_approve": ordered_at})

        if delay is None:
            continue  # still waiting for this delivery

        received_at = planned_at + timedelta(days=delay)
        for picking in order.picking_ids:
            for move in picking.move_ids:
                move.quantity = move.product_uom_qty
                move.picked = True
            picking._action_done()
            picking.write({"date_done": received_at})
            picking.move_ids.write({"date": received_at})
            picking.move_ids.move_line_ids.write({"date": received_at})

    env.cr.commit()
    print(f"Created {len(vendors)} vendors, {len(products)} products and {len(ORDERS)} purchase orders.")


seed(env)  # noqa: F821 - `env` is provided by `odoo shell`
