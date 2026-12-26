"""Web server: the local WhatsApp-style simulator and the WhatsApp Cloud API webhook.

Run:  python -m daftarji.cli serve   ->   http://127.0.0.1:8000
When WHATSAPP_* settings are present in .env, every message also goes to real WhatsApp,
and the owner can talk to Daftarji from their phone (see docs/WHATSAPP_SETUP.md).

Without WhatsApp, each browser gets its own copy of the demo (see daftarji/visitors.py);
DAFTARJI_PER_VISITOR=0 makes everyone share one notebook."""
from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from daftarji import config
from daftarji.agent.agent import Agent
from daftarji.channels.base import MemoryChannel, TeeChannel
from daftarji.channels.whatsapp import WhatsAppChannel, WhatsAppConfig, parse_webhook, verify_signature
from daftarji.ingest.uploads import MAX_BYTES, UploadError, save_upload
from daftarji.channels.sheets import SheetsClient, SheetsConfig, SheetsMirror
from daftarji.ledger.store import SCHEMA, Ledger
from daftarji.visitors import VALID_ID, Visitors, Workspace

log = logging.getLogger("daftarji")
app = FastAPI(title="Daftarji")
ledger = Ledger()
memory = MemoryChannel()
wa_cfg = WhatsAppConfig()
wa_channel = WhatsAppChannel(wa_cfg) if wa_cfg.enabled else None
channel = TeeChannel(memory, wa_channel) if wa_channel else memory
agent = Agent(ledger, channel)
sheets_cfg = SheetsConfig()
sheets_client = SheetsClient(sheets_cfg) if sheets_cfg.enabled else None
if sheets_client:
    agent.attach_sheets(SheetsMirror(ledger, sheets_client))
main = Workspace(ledger, memory, channel, agent)  # WhatsApp, the scheduler, and clients without a cookie
COOKIE = "daftarji_demo"
PER_VISITOR = os.getenv("DAFTARJI_PER_VISITOR", "1") != "0" and not wa_cfg.enabled
seen_wa_ids: set[str] = set()  # WhatsApp may deliver the same webhook twice


class Say(BaseModel):
    shop: str
    text: str


class Press(BaseModel):
    shop: str
    payload: str
    label: str = ""


class ShopOnly(BaseModel):
    shop: str


def _copy_clean(target: sqlite3.Connection):
    """The freshly prepared demo, written over `target`."""
    from daftarji.cli import snapshot_path

    if snapshot_path().exists():
        src = sqlite3.connect(snapshot_path())
        src.backup(target)
        src.close()
    else:  # `serve` without prepare-demo: start from the shared notebook
        with main.lock:
            main.ledger.db.backup(target)


def _new_copy(folder: Path) -> Workspace:
    db = sqlite3.connect(folder / "ledger.db")
    _copy_clean(db)
    db.close()
    L = Ledger(folder / "ledger.db")
    L.files_dir = folder  # its reports and uploaded statements stay its own
    mem = MemoryChannel()
    a = Agent(L, mem)
    if sheets_client:
        a.attach_sheets(SheetsMirror(L, sheets_client))
    return Workspace(L, mem, mem, a, folder)


visitors = Visitors(config.DB_PATH.parent / "visitors", _new_copy)


def workspace(request: Request) -> Workspace:
    """This browser's own copy of the demo."""
    vid = request.cookies.get(COOKIE, "")
    return visitors.get(vid) if PER_VISITOR and VALID_ID.fullmatch(vid) else main


def _safe(ws: Workspace, fn, shop: str, *args):
    """Agent errors must never crash the server or leave the owner without an answer."""
    with ws.lock:
        try:
            fn(shop, *args)
            ws.agent.after_step(shop)
        except Exception as e:  # noqa: BLE001
            log.exception("agent step failed")
            try:
                ws.channel.send_text(shop, f"⚠ صار خطأ: {type(e).__name__}. ما تغيّر إشي بالدفتر.")
            except Exception:  # noqa: BLE001
                pass


@app.get("/")
def index(request: Request):
    page = FileResponse(Path(__file__).parent / "channels" / "simulator.html", headers={"Cache-Control": "no-cache"})
    if PER_VISITOR and not VALID_ID.fullmatch(request.cookies.get(COOKIE, "")):
        page.set_cookie(COOKIE, secrets.token_urlsafe(16), max_age=7 * 86400, httponly=True, samesite="lax")
    return page


@app.get("/api/status")
def status():
    return {"llm": agent.use_llm, "model": config.DEEPSEEK_MODEL if agent.use_llm else "offline",
            "whatsapp": wa_cfg.enabled, "sheets": sheets_cfg.url if sheets_cfg.enabled else "", "today": config.TODAY.isoformat(), "private_copy": PER_VISITOR,
            "version": os.environ.get("RENDER_GIT_COMMIT", "")[:7], "shops": ledger.shops()}


