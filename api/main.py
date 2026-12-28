"""Homebook API and pages. Run: python3 -m uvicorn api.main:app --reload
Then open http://localhost:8000
"""
import io
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from psycopg.types.json import Jsonb
from sarvamai import SarvamAI
from sarvamai.core.api_error import ApiError

from api import nlu, process
from api.dates import format_full_date, now_kolkata, parse_iso_date, today_kolkata
from api.db import get_conn

ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "recordings"
RECORDINGS_DIR.mkdir(exist_ok=True)

logger = logging.getLogger("homebook")
logging.basicConfig(level=logging.INFO)

API_KEY = os.environ.get("SARVAM_API_KEY")
if not API_KEY:
    raise SystemExit("SARVAM_API_KEY is not set. Add it to .env.")
_sarvam = SarvamAI(api_subscription_key=API_KEY)

app = FastAPI()

# ---------- speech to text ----------


def _keyterms(customers: List[Dict[str, Any]], products: List[Dict[str, Any]]) -> List[str]:
    terms: List[str] = []
    for row in customers + products:
        for name in [row["name"]] + list(row.get("aliases") or []):
            if name and name not in terms and len(name) <= 64:
                terms.append(name)
    return terms[:50]


def transcribe(data: bytes, filename: str, content_type: Optional[str], keyterms: List[str]) -> str:
    base_content_type = (content_type or "").split(";")[0].strip() or "application/octet-stream"
    response = _sarvam.speech_to_text.transcribe(
        file=(filename or "recording.webm", io.BytesIO(data), base_content_type),
        model="saaras:v4",
        mode="codemix",
        keyterms=keyterms,
    )
    return response.transcript


# ---------- drafts ----------


def _save_draft(conn, draft_id: Optional[int], kind: str, raw: Dict[str, Any], ready: bool,
                 resolved: Optional[Dict[str, Any]], said_text: str) -> int:
    fields = {"kind": kind, "raw": raw, "ready": ready, "resolved": resolved}
    if draft_id:
        conn.execute(
            "UPDATE drafts SET fields = %s, said_text = %s WHERE id = %s",
            (Jsonb(fields), said_text, draft_id),
        )
        return draft_id
    row = conn.execute(
        "INSERT INTO drafts (kind, fields, said_text) VALUES (%s, %s, %s) RETURNING id",
        (kind, Jsonb(fields), said_text),
    ).fetchone()
    return row["id"]


def _merge_raw(old_raw: Dict[str, Any], new_raw: Dict[str, Any]) -> Dict[str, Any]:
    """A follow-up recording fills in gaps. A new non-empty value overrides the old one."""
    merged = dict(old_raw)
    for key, value in new_raw.items():
        if value not in (None, "", []):
            merged[key] = value
    return merged


def _order_spoken(resolved: Dict[str, Any]) -> str:
    due_date = parse_iso_date(resolved["due_date"])
    items_desc = ", ".join(f"{i['quantity']} {i['product_name']}" for i in resolved["items"])
    who = resolved["customer_name"]
    new_note = " (new customer)" if resolved.get("new_customer_name") else ""
    return (
        f"{items_desc} for {who}{new_note}, {resolved['method']} on "
        f"{format_full_date(due_date)}. Total {resolved['total']} rupees. Is this right?"
    )


def _reminder_spoken(resolved: Dict[str, Any]) -> str:
    from datetime import datetime
    remind_at = datetime.fromisoformat(resolved["remind_at"])
    return f"{resolved['text']}, on {format_full_date(remind_at.date())}. Is this right?"


