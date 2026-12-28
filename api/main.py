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
from api.dates import KOLKATA, format_full_date, format_spoken_time, now_kolkata, parse_iso_date, today_kolkata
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


def _day_label(d, today) -> str:
    diff = (d - today).days
    if diff == 0:
        return f"Today, {d.strftime('%A')}"
    if diff == 1:
        return f"Tomorrow, {d.strftime('%A')}"
    return format_full_date(d)


@app.get("/api/upcoming")
def upcoming():
    today = today_kolkata()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.text, r.remind_at, r.done_at, r.order_id,
                   o.due_time, o.method, c.name AS customer_name,
                   (SELECT COALESCE(json_agg(json_build_object('product_name', p.name, 'quantity', oi.quantity)
                                              ORDER BY oi.id), '[]'::json)
                    FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = o.id) AS items
            FROM reminders r
            LEFT JOIN orders o ON o.id = r.order_id
            LEFT JOIN customers c ON c.id = o.customer_id
            WHERE r.done_at IS NULL
            ORDER BY r.remind_at
            """
        ).fetchall()

    result = []
    for r in rows:
        remind_at_local = r["remind_at"].astimezone(KOLKATA)
        if r["order_id"]:
            what = ", ".join(f"{i['quantity']} {i['product_name']}" for i in r["items"])
            time_str = format_spoken_time(r["due_time"]) if r["due_time"] else None
            if r["method"] == "delivery":
                detail = f"Deliver to {r['customer_name']}" + (f", {time_str}" if time_str else "")
            else:
                detail = f"{r['customer_name']} is picking up" + (f", {time_str}" if time_str else "")
        else:
            what = r["text"]
            detail = f"Reminder at {format_spoken_time(remind_at_local.time())}"
        result.append({
            "id": r["id"],
            "what": what,
            "detail": detail,
            "day_label": _day_label(remind_at_local.date(), today),
            "remind_at": r["remind_at"].isoformat(),
            "order_id": r["order_id"],
        })
    return {"reminders": result}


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
:root{--bg:#EEF5EC;--ink:#12352B;--header:#0E4B3B;--green:#14784A;--yellow:#F5C04A;--red:#B9281A;--grey:#E1E7E3;--muted:#3C584D}
*{box-sizing:border-box;font-family:'Baloo Chettan 2',system-ui,sans-serif}
body{background:var(--bg);color:var(--ink)}
.navbar{display:flex;flex-direction:column;gap:8px;padding:12px 16px;background:#fff;position:fixed;bottom:0;left:0;right:0}
.nav-row{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.nav-row a{min-height:48px;border-radius:16px;background:var(--grey);color:var(--ink);text-decoration:none;font-size:17px;font-weight:700;display:flex;align-items:center;justify-content:center}
.nav-row a.active{background:#D3E6D6}
.ask-bar{min-height:52px;border-radius:26px;background:var(--green);color:#fff;border:0;font-size:19px;font-weight:700;display:flex;align-items:center;justify-content:center;gap:10px;cursor:pointer;width:100%}
.wrap{max-width:480px;margin:0 auto;padding:24px 20px 170px}
.card{background:#fff;border-radius:20px;padding:16px 18px;margin-bottom:12px}
.yellow{background:var(--yellow);border-radius:14px;padding:12px 16px;margin:12px 0}
.btn{min-height:56px;border-radius:18px;border:0;font-size:20px;font-weight:700;width:100%;margin-top:10px;cursor:pointer}
.btn-green{background:var(--green);color:#fff}
.btn-outline{background:transparent;border:3px solid var(--header);color:var(--header)}
.pill{min-height:44px;padding:0 16px;border:0;border-radius:22px;font:600 16px 'Baloo Chettan 2',system-ui,sans-serif;background:#fff;color:var(--ink);cursor:pointer}
.pill.active{background:#BFDCC6}
.tag{font-size:14px;font-weight:700;padding:3px 10px;border-radius:12px;display:inline-block}
.day-head{margin:0 0 2px;font-size:19px;font-weight:700;display:inline-block}
.day-head.today{background:var(--yellow);border-radius:12px;padding:3px 14px}
#overlay{position:fixed;inset:0;background:var(--bg);z-index:50;overflow-y:auto;display:none}
"""