FONTS = config.ROOT / "docs" / "fonts"


@app.get("/api/sample-statement")
def sample_statement(shop: str = Query(...)):
    """The shop's November statement (synthetic), so a visitor can download it and send it back
    through «ابعت كشف البنك» exactly as an owner would send the file from the bank's app."""
    _known_shop(shop)
    folder = config.DATA_DIR / "shops" / shop / "statements"
    files = sorted(folder.glob("2026-11.*"))
    if not files:
        raise HTTPException(404, "no sample statement")
    f = files[0]
    name = f"كشف تجريبي - {ledger.shop(shop)['name_ar']} - تشرين الثاني 2026{f.suffix}"
    return FileResponse(f, filename=name)


@app.get("/fonts/{name}")
def font(name: str):
    path = (FONTS / name).resolve()
    if path.parent != FONTS.resolve() or path.suffix not in {".woff2", ".css"} or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "max-age=86400"})


@app.get("/api/summary")
def summary(shop: str, ws: Workspace = Depends(workspace)):
    """The owner's dashboard: what is owed, who is late, what waits for their tap. Read-only."""
    _known_shop(shop)
    ledger = ws.ledger
    debts = ledger.open_debts(shop)
    overdue = ws.agent.tools.list_overdue(shop)
    pending = ledger.pending(shop)
    kinds = {}
    for a in pending:
        kinds[a["kind"]] = kinds.get(a["kind"], 0) + 1
    from daftarji.money import fmt
    return {"outstanding": fmt(sum(d.remaining_fils for d in debts)),
            "customers_owing": len({d.customer_id for d in debts}),
            "overdue_total": overdue["total"], "overdue_count": overdue["count"],
            "pending": len(pending), "pending_kinds": kinds,
            "unmatched_transfers": len(ledger.transfers(shop, status="new"))}


@app.get("/api/examples")
def examples(shop: str, ws: Workspace = Depends(workspace)):
    """Example commands that use real (synthetic) names from the selected shop."""
    ledger = ws.ledger
    customers = ledger.customers(shop)
    overdue = ws.agent.tools.list_overdue(shop)["customers"]
    named = [c["name"] for c in overdue if not c["name"].startswith(("أبو", "أم"))]
    kunya = [c["name"] for c in overdue if c["name"].startswith("أبو")]
    payer_ids = set(ledger.alias_memory(shop).values())
    recent = [customers[cid]["ledger_name"] for cid in payer_ids if cid in customers][:1]
    ex = ["سكّرلي حساب تشرين وذكّر اللي صارلهم أكثر من شهر", "مين لسّا عليه من الشهر الماضي؟"]
    if kunya:
        ex.append(f"سجّل على {kunya[0]} ليرتين وبريزة")
    if named:
        ex.append(f"قديش على {named[0]}؟")
        ex.append(f"{named[0]} دفع ليرة كاش")
    if recent:
        ex.append(f"هل حوّل {recent[0]}؟")
    ex += ["قديش بعت امبارح؟", "ابعتلي تقرير تشرين"]
    return ex


@app.get("/api/messages")
def messages(shop: str, response: Response, after: int = 0, ws: Workspace = Depends(workspace)):
    response.headers["X-Demo-Epoch"] = ws.epoch
    return ws.memory.since(shop, after)


@app.post("/api/send")
def send(body: Say, ws: Workspace = Depends(workspace)):
    text = body.text.strip()[: config.MAX_MESSAGE_CHARS]
    if not text:
        return {"ok": False}
    ws.memory.owner_said(body.shop, text)
    _safe(ws, ws.agent.handle_text, body.shop, text)
    return {"ok": True}


@app.post("/api/button")
def button(body: Press, ws: Workspace = Depends(workspace)):
    if body.label:
        ws.memory.owner_said(body.shop, f"[{body.label}]")
    _safe(ws, ws.agent.handle_button, body.shop, body.payload)
    return {"ok": True}


def _receive_statement(shop: str, name: str, data: bytes, mime: str = "", ws: Workspace = main):
    """Save an uploaded statement and let the agent read it. Runs under the workspace lock."""
    try:
        path = save_upload(shop, name, data, mime, ws.folder)
    except UploadError as e:
        ws.channel.send_text(shop, f"⚠ {e}")
        return
    ws.agent.handle_upload(shop, path)


def _known_shop(shop: str) -> str:
    if shop not in {s["id"] for s in ledger.shops()}:  # the shop id also names a folder: never trust it blindly
        raise HTTPException(404, "unknown shop")
    return shop