def _handle_voice(transcript: str, draft_id: Optional[int]) -> Dict[str, Any]:
    with get_conn() as conn:
        customers = process.get_customers(conn)
        products = process.get_products(conn)
        today = today_kolkata()

        existing_kind = None
        existing_raw = None
        if draft_id:
            row = conn.execute("SELECT * FROM drafts WHERE id = %s", (draft_id,)).fetchone()
            if row and row["confirmed_at"] is None:
                existing_kind = row["fields"]["kind"]
                existing_raw = row["fields"]["raw"]

        continuing = {"kind": existing_kind, "raw": existing_raw} if existing_kind else None
        new_raw = nlu.extract(transcript, today, customers, products, continuing=continuing)
        merged_raw = _merge_raw(existing_raw, new_raw) if existing_raw else new_raw

        kind = existing_kind or new_raw.get("intent")

        if kind == "add_order" or kind == "order":
            result = process.resolve_order(merged_raw, today, customers, products)
            if result["ready"]:
                saved_id = _save_draft(conn, draft_id, "order", merged_raw, True, result["resolved"], transcript)
                conn.commit()
                return {
                    "type": "draft", "kind": "order", "draft_id": saved_id,
                    **result["resolved"], "due_date_spoken": format_full_date(parse_iso_date(result["resolved"]["due_date"])),
                    "spoken": _order_spoken(result["resolved"]),
                }
            saved_id = _save_draft(conn, draft_id, "order", merged_raw, False, None, transcript)
            conn.commit()
            return {"type": "question", "question": result["question"], "draft_id": saved_id}

        if kind == "add_reminder" or kind == "reminder":
            result = process.resolve_reminder(merged_raw, today)
            if result["ready"]:
                saved_id = _save_draft(conn, draft_id, "reminder", merged_raw, True, result["resolved"], transcript)
                conn.commit()
                return {
                    "type": "draft", "kind": "reminder", "draft_id": saved_id,
                    **result["resolved"], "spoken": _reminder_spoken(result["resolved"]),
                }
            saved_id = _save_draft(conn, draft_id, "reminder", merged_raw, False, None, transcript)
            conn.commit()
            return {"type": "question", "question": result["question"], "draft_id": saved_id}

        if kind == "ask":
            return process.handle_ask(conn, merged_raw, customers, products)

        return {
            "type": "question",
            "question": (
                "I didn't understand that. You can say an order, ask to be reminded about "
                "something, or ask who owes you money, how much a customer bought, or how "
                "much of a product you sold."
            ),
        }


@app.post("/api/voice")
async def voice(audio: UploadFile, draft_id: Optional[str] = Form(None)):
    data = await audio.read()
    saved_path = RECORDINGS_DIR / f"{int(time.time() * 1000)}_{audio.filename or 'recording'}"
    saved_path.write_bytes(data)

    with get_conn() as conn:
        customers = process.get_customers(conn)
        products = process.get_products(conn)
    keyterms = _keyterms(customers, products)

    try:
        transcript = transcribe(data, audio.filename, audio.content_type, keyterms)
    except ApiError as exc:
        logger.error("Sarvam STT error: status=%s body=%s", exc.status_code, exc.body)
        return JSONResponse(status_code=502, content={"error": f"Could not hear that: {exc.body}"})

    if not transcript.strip():
        return {"type": "question", "question": "I didn't catch that. Please try again."}

    try:
        parsed_draft_id = int(draft_id) if draft_id else None
        result = _handle_voice(transcript, parsed_draft_id)
    except ApiError as exc:
        logger.error("Sarvam chat error: status=%s body=%s", exc.status_code, exc.body)
        return JSONResponse(status_code=502, content={"error": f"Could not understand that: {exc.body}"})
    except Exception as exc:
        logger.exception("Unexpected error handling voice message")
        return JSONResponse(status_code=502, content={"error": f"Unexpected error: {exc}"})

    result["transcript"] = transcript
    return result