HEAD = f"""<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Baloo+Chettan+2:wght@500;600;700;800&display=swap">
<style>{STYLE}</style>"""


def nav(active: str, ask_bar: bool) -> str:
    def cls(name):
        return "active" if name == active else ""
    ask = """<button class="ask-bar" onclick="showOverlay()">
<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
<rect x="9" y="2.5" width="6" height="11.5" rx="3" fill="#fff"></rect><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3.5M8.5 21.5h7"></path></svg>
Ask or tell me</button>""" if ask_bar else ""
    return f"""<nav class="navbar">
{ask}
<div class="nav-row">
<a class="{cls('home')}" href="/">Home</a>
<a class="{cls('coming-up')}" href="/coming-up">Coming up</a>
<a class="{cls('orders')}" href="/orders">Orders</a>
</div>
</nav>"""


def overlay_block() -> str:
    return """<div id="overlay"><div class="wrap">
<div id="overlay-close" style="display:none;text-align:right;margin-bottom:4px">
<button onclick="closeOverlay()" aria-label="Close" style="width:48px;height:48px;border-radius:50%;background:#D3E6D6;border:0;cursor:pointer">
<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#12352B" stroke-width="2.6" stroke-linecap="round"><path d="M5 5l14 14M19 5L5 19"></path></svg>
</button></div>
<div id="idle" style="text-align:center">
<div id="mic" style="width:160px;height:160px;border-radius:50%;background:var(--green);border:12px solid #C3DFCA;
box-sizing:border-box;margin:40px auto 24px;display:flex;align-items:center;justify-content:center;cursor:pointer">
<svg width="68" height="68" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
<rect x="9" y="2.5" width="6" height="11.5" rx="3" fill="#fff"></rect><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3.5M8.5 21.5h7"></path></svg>
</div>
<div id="status" style="font-size:22px;font-weight:700">Tap and tell me</div>
</div>
<div id="result" style="text-align:left;display:none"></div>
<div id="error" style="color:var(--red);font-weight:600;margin-top:12px;text-align:center"></div>
</div></div>"""


