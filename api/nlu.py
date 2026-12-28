"""Turn what she said into fixed fields. The model never does maths and never writes SQL --
it only fills in fields from this schema. Our code matches names, checks dates, and totals."""
import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from sarvamai import SarvamAI

ROOT = Path(__file__).resolve().parent.parent

env_file = ROOT / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))

_client = SarvamAI(api_subscription_key=os.environ["SARVAM_API_KEY"])

SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": ["add_order", "add_reminder", "ask", "unclear"],
            "description": "Exactly one intent that best matches what she said.",
        },
        "customer_name": {
            "type": ["string", "null"],
            "description": "Customer name for add_order, or for an 'ask' about one customer. Null otherwise.",
        },
        "items": {
            "type": "array",
            "description": "Order items. Only for add_order. Empty array for every other intent.",
            "items": {
                "type": "object",
                "properties": {
                    "product_name": {"type": "string"},
                    "quantity": {"type": "integer"},
                },
                "required": ["product_name", "quantity"],
                "additionalProperties": False,
            },
        },
        "due_date": {
            "type": ["string", "null"],
            "description": (
                "YYYY-MM-DD, copied from the calendar given to you below. For add_order: the date "
                "she wants it done. For add_reminder: the date to remind her. Null if no date was said."
            ),
        },
        "time_period": {
            "type": ["string", "null"],
            "enum": ["morning", "afternoon", "evening", None],
            "description": "Time of day she said, for add_order or add_reminder. Null if not said -- never guess this.",
        },
        "method": {
            "type": ["string", "null"],
            "enum": ["pickup", "delivery", None],
            "description": "For add_order only. Null if not said.",
        },
        "reminder_text": {
            "type": ["string", "null"],
            "description": "For add_reminder only: a short plain description of what to remind her about.",
        },
        "question_type": {
            "type": ["string", "null"],
            "enum": ["unpaid", "customer_total", "product_total", None],
            "description": (
                "For ask only. 'unpaid' when she asks who owes money / who has to pay. "
                "'customer_total' when she asks how much one customer bought. "
                "'product_total' when she asks how much of one product she sold."
            ),
        },
        "question_product_name": {
            "type": ["string", "null"],
            "description": "For ask with question_type product_total: the product she asked about.",
        },
        "question_month": {
            "type": ["string", "null"],
            "description": (
                "YYYY-MM, for ask only, and only if she named a specific month (e.g. 'in December'). "
                "Leave null for relative words like 'this month' -- our own code handles that."
            ),
        },
    },
    "required": [
        "intent", "customer_name", "items", "due_date", "time_period", "method",
        "reminder_text", "question_type", "question_product_name", "question_month",
    ],
    "additionalProperties": False,
}


def _next_day_of_month(today: date, day_of_month: int):
    """The next date (today or later, within ~2 months) that falls on this day of the month."""
    d = today
    for _ in range(62):
        if d.day == day_of_month:
            return d
        d += timedelta(days=1)
    return None


def _calendar_lines(today: date) -> str:
    """A worked-out lookup table so the model never has to add dates itself."""
    lines = [f"today, {today.strftime('%A')} = {today.isoformat()}"]
    lines.append(f"tomorrow = {(today + timedelta(days=1)).isoformat()}")
    for i in range(1, 8):
        d = today + timedelta(days=i)
        lines.append(f"{d.strftime('%A')} coming up = {d.isoformat()}")
    for day_of_month in range(1, 32):
        d = _next_day_of_month(today, day_of_month)
        if d:
            lines.append(f"the {day_of_month}{_ordinal_suffix(day_of_month)} coming up = {d.isoformat()}")
    return "\n".join(lines)