@app.post("/api/drafts/{draft_id}/confirm")
def confirm_draft(draft_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM drafts WHERE id = %s", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No such draft.")
        if row["confirmed_at"] is not None:
            return {"status": "already_confirmed"}

        fields = row["fields"]
        if not fields.get("ready"):
            raise HTTPException(400, "This is not ready to save yet.")
        resolved = fields["resolved"]

        if fields["kind"] == "order":
            customer_id = resolved["customer_id"]
            if customer_id is None:
                customer_row = conn.execute(
                    "INSERT INTO customers (name) VALUES (%s) RETURNING id",
                    (resolved["new_customer_name"],),
                ).fetchone()
                customer_id = customer_row["id"]

            order_row = conn.execute(
                """
                INSERT INTO orders (customer_id, due_date, due_time, method, said_text)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (customer_id, resolved["due_date"], resolved["due_time"], resolved["method"], row["said_text"]),
            ).fetchone()
            order_id = order_row["id"]
            for item in resolved["items"]:
                conn.execute(
                    "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (%s, %s, %s, %s)",
                    (order_id, item["product_id"], item["quantity"], item["unit_price"]),
                )
            process.create_reminders_for_order(
                conn, order_id, resolved["customer_name"],
                [(i["product_name"], i["quantity"]) for i in resolved["items"]],
                parse_iso_date(resolved["due_date"]), resolved["method"],
            )
            conn.execute("UPDATE drafts SET confirmed_at = now() WHERE id = %s", (draft_id,))
            conn.commit()
            return {"status": "confirmed", "kind": "order", "order_id": order_id}

        if fields["kind"] == "reminder":
            reminder_row = conn.execute(
                "INSERT INTO reminders (text, remind_at) VALUES (%s, %s) RETURNING id",
                (resolved["text"], resolved["remind_at"]),
            ).fetchone()
            conn.execute("UPDATE drafts SET confirmed_at = now() WHERE id = %s", (draft_id,))
            conn.commit()
            return {"status": "confirmed", "kind": "reminder", "reminder_id": reminder_row["id"]}

        raise HTTPException(400, "Unknown draft kind.")


# ---------- orders and reminders ----------


@app.get("/api/orders")
def list_orders(paid: str = "all"):
    query = """
        SELECT o.id, c.name AS customer_name, o.due_date, o.due_time, o.method,
               o.status, o.paid_at,
               COALESCE(SUM(oi.quantity * oi.unit_price), 0) AS total,
               json_agg(json_build_object('product_name', p.name, 'quantity', oi.quantity,
                                           'unit_price', oi.unit_price) ORDER BY oi.id) AS items
        FROM orders o
        JOIN customers c ON c.id = o.customer_id
        JOIN order_items oi ON oi.order_id = o.id
        JOIN products p ON p.id = oi.product_id
        WHERE o.status != 'cancelled'
    """
    if paid == "yes":
        query += " AND o.paid_at IS NOT NULL"
    elif paid == "no":
        query += " AND o.paid_at IS NULL"
    query += " GROUP BY o.id, c.name ORDER BY o.due_date DESC, o.id DESC"

    with get_conn() as conn:
        rows = conn.execute(query).fetchall()
    return {"orders": rows}


@app.patch("/api/orders/{order_id}")
async def update_order(order_id: int, payload: Dict[str, Any]):
    action = payload.get("action")
    with get_conn() as conn:
        if action == "mark_paid":
            conn.execute("UPDATE orders SET paid_at = now() WHERE id = %s", (order_id,))
        elif action == "mark_unpaid":
            conn.execute("UPDATE orders SET paid_at = NULL WHERE id = %s", (order_id,))
        elif action == "done":
            conn.execute("UPDATE orders SET status = 'done' WHERE id = %s", (order_id,))
        elif action == "cancelled":
            conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = %s", (order_id,))
        else:
            raise HTTPException(400, "Unknown action.")
        conn.commit()
    return {"status": "ok"}


@app.get("/api/upcoming")
def upcoming():
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.text, r.remind_at, r.done_at, r.order_id,
                   o.due_date, o.method, c.name AS customer_name
            FROM reminders r
            LEFT JOIN orders o ON o.id = r.order_id
            LEFT JOIN customers c ON c.id = o.customer_id
            WHERE r.done_at IS NULL
            ORDER BY r.remind_at
            """
        ).fetchall()
    return {"reminders": rows}


@app.patch("/api/reminders/{reminder_id}")
async def update_reminder(reminder_id: int, payload: Dict[str, Any]):
    action = payload.get("action")
    with get_conn() as conn:
        if action == "done":
            conn.execute("UPDATE reminders SET done_at = now() WHERE id = %s", (reminder_id,))
        elif action == "undone":
            conn.execute("UPDATE reminders SET done_at = NULL WHERE id = %s", (reminder_id,))
        elif action == "later":
            conn.execute("UPDATE reminders SET remind_at = remind_at + interval '1 hour' WHERE id = %s", (reminder_id,))
        else:
            raise HTTPException(400, "Unknown action.")
        conn.commit()
    return {"status": "ok"}