@app.post("/api/upload")
async def upload(request: Request, shop: str, name: str, ws: Workspace = Depends(workspace)):
    """Simulator 📎: the file's bytes are the request body (no multipart dependency needed)."""
    _known_shop(shop)
    data = await request.body()
    if len(data) > MAX_BYTES:
        raise HTTPException(413)
    ws.memory.owner_said(shop, f"📎 {Path(name).name}")
    await run_in_threadpool(_safe, ws, _receive_statement, shop, name, data,
                            request.headers.get("content-type", ""), ws)
    return {"ok": True}


@app.post("/api/weekly")
def weekly(body: ShopOnly, ws: Workspace = Depends(workspace)):
    _safe(ws, ws.agent.weekly_review, body.shop)
    return {"ok": True}


@app.post("/api/reset")
def reset(ws: Workspace = Depends(workspace)):
    import threading
    from daftarji.cli import prepare_demo, snapshot_path

    with ws.lock:
        if ws is main and not snapshot_path().exists():
            prepare_demo()
        else:  # fast path: copy the clean demo back (a full rebuild takes minutes on a small server)
            _copy_clean(ws.ledger.db)
        ws.ledger.db.executescript(SCHEMA)  # a copy made by an older version may lack a table
        ws.memory.messages.clear()
        ws.new_epoch()

    def resync():
        with ws.lock:
            _sync_sheet(ws)

    threading.Thread(target=resync, daemon=True).start()
    return {"ok": True}


def _sync_sheet(ws: Workspace = main):
    if ws.agent.sheets:
        try:
            ws.agent.sheets.sync_all()
        except Exception:  # noqa: BLE001 — the demo still works without the sheet
            log.exception("Google Sheets sync failed")


@app.get("/reports/{shop}/{name}")
def report_file(shop: str, name: str, ws: Workspace = Depends(workspace)):
    reports = ((ws.folder or config.DATA_DIR) / "reports").resolve()
    path = (reports / shop / name).resolve()
    if path.parent.parent != reports or path.suffix != ".pdf" or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf")


# ------------------------------------------------------------ weekly review on a schedule (no chat needed)
@app.on_event("startup")
def start_scheduler():
    import threading
    import time
    from datetime import datetime

    def loop():
        done = None
        while True:
            now = config.local_now()
            if now.weekday() == 5 and now.hour == 9 and done != now.date():  # Saturday 9:00
                done = now.date()
                for ws in [main, *visitors.active()]:
                    for shop in ws.ledger.shops():
                        _safe(ws, ws.agent.weekly_review, shop["id"])
            time.sleep(60)

    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=_sync_sheet, daemon=True).start()  # the sheet shows today's balances from the start


# ------------------------------------------------------------ WhatsApp Cloud API webhook
@app.get("/webhook")
def webhook_verify(mode: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
                   challenge: str = Query("", alias="hub.challenge")):
    if mode == "subscribe" and wa_cfg.verify_token and token == wa_cfg.verify_token:
        return PlainTextResponse(challenge)
    raise HTTPException(403)


@app.post("/webhook")
async def webhook(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not verify_signature(wa_cfg.app_secret, body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(401)
    for ev in parse_webhook(json.loads(body or b"{}")):
        if ev.get("id") in seen_wa_ids:
            continue
        seen_wa_ids.add(ev.get("id"))
        shop = wa_cfg.shop_for_phone(ev["from"])
        if not shop:  # only the registered owner's number can command the agent
            log.warning("ignored WhatsApp message from an unregistered number")
            continue
        if ev["kind"] == "text":
            memory.owner_said(shop, ev["value"])
            background.add_task(_safe, main, agent.handle_text, shop, ev["value"])
        elif ev["kind"] == "document":
            memory.owner_said(shop, f"📎 {ev.get('filename', '')}")
            background.add_task(_safe, main, _whatsapp_statement, shop, ev)
        elif ev["kind"] == "image":
            background.add_task(_safe, main, channel.send_text, shop,
                                "📷 وصلتني صورة. لحتى أطابق التحويلات بحتاج ملف الكشف نفسه: من تطبيق البنك "
                                "نزّل كشف الحساب CSV أو Excel أو PDF وابعته هون كملف (مستند).")
        else:
            memory.owner_said(shop, f"[{ev.get('label', '')}]")
            background.add_task(_safe, main, agent.handle_button, shop, ev["value"])
    return {"ok": True}  # answer Meta fast; the agent works in the background


def _whatsapp_statement(shop: str, ev: dict):
    data, mime = wa_channel.download_media(ev["value"])
    _receive_statement(shop, ev.get("filename") or "statement", data, ev.get("mime") or mime)
