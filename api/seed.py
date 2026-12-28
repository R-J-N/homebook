"""Made-up products, customers and starting orders, from docs/test-phrases.md.
Run: python3 -m api.seed
Safe to re-run: skips if customers already exist.
"""
from datetime import date

from api.db import get_conn
from api.process import create_reminders_for_order

PRODUCTS = [
    # name, aliases, unit, price
    ("Lime pickle", ["naranga achar"], "jar", 250),
    ("Garlic pickle", ["veluthulli achar"], "jar", 280),
    ("Sambar powder", ["sambar podi"], "pack", 180),
    ("Rasam powder", ["rasam podi"], "pack", 150),
]

CUSTOMERS = [
    # name, aliases
    ("Nair aunty", ["Mrs Nair"]),
    ("Suma", []),
    ("Rajan", []),
    ("Beena", []),
]

# Starting orders, matching docs/test-phrases.md. Due dates are the next
# occurrence of that day of month from when this was written (Dec 2026),
# which lands in Jan 2027 -- same as the doc's worked examples.
STARTING_ORDERS = [
    # customer_name, [(product_name, quantity)], due_date, method, paid
    ("Nair aunty", [("Lime pickle", 3)], date(2027, 1, 7), "pickup", False),
    ("Suma", [("Garlic pickle", 2)], date(2027, 1, 4), "delivery", True),
    ("Rajan", [("Sambar powder", 1)], date(2027, 1, 4), "pickup", False),
    ("Beena", [("Lime pickle", 2), ("Garlic pickle", 1)], date(2027, 1, 2), "delivery", True),
]


def run():
    with get_conn() as conn:
        existing = conn.execute("SELECT count(*) AS n FROM customers").fetchone()["n"]
        if existing:
            print(f"Already seeded ({existing} customers). Skipping.")
            return

        product_ids = {}
        for name, aliases, unit, price in PRODUCTS:
            row = conn.execute(
                "INSERT INTO products (name, aliases, unit, price) VALUES (%s, %s, %s, %s) RETURNING id",
                (name, aliases, unit, price),
            ).fetchone()
            product_ids[name] = row["id"]

        customer_ids = {}
        for name, aliases in CUSTOMERS:
            row = conn.execute(
                "INSERT INTO customers (name, aliases) VALUES (%s, %s) RETURNING id",
                (name, aliases),
            ).fetchone()
            customer_ids[name] = row["id"]

        for customer_name, items, due_date, method, paid in STARTING_ORDERS:
            said_parts = ", ".join(f"{qty} {prod}" for prod, qty in items)
            said_text = f"{said_parts} for {customer_name}, {method} on {due_date.day}"
            order_row = conn.execute(
                """
                INSERT INTO orders (customer_id, due_date, due_time, method, said_text, paid_at)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
                """,
                (
                    customer_ids[customer_name],
                    due_date,
                    "08:00",
                    method,
                    said_text,
                    due_date if paid else None,
                ),
            ).fetchone()
            order_id = order_row["id"]
            for prod_name, qty in items:
                conn.execute(
                    "INSERT INTO order_items (order_id, product_id, quantity, unit_price) "
                    "VALUES (%s, %s, %s, (SELECT price FROM products WHERE id = %s))",
                    (order_id, product_ids[prod_name], qty, product_ids[prod_name]),
                )
            create_reminders_for_order(conn, order_id, customer_name, items, due_date, method)

        conn.commit()
        print(f"Seeded {len(CUSTOMERS)} customers, {len(PRODUCTS)} products, {len(STARTING_ORDERS)} orders.")


if __name__ == "__main__":
    run()