# ---------- pages ----------

STYLE = """
body{margin:0}
a{color:#0E4B3B}
:root{--bg:#EEF5EC;--ink:#12352B;--header:#0E4B3B;--green:#14784A;--yellow:#F5C04A;--red:#B9281A;--grey:#E1E7E3}
*{box-sizing:border-box;font-family:'Baloo Chettan 2',system-ui,sans-serif}
body{background:var(--bg);color:var(--ink)}
.nav{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:12px 16px;background:#fff;position:fixed;bottom:0;left:0;right:0}
.nav a{min-height:48px;border-radius:16px;background:var(--grey);color:var(--ink);text-decoration:none;font-size:17px;font-weight:700;display:flex;align-items:center;justify-content:center}
.nav a.active{background:#D3E6D6}
.wrap{max-width:480px;margin:0 auto;padding:24px 20px 96px}
.card{background:#fff;border-radius:20px;padding:20px;margin-bottom:16px}
.yellow{background:var(--yellow);border-radius:14px;padding:12px 16px;margin:12px 0}
.btn{min-height:56px;border-radius:18px;border:0;font-size:20px;font-weight:700;width:100%;margin-top:10px;cursor:pointer}
.btn-green{background:var(--green);color:#fff}
.btn-outline{background:transparent;border:3px solid var(--header);color:var(--header)}
"""

HEAD = f"""<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Baloo+Chettan+2:wght@500;600;700;800&display=swap">
<style>{STYLE}</style>"""


def nav(active: str) -> str:
    def cls(name):
        return "active" if name == active else ""
    return f"""<nav class="nav">
<a class="{cls('home')}" href="/">Home</a>
<a class="{cls('coming-up')}" href="/coming-up">Coming up</a>
<a class="{cls('orders')}" href="/orders">Orders</a>
</nav>"""


