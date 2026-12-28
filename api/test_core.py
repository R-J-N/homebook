"""Tests for date handling, order totals, name matching, and the three question types.
Run: python3 -m unittest api.test_core -v
"""
import unittest
from datetime import date, time

from api.dates import format_full_date, parse_iso_date, period_to_time
from api.db import get_conn
from api.matching import match_entity
from api.process import handle_ask, resolve_order, resolve_reminder


class DateHandling(unittest.TestCase):
    def test_format_full_date_reads_back_weekday_and_month(self):
        self.assertEqual(format_full_date(date(2027, 1, 7)), "Thursday, 7 January")

    def test_parse_iso_date_valid(self):
        self.assertEqual(parse_iso_date("2027-01-07"), date(2027, 1, 7))

    def test_parse_iso_date_invalid_or_missing(self):
        self.assertIsNone(parse_iso_date(None))
        self.assertIsNone(parse_iso_date(""))
        self.assertIsNone(parse_iso_date("not a date"))

    def test_period_to_time_defaults_to_morning(self):
        self.assertEqual(period_to_time(None), time(8, 0))
        self.assertEqual(period_to_time("afternoon"), time(14, 0))
        self.assertEqual(period_to_time("evening"), time(18, 0))


class NameMatching(unittest.TestCase):
    def setUp(self):
        self.customers = [
            {"id": 1, "name": "Nair aunty", "aliases": ["Mrs Nair"]},
            {"id": 2, "name": "Suma", "aliases": []},
            {"id": 3, "name": "Rajan", "aliases": []},
        ]

    def test_exact_name_match(self):
        status, rows = match_entity("Suma", self.customers)
        self.assertEqual(status, "one")
        self.assertEqual(rows[0]["id"], 2)

    def test_alias_match_ignores_case(self):
        status, rows = match_entity("mrs nair", self.customers)
        self.assertEqual(status, "one")
        self.assertEqual(rows[0]["id"], 1)

    def test_small_spelling_difference_still_matches(self):
        status, rows = match_entity("Rajann", self.customers)
        self.assertEqual(status, "one")
        self.assertEqual(rows[0]["id"], 3)

    def test_no_match_for_unknown_name(self):
        status, rows = match_entity("Latha", self.customers)
        self.assertEqual(status, "none")
        self.assertIsNone(rows)

    def test_empty_said_name_is_no_match(self):
        status, rows = match_entity(None, self.customers)
        self.assertEqual(status, "none")

    def test_ambiguous_name_returns_many(self):
        customers = [
            {"id": 1, "name": "Beena", "aliases": []},
            {"id": 2, "name": "Beenamma", "aliases": []},
        ]
        status, rows = match_entity("Been", customers, threshold=0.6)
        self.assertEqual(status, "many")
        self.assertEqual({r["id"] for r in rows}, {1, 2})


class OrderTotals(unittest.TestCase):
    def setUp(self):
        self.customers = [{"id": 1, "name": "Nair aunty", "aliases": ["Mrs Nair"]}]
        self.products = [
            {"id": 1, "name": "Lime pickle", "aliases": ["naranga achar"], "unit": "jar", "price": 250},
            {"id": 2, "name": "Garlic pickle", "aliases": [], "unit": "jar", "price": 280},
        ]
        self.today = date(2026, 12, 28)

    def _raw(self, **overrides):
        base = {
            "customer_name": "Nair aunty",
            "items": [{"product_name": "Lime pickle", "quantity": 3}],
            "due_date": "2027-01-07",
            "time_period": None,
            "method": "pickup",
        }
        base.update(overrides)
        return base

    def test_total_is_quantity_times_price(self):
        result = resolve_order(self._raw(), self.today, self.customers, self.products)
        self.assertTrue(result["ready"])
        self.assertEqual(result["resolved"]["total"], 750)

    def test_total_sums_multiple_items(self):
        raw = self._raw(items=[
            {"product_name": "Lime pickle", "quantity": 2},
            {"product_name": "Garlic pickle", "quantity": 1},
        ])
        result = resolve_order(raw, self.today, self.customers, self.products)
        self.assertTrue(result["ready"])
        self.assertEqual(result["resolved"]["total"], 2 * 250 + 1 * 280)

    def test_missing_customer_asks(self):
        result = resolve_order(self._raw(customer_name=None), self.today, self.customers, self.products)
        self.assertFalse(result["ready"])
        self.assertIn("who", result["question"].lower())

    def test_missing_items_asks(self):
        result = resolve_order(self._raw(items=[]), self.today, self.customers, self.products)
        self.assertFalse(result["ready"])

    def test_missing_date_asks(self):
        result = resolve_order(self._raw(due_date=None), self.today, self.customers, self.products)
        self.assertFalse(result["ready"])
        self.assertIn("day", result["question"].lower())

    def test_past_date_is_a_question_not_an_order(self):
        result = resolve_order(self._raw(due_date="2026-01-01"), self.today, self.customers, self.products)
        self.assertFalse(result["ready"])

    def test_unknown_product_is_a_question_never_a_guess(self):
        raw = self._raw(items=[{"product_name": "Mango pickle", "quantity": 1}])
        result = resolve_order(raw, self.today, self.customers, self.products)
        self.assertFalse(result["ready"])
        self.assertIn("mango pickle", result["question"].lower())

    def test_new_customer_is_offered_not_blocked(self):
        result = resolve_order(self._raw(customer_name="Latha"), self.today, self.customers, self.products)
        self.assertTrue(result["ready"])
        self.assertEqual(result["resolved"]["customer_id"], None)
        self.assertEqual(result["resolved"]["new_customer_name"], "Latha")

    def test_price_is_saved_on_the_item_not_looked_up_later(self):
        result = resolve_order(self._raw(), self.today, self.customers, self.products)
        self.assertEqual(result["resolved"]["items"][0]["unit_price"], 250)


