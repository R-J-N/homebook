"""Our code does the matching, date checks and maths. The AI never does either."""
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional

from api.dates import TIME_PERIODS, combine_kolkata, now_kolkata, parse_iso_date, period_to_time
from api.matching import match_entity

MAX_DAYS_AHEAD = 60  # a sanity window: catches both past dates and date-math mistakes
MONTH_PATTERN = re.compile(r"^\d{4}-\d{2}$")


def _clean_month(value: Optional[str]) -> Optional[str]:
    """The model is asked to leave this null unless she named a specific month, but it
    sometimes writes a relative word like "this month" instead. Never trust it blindly --
    a month filter that doesn't look like YYYY-MM would silently match nothing in SQL."""
    return value if value and MONTH_PATTERN.match(value) else None


def get_customers(conn) -> List[Dict[str, Any]]:
    return conn.execute("SELECT id, name, aliases FROM customers ORDER BY id").fetchall()


def get_products(conn) -> List[Dict[str, Any]]:
    return conn.execute(
        "SELECT id, name, aliases, unit, price FROM products WHERE active ORDER BY id"
    ).fetchall()


def resolve_order(raw: Dict[str, Any], today, customers: List[Dict[str, Any]], products: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Needed: customer, at least one item with a quantity, a due date. Ask for one missing thing at a time."""
    customer_name = raw.get("customer_name")
    if not customer_name:
        return {"ready": False, "question": "Who is this order for?"}

    cust_status, cust_rows = match_entity(customer_name, customers)
    if cust_status == "many":
        names = " or ".join(r["name"] for r in cust_rows)
        return {"ready": False, "question": f"Did you mean {names}?"}

    items_raw = raw.get("items") or []
    if not items_raw:
        return {"ready": False, "question": "What did she order?"}

    resolved_items = []
    for item in items_raw:
        said_product = item.get("product_name")
        p_status, p_rows = match_entity(said_product, products)
        if p_status == "none":
            return {
                "ready": False,
                "question": f'"{said_product}" is not in my product list. Which product did you mean?',
            }
        if p_status == "many":
            names = " or ".join(r["name"] for r in p_rows)
            return {"ready": False, "question": f"Which product did you mean: {names}?"}
        product = p_rows[0]
        qty = item.get("quantity") or 0
        if qty <= 0:
            return {"ready": False, "question": f"How many {product['name']} did she want?"}
        resolved_items.append({
            "product_id": product["id"],
            "product_name": product["name"],
            "quantity": qty,
            "unit_price": product["price"],
            "unit": product["unit"],
        })

    due_date_str = raw.get("due_date")
    due_date = parse_iso_date(due_date_str)
    if not due_date_str or due_date is None:
        return {"ready": False, "question": "Which day is this due?"}
    if due_date < today or (due_date - today).days > MAX_DAYS_AHEAD:
        return {"ready": False, "question": "That date doesn't look right. Which day did you mean?"}

    due_time = period_to_time(raw.get("time_period"))
    method = raw.get("method") or "pickup"
    total = sum(i["quantity"] * i["unit_price"] for i in resolved_items)

    if cust_status == "one":
        customer = cust_rows[0]
        resolved = {"customer_id": customer["id"], "customer_name": customer["name"], "new_customer_name": None}
    else:  # "none" -- offer to add a new customer on confirm
        resolved = {"customer_id": None, "customer_name": customer_name, "new_customer_name": customer_name}

    resolved.update({
        "items": resolved_items,
        "due_date": due_date.isoformat(),
        "due_time": due_time.isoformat(timespec="minutes"),
        "method": method,
        "total": total,
    })
    return {"ready": True, "resolved": resolved}


def resolve_reminder(raw: Dict[str, Any], today) -> Dict[str, Any]:
    text = raw.get("reminder_text")
    if not text:
        # Fall back to reformatting whatever items the model picked up -- not a new fact, just a reformat.
        parts = []
        for item in raw.get("items") or []:
            name = item.get("product_name")
            qty = item.get("quantity")
            if name and qty:
                parts.append(f"{qty} {name}")
            elif name:
                parts.append(name)
        text = ("Buy " + ", ".join(parts)) if parts else None
    if not text:
        return {"ready": False, "question": "What should I remind you about?"}

    due_date_str = raw.get("due_date")
    due_date = parse_iso_date(due_date_str)
    if not due_date_str or due_date is None:
        return {"ready": False, "question": "When should I remind you?"}
    if due_date < today or (due_date - today).days > MAX_DAYS_AHEAD:
        return {"ready": False, "question": "That date doesn't look right. When should I remind you?"}

    remind_at = combine_kolkata(due_date, period_to_time(raw.get("time_period")))
    return {"ready": True, "resolved": {"text": text, "remind_at": remind_at.isoformat()}}


def create_reminders_for_order(conn, order_id: int, customer_name: str, items, due_date, method: str) -> None:
    """One at 18:00 the evening before, one at 08:00 on the day. Skip any already past."""
    items_desc = ", ".join(f"{qty} {name}" for name, qty in items)
    text = f"{customer_name}: {items_desc} ({method})"
    now = now_kolkata()
    candidates = [
        combine_kolkata(due_date - timedelta(days=1), TIME_PERIODS["evening"]),
        combine_kolkata(due_date, TIME_PERIODS["morning"]),
    ]
    for remind_at in candidates:
        if remind_at > now:
            conn.execute(
                "INSERT INTO reminders (text, remind_at, order_id) VALUES (%s, %s, %s)",
                (text, remind_at, order_id),
            )


ASK_LIMIT = 20


def handle_ask(conn, raw: Dict[str, Any], customers: List[Dict[str, Any]], products: List[Dict[str, Any]]) -> Dict[str, Any]:
    question_type = raw.get("question_type")

    if question_type == "unpaid":
        customer_id = None
        if raw.get("customer_name"):
            status, rows = match_entity(raw["customer_name"], customers)
            if status == "many":
                names = " or ".join(r["name"] for r in rows)
                return {"type": "question", "question": f"Did you mean {names}?"}
            if status == "none":
                return {"type": "question", "question": f"I don't know a customer called \"{raw['customer_name']}\"."}
            customer_id = rows[0]["id"]

        rows = conn.execute(
            """
            SELECT o.id AS order_id, c.name AS customer_name,
                   SUM(oi.quantity * oi.unit_price) AS amount
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            JOIN order_items oi ON oi.order_id = o.id
            WHERE o.paid_at IS NULL AND o.status != 'cancelled'
              AND (%(customer_id)s::int IS NULL OR o.customer_id = %(customer_id)s)
            GROUP BY o.id, c.name
            ORDER BY o.due_date
            """,
            {"customer_id": customer_id},
        ).fetchall()
        return _format_answer("unpaid", rows)

    if question_type == "customer_total":
        status, rows = match_entity(raw.get("customer_name"), customers)
        if status == "none":
            return {"type": "question", "question": f"I don't know a customer called \"{raw.get('customer_name')}\"."}
        if status == "many":
            names = " or ".join(r["name"] for r in rows)
            return {"type": "question", "question": f"Did you mean {names}?"}
        customer = rows[0]
        month = _clean_month(raw.get("question_month"))
        order_rows = conn.execute(
            """
            SELECT o.id AS order_id, c.name AS customer_name,
                   SUM(oi.quantity * oi.unit_price) AS amount
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            JOIN order_items oi ON oi.order_id = o.id
            WHERE o.customer_id = %(customer_id)s AND o.status != 'cancelled'
              AND (%(month)s::text IS NULL OR to_char(o.due_date, 'YYYY-MM') = %(month)s)
            GROUP BY o.id, c.name
            ORDER BY o.due_date
            """,
            {"customer_id": customer["id"], "month": month},
        ).fetchall()
        return _format_answer("customer_total", order_rows)

    if question_type == "product_total":
        status, rows = match_entity(raw.get("question_product_name"), products)
        if status == "none":
            return {"type": "question", "question": f"I don't have \"{raw.get('question_product_name')}\" in my product list."}
        if status == "many":
            names = " or ".join(r["name"] for r in rows)
            return {"type": "question", "question": f"Did you mean {names}?"}
        product = rows[0]
        month = _clean_month(raw.get("question_month"))
        item_rows = conn.execute(
            """
            SELECT o.id AS order_id, c.name AS customer_name,
                   oi.quantity AS quantity, oi.quantity * oi.unit_price AS amount
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            JOIN order_items oi ON oi.order_id = o.id
            WHERE oi.product_id = %(product_id)s AND o.status != 'cancelled'
              AND (%(month)s::text IS NULL OR to_char(o.due_date, 'YYYY-MM') = %(month)s)
            ORDER BY o.due_date
            """,
            {"product_id": product["id"], "month": month},
        ).fetchall()
        quantity_total = sum(r["quantity"] for r in item_rows)
        answer = _format_answer("product_total", item_rows)
        answer["quantity_total"] = quantity_total
        answer["unit"] = product["unit"]
        answer["spoken"] = (
            f"{answer['total']} rupees, from {quantity_total} {product['unit']}, "
            f"across {len(item_rows)} order{'s' if len(item_rows) != 1 else ''}."
        )
        return answer

    return {
        "type": "question",
        "question": (
            "You can ask: who still has to pay me, how much did a customer buy, "
            "or how much of a product I sold."
        ),
    }


def _format_answer(answer_type: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = sum(r["amount"] for r in rows)
    shown = rows[:ASK_LIMIT]
    parts = [{"order_id": r["order_id"], "label": r["customer_name"], "amount": r["amount"]} for r in shown]
    order_ids = [r["order_id"] for r in shown]

    if answer_type == "unpaid":
        if not shown:
            spoken = "Nobody owes you anything right now."
        else:
            bits = ", ".join(f"{p['label']} owes {p['amount']}" for p in parts)
            spoken = f"{total} rupees. {bits}."
    else:  # customer_total
        n = len(shown)
        spoken = f"{total} rupees, from {n} order{'s' if n != 1 else ''}."

    if len(rows) > ASK_LIMIT:
        spoken += f" Showing {len(shown)} of {len(rows)} orders."

    return {"type": answer_type, "total": total, "parts": parts, "order_ids": order_ids, "spoken": spoken}