@app.get("/", response_class=HTMLResponse)
def home_page():
    with get_conn() as conn:
        today = today_kolkata()
        counts = conn.execute(
            "SELECT method, count(*) AS n FROM orders WHERE due_date = %s AND status = 'open' GROUP BY method",
            (today,),
        ).fetchall()
    by_method = {r["method"]: r["n"] for r in counts}
    summary = f"Today you have {by_method.get('delivery', 0)} deliveries and {by_method.get('pickup', 0)} pickups"

    return HTMLResponse(f"""<head><title>Homebook</title>{HEAD}</head>
<div class="wrap" style="text-align:center">
<div style="background:var(--header);color:#fff;margin:-24px -20px 20px;padding:32px 20px 20px">
<div style="font-size:16px;color:#CFE5D6">{format_full_date(today)}</div>
<h1 style="font-size:28px;margin:8px 0 0">{summary}</h1>
</div>

<div id="idle">
<div id="mic" style="width:180px;height:180px;border-radius:50%;background:var(--green);border:12px solid #C3DFCA;
box-sizing:border-box;margin:24px auto;display:flex;align-items:center;justify-content:center;cursor:pointer">
<svg width="76" height="76" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
<rect x="9" y="2.5" width="6" height="11.5" rx="3" fill="#fff"></rect><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3.5M8.5 21.5h7"></path></svg>
</div>
<div id="status" style="font-size:22px;font-weight:700">Tap and tell me</div>
</div>

<div id="result" style="text-align:left;display:none"></div>
<div id="error" style="color:var(--red);font-weight:600;margin-top:12px"></div>
</div>
{nav('home')}
<script>
let recorder=null, chunks=[], recording=false, draftId=null, autoStop=null;
const micEl=document.getElementById('mic'), statusEl=document.getElementById('status');
const resultEl=document.getElementById('result'), errorEl=document.getElementById('error');

function showIdle(msg) {{
  document.getElementById('idle').style.display='block';
  resultEl.style.display='none';
  statusEl.textContent=msg;
  micEl.style.background='var(--green)';
}}

async function startRecording() {{
  errorEl.textContent=''; resultEl.style.display='none';
  let stream;
  try {{ stream = await navigator.mediaDevices.getUserMedia({{audio:true}}); }}
  catch(e) {{ errorEl.textContent='Could not use the microphone.'; return; }}
  chunks=[];
  recorder=new MediaRecorder(stream);
  recorder.ondataavailable=e=>{{ if(e.data.size>0) chunks.push(e.data); }};
  recorder.onstop=()=>{{ stream.getTracks().forEach(t=>t.stop()); clearTimeout(autoStop); send(); }};
  recorder.start(); recording=true;
  micEl.style.background='var(--red)'; statusEl.textContent='Listening...';
  autoStop=setTimeout(()=>stopRecording(), 25000);
}}
function stopRecording() {{ if(recorder && recording) {{ recording=false; recorder.stop(); }} }}

async function send() {{
  statusEl.textContent='Thinking...';
  const mime = recorder.mimeType || 'audio/webm';
  const ext = mime.includes('mp4') ? 'm4a' : mime.includes('ogg') ? 'ogg' : 'webm';
  const blob = new Blob(chunks, {{type: mime}});
  const form = new FormData();
  form.append('audio', blob, 'recording.'+ext);
  if (draftId) form.append('draft_id', draftId);
  try {{
    const res = await fetch('/api/voice', {{method:'POST', body: form}});
    const data = await res.json();
    if (!res.ok) {{ errorEl.textContent = data.error || 'Something went wrong.'; showIdle('Tap and tell me'); return; }}
    render(data);
  }} catch(e) {{ errorEl.textContent='Could not reach the server.'; showIdle('Tap and tell me'); }}
}}

function render(data) {{
  document.getElementById('idle').style.display='none';
  resultEl.style.display='block';
  if (data.type === 'draft' && data.kind === 'order') {{
    draftId = data.draft_id;
    const items = data.items.map(i => `${{i.quantity}} ${{i.product_name}}`).join(', ');
    resultEl.innerHTML = `
      <h2>Is this right?</h2>
      <div class="card">
        <div style="font-size:26px;font-weight:800">${{items}}</div>
        <div style="font-size:19px;font-weight:600">for ${{data.customer_name}}${{data.new_customer_name ? ' (new customer)' : ''}}</div>
        <div class="yellow"><div>She will ${{data.method === 'delivery' ? 'get it delivered' : 'pick it up'}} on</div>
        <div style="font-size:22px;font-weight:700">${{data.due_date_spoken}}</div></div>
        <div style="display:flex;justify-content:space-between;font-size:18px;font-weight:700">
        <span>Total</span><span style="font-size:26px">₹${{data.total}}</span></div>
      </div>
      <div style="font-size:15px;color:#3C584D">You said: "${{data.transcript}}"</div>
      <button class="btn btn-green" onclick="confirmDraft()">Correct</button>
      <button class="btn btn-outline" onclick="changeBySpeaking()">Change it by speaking</button>`;
  }} else if (data.type === 'draft' && data.kind === 'reminder') {{
    draftId = data.draft_id;
    resultEl.innerHTML = `
      <h2>Is this right?</h2>
      <div class="card"><div style="font-size:24px;font-weight:800">${{data.text}}</div></div>
      <div style="font-size:15px;color:#3C584D">You said: "${{data.transcript}}"</div>
      <button class="btn btn-green" onclick="confirmDraft()">Correct</button>
      <button class="btn btn-outline" onclick="changeBySpeaking()">Change it by speaking</button>`;
  }} else if (data.type === 'question') {{
    draftId = data.draft_id || null;
    resultEl.innerHTML = `
      <h2>One thing...</h2>
      <div class="card" style="font-size:22px;font-weight:700">${{data.question}}</div>
      <button class="btn btn-green" onclick="changeBySpeaking()">Tap to answer</button>`;
  }} else if (data.type === 'unpaid' || data.type === 'customer_total' || data.type === 'product_total') {{
    draftId = null;
    const parts = data.parts.map(p => `<div style="display:flex;justify-content:space-between;padding:6px 0">
      <span>${{p.label}}</span><span>₹${{p.amount}}</span></div>`).join('');
    resultEl.innerHTML = `
      <h2>₹${{data.total}}</h2>
      <div class="card">${{parts || '<div>Nothing to show.</div>'}}</div>
      <div style="font-size:15px;color:#3C584D">You said: "${{data.transcript}}"</div>
      <button class="btn btn-outline" onclick="showIdle('Tap and tell me')">Done</button>`;
  }} else {{
    resultEl.innerHTML = `<div class="card">${{data.question || 'Sorry, something went wrong.'}}</div>
      <button class="btn btn-outline" onclick="showIdle('Tap and tell me')">OK</button>`;
  }}
}}

function changeBySpeaking() {{ startRecording(); }}
async function confirmDraft() {{
  const res = await fetch(`/api/drafts/${{draftId}}/confirm`, {{method:'POST'}});
  const data = await res.json();
  if (!res.ok) {{ errorEl.textContent = data.detail || 'Could not save.'; return; }}
  draftId = null;
  showIdle('Saved. Tap and tell me');
}}

micEl.addEventListener('click', () => {{ if (recording) stopRecording(); else startRecording(); }});
</script>""")