# Shared recording + rendering logic. Works whether the mic/idle/result elements live
# directly on the page (Home) or inside the #overlay (Coming up, All orders).
VOICE_JS = """
let recorder=null, chunks=[], recording=false, draftId=null, autoStop=null;
const micEl=document.getElementById('mic'), statusEl=document.getElementById('status');
const resultEl=document.getElementById('result'), errorEl=document.getElementById('error');
const overlayEl=document.getElementById('overlay'), closeEl=document.getElementById('overlay-close');

function showOverlay() {
  if (overlayEl) overlayEl.style.display='block';
  startRecording();
}
function closeOverlay() {
  if (overlayEl) overlayEl.style.display='none';
  showIdle('Tap and tell me');
}
function showIdle(msg) {
  document.getElementById('idle').style.display='block';
  resultEl.style.display='none';
  if (closeEl) closeEl.style.display='none';
  statusEl.textContent=msg;
  micEl.style.background='var(--green)';
}

async function startRecording() {
  errorEl.textContent=''; resultEl.style.display='none';
  document.getElementById('idle').style.display='block';
  if (closeEl) closeEl.style.display='none';
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({audio:true}); }
  catch(e) { errorEl.textContent='Could not use the microphone.'; return; }
  chunks=[];
  recorder=new MediaRecorder(stream);
  recorder.ondataavailable=e=>{ if(e.data.size>0) chunks.push(e.data); };
  recorder.onstop=()=>{ stream.getTracks().forEach(t=>t.stop()); clearTimeout(autoStop); send(); };
  recorder.start(); recording=true;
  micEl.style.background='var(--red)'; statusEl.textContent='Listening...';
  autoStop=setTimeout(()=>stopRecording(), 25000);
}
function stopRecording() { if(recorder && recording) { recording=false; recorder.stop(); } }

async function send() {
  statusEl.textContent='Thinking...';
  const mime = recorder.mimeType || 'audio/webm';
  const ext = mime.includes('mp4') ? 'm4a' : mime.includes('ogg') ? 'ogg' : 'webm';
  const blob = new Blob(chunks, {type: mime});
  const form = new FormData();
  form.append('audio', blob, 'recording.'+ext);
  if (draftId) form.append('draft_id', draftId);
  try {
    const res = await fetch('/api/voice', {method:'POST', body: form});
    const data = await res.json();
    if (!res.ok) { errorEl.textContent = data.error || 'Something went wrong.'; showIdle('Tap and tell me'); return; }
    render(data);
  } catch(e) { errorEl.textContent='Could not reach the server.'; showIdle('Tap and tell me'); }
}

function hearIt(text) {
  try {
    const u = new SpeechSynthesisUtterance(text);
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  } catch(e) { /* no speech support -- the text is already on screen */ }
}

async function render(data) {
  document.getElementById('idle').style.display='none';
  resultEl.style.display='block';
  if (closeEl) closeEl.style.display='block';

  if (data.type === 'draft' && data.kind === 'order') {
    draftId = data.draft_id;
    const items = data.items.map(i => `${i.quantity} ${i.product_name}`).join(', ');
    resultEl.innerHTML = `
      <h2>Is this right?</h2>
      <div class="card">
        <div style="font-size:26px;font-weight:800">${items}</div>
        <div style="font-size:19px;font-weight:600">for ${data.customer_name}${data.new_customer_name ? ' (new customer)' : ''}</div>
        <div class="yellow"><div>She will ${data.method === 'delivery' ? 'get it delivered' : 'pick it up'} on</div>
        <div style="font-size:22px;font-weight:700">${data.due_date_spoken}</div></div>
        <div style="display:flex;justify-content:space-between;font-size:18px;font-weight:700">
        <span>Total</span><span style="font-size:26px">₹${data.total}</span></div>
      </div>
      <div style="font-size:15px;color:var(--muted)">You said: &ldquo;${data.transcript}&rdquo;</div>
      <button class="btn btn-green" onclick="confirmDraft()">Correct</button>
      <button class="btn btn-outline" onclick="changeBySpeaking()">Change it by speaking</button>`;
  } else if (data.type === 'draft' && data.kind === 'reminder') {
    draftId = data.draft_id;
    resultEl.innerHTML = `
      <h2>Is this right?</h2>
      <div class="card"><div style="font-size:24px;font-weight:800">${data.text}</div></div>
      <div style="font-size:15px;color:var(--muted)">You said: &ldquo;${data.transcript}&rdquo;</div>
      <button class="btn btn-green" onclick="confirmDraft()">Correct</button>
      <button class="btn btn-outline" onclick="changeBySpeaking()">Change it by speaking</button>`;
  } else if (data.type === 'question') {
    draftId = data.draft_id || null;
    resultEl.innerHTML = `
      <h2>One thing...</h2>
      <div class="card" style="font-size:22px;font-weight:700">${data.question}</div>
      <button class="btn btn-green" onclick="changeBySpeaking()">Tap to answer</button>`;
  } else if (data.type === 'unpaid' || data.type === 'customer_total' || data.type === 'product_total') {
    draftId = null;
    await renderAnswer(data);
  } else {
    resultEl.innerHTML = `<div class="card">${data.question || 'Sorry, something went wrong.'}</div>
      <button class="btn btn-outline" onclick="closeOverlay()">OK</button>`;
  }
}

async function renderAnswer(data) {
  const res = await fetch('/api/orders?paid=all');
  const all = (await res.json()).orders;
  const matched = new Set(data.order_ids || []);
  const rows = all.map(o => {
    const hit = matched.has(o.id);
    const items = o.items.map(i => `${i.quantity} ${i.product_name}`).join(', ');
    const bg = hit ? 'var(--yellow)' : 'var(--grey)';
    const ink = hit ? 'var(--ink)' : 'var(--muted)';
    const size = hit ? '26px' : '19px';
    const tagBg = o.paid_at ? '#fff' : (hit ? '#fff' : 'var(--grey)');
    return `<div style="background:${bg};color:${ink};border-radius:20px;padding:14px 16px;margin-bottom:10px;
      display:flex;justify-content:space-between;gap:10px">
      <div style="min-width:0">
        <div style="font-size:19px;font-weight:700">${o.customer_name}</div>
        <div style="font-size:15px">${items}</div>
      </div>
      <div style="flex:none;text-align:right">
        <div style="font-size:${size};font-weight:800">₹${o.total}</div>
        <div style="font-size:14px;font-weight:700">${o.paid_at ? 'Paid' : 'Not paid'}</div>
      </div>
    </div>`;
  }).join('') || '<div class="card">No orders yet.</div>';

  resultEl.innerHTML = `
    <div style="font-size:15px;color:var(--muted)">You asked</div>
    <h1 style="font-size:22px;margin:2px 0 14px">${data.transcript}</h1>
    <div style="background:var(--header);color:#fff;border-radius:20px;padding:16px 18px;margin-bottom:16px">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px">
        <div style="font-size:42px;font-weight:800">₹${data.total}</div>
        <button onclick="hearIt(${JSON.stringify(data.spoken)})" style="min-height:44px;padding:0 16px;border:0;
        border-radius:22px;background:#fff;color:var(--ink);font:600 16px 'Baloo Chettan 2',system-ui,sans-serif;cursor:pointer">Hear it</button>
      </div>
      <div style="font-size:17px;font-weight:500">${data.spoken}</div>
    </div>
    ${rows}
    <button class="btn btn-outline" onclick="closeOverlay()">Done</button>`;
}

function changeBySpeaking() { startRecording(); }
async function confirmDraft() {
  const res = await fetch(`/api/drafts/${draftId}/confirm`, {method:'POST'});
  const data = await res.json();
  if (!res.ok) { errorEl.textContent = data.detail || 'Could not save.'; return; }
  draftId = null;
  showIdle('Saved. Tap and tell me');
  if (overlayEl) overlayEl.style.display='none';
}

micEl.addEventListener('click', () => { if (recording) stopRecording(); else startRecording(); });
"""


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
{nav('home', ask_bar=False)}
<script>{VOICE_JS}</script>""")


@app.get("/coming-up", response_class=HTMLResponse)
def coming_up_page():
    return HTMLResponse(f"""<head><title>Coming up</title>{HEAD}</head>