class ReminderResolving(unittest.TestCase):
    def test_reminder_needs_a_date(self):
        result = resolve_reminder({"reminder_text": "buy chillies", "due_date": None, "time_period": None}, date(2026, 12, 28))
        self.assertFalse(result["ready"])

    def test_reminder_falls_back_to_items_when_text_missing(self):
        raw = {"reminder_text": None, "items": [{"product_name": "red chillies", "quantity": 1}],
               "due_date": "2026-12-29", "time_period": "morning"}
        result = resolve_reminder(raw, date(2026, 12, 28))
        self.assertTrue(result["ready"])
        self.assertIn("red chillies", result["resolved"]["text"])


class AskQuestionTypes(unittest.TestCase):
    """The three question types, against real seeded-style data. Rolled back, nothing is kept."""

    def setUp(self):
        self.conn_cm = get_conn()
        self.conn = self.conn_cm.__enter__()
        self.customer_a = self._insert("customers", {"name": "Test Nair aunty", "aliases": ["Test Mrs Nair"]})
        self.customer_b = self._insert("customers", {"name": "Test Rajan", "aliases": []})
        self.product = self._insert("products", {"name": "Test Lime pickle", "aliases": [], "unit": "jar", "price": 250})
        self.order1 = self._insert_order(self.customer_a, paid=False)
        self.order2 = self._insert_order(self.customer_b, paid=False)
        self._insert_item(self.order1, self.product, 3, 250)  # 750, unpaid
        self._insert_item(self.order2, self.product, 1, 250)  # 250, unpaid

        self.customers = self.conn.execute(
            "SELECT id, name, aliases FROM customers WHERE id IN (%s, %s)", (self.customer_a, self.customer_b)
        ).fetchall()
        self.products = self.conn.execute(
            "SELECT id, name, aliases, unit, price FROM products WHERE id = %s", (self.product,)
        ).fetchall()

    def tearDown(self):
        self.conn.rollback()
        self.conn_cm.__exit__(None, None, None)

    def _insert(self, table, fields):
        cols = ", ".join(fields)
        placeholders = ", ".join(["%s"] * len(fields))
        row = self.conn.execute(
            f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) RETURNING id", list(fields.values())
        ).fetchone()
        return row["id"]

    def _insert_order(self, customer_id, paid):
        row = self.conn.execute(
            "INSERT INTO orders (customer_id, due_date, method, paid_at) VALUES (%s, %s, %s, %s) RETURNING id",
            (customer_id, date(2027, 1, 7), "pickup", date(2027, 1, 7) if paid else None),
        ).fetchone()
        return row["id"]

    def _insert_item(self, order_id, product_id, qty, price):
        self.conn.execute(
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (%s, %s, %s, %s)",
            (order_id, product_id, qty, price),
        )

    def test_unpaid_total_matches_sum_of_parts(self):
        # Unscoped by customer, so other unpaid orders in the database may also appear --
        # the invariant that matters (per SPEC.md) is that the parts always add up to the total.
        answer = handle_ask(self.conn, {"question_type": "unpaid", "customer_name": None}, self.customers, self.products)
        self.assertEqual(sum(p["amount"] for p in answer["parts"]), answer["total"])
        by_order = {p["order_id"]: p["amount"] for p in answer["parts"]}
        self.assertEqual(by_order.get(self.order1), 750)
        self.assertEqual(by_order.get(self.order2), 250)

    def test_customer_total_only_counts_that_customer(self):
        answer = handle_ask(
            self.conn, {"question_type": "customer_total", "customer_name": "Test Nair aunty", "question_month": None},
            self.customers, self.products,
        )
        self.assertEqual(answer["total"], 750)
        self.assertEqual(answer["order_ids"], [self.order1])
        self.assertEqual(sum(p["amount"] for p in answer["parts"]), answer["total"])

    def test_product_total_includes_quantity_and_matches_amount(self):
        answer = handle_ask(
            self.conn,
            {"question_type": "product_total", "question_product_name": "Test Lime pickle", "question_month": None},
            self.customers, self.products,
        )
        self.assertEqual(answer["total"], 1000)
        self.assertEqual(answer["quantity_total"], 4)
        self.assertEqual(sum(p["amount"] for p in answer["parts"]), answer["total"])

    def test_unknown_customer_in_ask_is_a_question(self):
        answer = handle_ask(
            self.conn, {"question_type": "customer_total", "customer_name": "Nobody Here", "question_month": None},
            self.customers, self.products,
        )
        self.assertEqual(answer["type"], "question")


if __name__ == "__main__":
    unittest.main()