@app.get("/coming-up", response_class=HTMLResponse)
def coming_up_page():
    return HTMLResponse(f"""<head><title>Coming up</title>{HEAD}</head>
<div class="wrap"><h1>Coming up</h1><div id="list">Loading...</div></div>
{nav('coming-up')}
<script>
async function load() {{
  const res = await fetch('/api/upcoming');
  const data = await res.json();
  const list = document.getElementById('list');
  if (!data.reminders.length) {{ list.innerHTML = '<div class="card">Nothing coming up.</div>'; return; }}
  list.innerHTML = data.reminders.map(r => {{
    const when = new Date(r.remind_at).toLocaleString('en-IN', {{weekday:'long', day:'numeric', month:'long', hour:'numeric', minute:'2-digit'}});
    return `<div class="card">
      <div style="font-size:15px;color:#3C584D">${{when}}</div>
      <div style="font-size:19px;font-weight:700">${{r.text}}</div>
      <button class="btn btn-green" onclick="setAction(${{r.id}}, 'done')">Done</button>
    </div>`;
  }}).join('');
}}
async function setAction(id, action) {{
  await fetch(`/api/reminders/${{id}}`, {{method:'PATCH', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{action}})}});
  load();
}}
load();
</script>""")


@app.get("/orders", response_class=HTMLResponse)
def orders_page():
    return HTMLResponse(f"""<head><title>All orders</title>{HEAD}</head>
<div class="wrap"><h1>All orders</h1>
<div style="display:flex;gap:8px;margin-bottom:16px">
<button class="btn" style="margin:0" onclick="load('all')">All</button>
<button class="btn" style="margin:0" onclick="load('no')">Not paid</button>
<button class="btn" style="margin:0" onclick="load('yes')">Paid</button>
</div>
<div id="list">Loading...</div></div>
{nav('orders')}
<script>
async function load(paid) {{
  const res = await fetch('/api/orders?paid=' + (paid || 'all'));
  const data = await res.json();
  const list = document.getElementById('list');
  if (!data.orders.length) {{ list.innerHTML = '<div class="card">No orders.</div>'; return; }}
  list.innerHTML = data.orders.map(o => {{
    const items = o.items.map(i => `${{i.quantity}} ${{i.product_name}}`).join(', ');
    const when = new Date(o.due_date).toLocaleDateString('en-IN', {{weekday:'long', day:'numeric', month:'long'}});
    const paidLabel = o.paid_at ? 'Paid' : 'Not paid';
    return `<div class="card" onclick="togglePaid(${{o.id}}, ${{o.paid_at ? 'true' : 'false'}})" style="cursor:pointer">
      <div style="font-size:19px;font-weight:700">${{items}}</div>
      <div>${{o.customer_name}} &middot; ${{o.method}} &middot; ${{when}}</div>
      <div style="display:flex;justify-content:space-between;margin-top:8px">
      <span style="font-weight:700;color:${{o.paid_at ? '#14784A' : '#B9281A'}}">${{paidLabel}}</span>
      <span style="font-weight:800">₹${{o.total}}</span></div>
    </div>`;
  }}).join('');
}}
async function togglePaid(id, isPaid) {{
  await fetch(`/api/orders/${{id}}`, {{method:'PATCH', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify({{action: isPaid ? 'mark_unpaid' : 'mark_paid'}})}});
  load();
}}
load();
</script>""")