<div class="wrap"><h1>Coming up</h1><div id="list">Loading...</div></div>
{overlay_block()}
{nav('coming-up', ask_bar=True)}
<script>
{VOICE_JS}
let doneIds = new Set();
let reminders = [];

async function load() {{
  const res = await fetch('/api/upcoming');
  reminders = (await res.json()).reminders;
  draw();
}}

function draw() {{
  const list = document.getElementById('list');
  if (!reminders.length) {{ list.innerHTML = '<div class="card">Nothing coming up.</div>'; return; }}
  let html = '';
  let lastLabel = null;
  for (const r of reminders) {{
    if (r.day_label !== lastLabel) {{
      lastLabel = r.day_label;
      const today = r.day_label.startsWith('Today');
      html += `<h2 class="day-head${{today ? ' today' : ''}}">${{r.day_label}}</h2>`;
    }}
    const on = doneIds.has(r.id);
    html += `<div class="card" style="background:${{on ? 'var(--grey)' : '#fff'}};display:flex;align-items:center;justify-content:space-between;gap:12px">
      <div style="min-width:0">
        <div style="font-size:20px;font-weight:700;text-decoration:${{on ? 'line-through' : 'none'}}">${{r.what}}</div>
        <div style="font-size:16px;color:var(--muted)">${{r.detail}}</div>
      </div>
      <button onclick="toggleDone(${{r.id}})" style="flex:none;width:84px;min-height:48px;border-radius:16px;
      border:2.5px solid ${{on ? '#6B7F76' : 'var(--green)'}};background:#fff;color:${{on ? 'var(--ink)' : '#0F6A40'}};
      font:700 16px 'Baloo Chettan 2',system-ui,sans-serif;cursor:pointer">${{on ? 'Undo' : 'Done'}}</button>
    </div>`;
  }}
  list.innerHTML = html;
}}