def _ordinal_suffix(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def _system_prompt(today: date, customers: List[Dict[str, Any]], products: List[Dict[str, Any]]) -> str:
    customer_names = []
    for c in customers:
        names = [c["name"]] + list(c.get("aliases") or [])
        customer_names.append(" / ".join(names))
    product_names = []
    for p in products:
        names = [p["name"]] + list(p.get("aliases") or [])
        product_names.append(" / ".join(names))

    return f"""You help a home cook keep her account book. She speaks Malayalam mixed with \
English, or other Indian languages mixed with English. You only fill in fields -- you never add \
up prices, and you never write SQL.

Known customers (name / aliases): {"; ".join(customer_names) or "none yet"}
Known products (name / aliases): {"; ".join(product_names) or "none yet"}

Calendar (Asia/Kolkata) -- copy dates from here exactly, never calculate one yourself. A day \
name such as "Friday" or a day-of-month such as "the 7th" always means the one coming up from \
today, never one that has already passed, even if a nearer past date shares that name:
{_calendar_lines(today)}

When she names a customer, copy the exact spelling from the known customers above if it clearly \
matches. If it does not match anyone known, copy what she said as closely as you can in Latin \
script, so our code can ask about it.

When she names a product, copy the exact spelling from the known products above only if it \
clearly matches what she said. If she only says a generic word like "jars" or "packs" without \
naming which product, and more than one known product could fit, copy that generic word as \
product_name -- do not pick one of the matching products yourself. If the product she names is \
not in the known list at all, copy what she said exactly, even if a different known product \
sounds similar. Example: known products are Lime pickle and Garlic pickle. She says "mango \
pickle". product_name must be "Mango pickle" -- it is wrong to write "Lime pickle" just because \
it is a known product; mango pickle was never mentioned by name there. Only ever substitute a \
known name for what she actually said, never for a name she did not say at all.

For method, "delivery" covers words like deliver, delivered, send, drop off. "pickup" covers \
words like pickup, pick up, collect, come and get it. Always set method when any such word is \
said, even if the rest of the sentence is about something else (for example "wants 2 garlic, \
deliver tomorrow" has method delivery).

Leave every other field null if it was not said. Never guess a time of day, a month, or a date \
that was not said -- a missing field should stay null, not your best guess.

Pick exactly one intent:
- add_order: she is placing or describing a customer order.
- add_reminder: she wants to be reminded of something that is not a customer order (for example, \
buying an ingredient).
- ask: she is asking about money owed, or how much a customer or product sold.
- unclear: anything else, including small talk or topics you cannot help with.

For intent ask, pick question_type by what is being totalled, not by what words appear:
- unpaid: she asks who owes money, or who still has to pay. There is no single customer or \
product -- leave customer_name and question_product_name null. Example: "Who still has to pay me?"
- customer_total: she names ONE CUSTOMER and asks how much that person bought or spent. Fill \
customer_name, leave question_product_name null. Example: "How much did Suma buy this month?"
- product_total: she names ONE PRODUCT and asks how much of it she sold. Fill \
question_product_name, leave customer_name null. Example: "How much lime pickle did I sell?\""""


def _continuing_note(kind: str, raw: Dict[str, Any]) -> str:
    noun = "order" if kind == "order" else "reminder"
    if kind == "order":
        items = ", ".join(f"{i.get('quantity')} {i.get('product_name')}" for i in (raw.get("items") or [])) or "not yet said"
        known = (
            f"customer: {raw.get('customer_name') or 'not yet said'}; items: {items}; "
            f"due date: {raw.get('due_date') or 'not yet said'}; method: {raw.get('method') or 'not yet said'}"
        )
    else:
        known = (
            f"what to remind her about: {raw.get('reminder_text') or 'not yet said'}; "
            f"date: {raw.get('due_date') or 'not yet said'}"
        )
    return (
        f"\n\nShe already started describing a {noun}, so far: {known}. What she says now continues "
        f"or corrects that same {noun} -- treat intent as add_{noun} even if this new bit alone is "
        f"short, such as just a day, just a product, or just a time. Fill in only the field(s) this "
        f"new bit gives; leave every other field null, since our own code keeps what was already said."
    )


def extract(
    transcript: str,
    today: date,
    customers: List[Dict[str, Any]],
    products: List[Dict[str, Any]],
    continuing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    system_prompt = _system_prompt(today, customers, products)
    if continuing:
        system_prompt += _continuing_note(continuing["kind"], continuing["raw"])

    last_error = None
    for _ in range(3):  # the model occasionally returns malformed JSON; a couple of retries covers it
        response = _client.chat.completions_v2(
            model="sarvam-105b",
            reasoning_effort=None,  # must be Python None (JSON null), not the string "none" -- see docs
            temperature=0.6,
            max_tokens=800,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": transcript},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "homebook_intent",
                    "strict": True,
                    "schema": SCHEMA,
                },
            },
        )
        content = response.choices[0].message.content
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            last_error = exc
    raise last_error