async function toggleDone(id) {{
  const action = doneIds.has(id) ? 'undone' : 'done';
  if (action === 'done') doneIds.add(id); else doneIds.delete(id);
  draw();
  await fetch(`/api/reminders/${{id}}`, {{method:'PATCH', headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{action}})}});
}}
load();
</script>""")


@app.get("/orders", response_class=HTMLResponse)
def orders_page():
    return HTMLResponse(f"""<head><title>All orders</title>{HEAD}</head>
<div class="wrap">
<h1>All orders</h1>
<div style="display:flex;gap:8px;margin:12px 0">
<button class="pill active" id="f-all" onclick="setFilter('all')">All</button>
<button class="pill" id="f-no" onclick="setFilter('no')">Not paid</button>
<button class="pill" id="f-yes" onclick="setFilter('yes')">Paid</button>
</div>
<div id="summary" style="font-size:18px;font-weight:600;margin-bottom:12px"></div>
<div id="list">Loading...</div>
</div>
{overlay_block()}
{nav('orders', ask_bar=True)}
<script>
{VOICE_JS}
let filter = 'all';
function setFilter(f) {{
  filter = f;
  for (const id of ['all','no','yes']) document.getElementById('f-'+id).classList.toggle('active', id === f);
  load();
}}
async function load() {{
  const res = await fetch('/api/orders?paid=' + filter);
  const data = await res.json();
  const list = document.getElementById('list');
  const sum = data.orders.reduce((n, o) => n + o.total, 0);
  const suffix = filter === 'no' ? ' to collect' : '';
  document.getElementById('summary').textContent = `${{data.orders.length}} orders, ₹${{sum}}${{suffix}}`;
  if (!data.orders.length) {{ list.innerHTML = '<div class="card">No orders.</div>'; return; }}
  list.innerHTML = data.orders.map(o => {{
    const items = o.items.map(i => `${{i.quantity}} ${{i.product_name}}`).join(', ');
    const when = new Date(o.due_date + 'T00:00:00').toLocaleDateString('en-IN', {{weekday:'short', day:'numeric', month:'short'}});
    const paidLabel = o.paid_at ? 'Paid' : 'Not paid';
    const tagBg = o.paid_at ? 'var(--grey)' : 'var(--yellow)';
    return `<div class="card" onclick="togglePaid(${{o.id}}, ${{o.paid_at ? 'true' : 'false'}})" style="cursor:pointer;
    display:flex;justify-content:space-between;gap:12px">
      <div style="min-width:0">
        <div style="font-size:21px;font-weight:700">${{o.customer_name}}</div>
        <div style="font-size:17px">${{items}}</div>
        <div style="font-size:15px;color:var(--muted)">${{when}}, ${{o.method}}</div>
      </div>
      <div style="flex:none;text-align:right;display:flex;flex-direction:column;align-items:flex-end;gap:6px">
        <div style="font-size:22px;font-weight:800">₹${{o.total}}</div>
        <div class="tag" style="background:${{tagBg}}">${{paidLabel}}</div>
      </div>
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
