"""The shop's ledger (SQLite) and the approval gate.

Rule enforced here, not by the language model: the agent can only *propose* actions.
`decide()` executes an action only after the owner approves it, records who/when/why
in the audit log, and every executed action can be undone. There is no action type
that moves money — it does not exist in the code."""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from daftarji.config import DATA_DIR, DB_PATH, OVERDUE_DAYS, REMINDER_COOLDOWN_DAYS, TODAY, local_now
from daftarji.matching.engine import Debt

SCHEMA = """
CREATE TABLE IF NOT EXISTS shops(id TEXT PRIMARY KEY, name_ar TEXT, format TEXT);
CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, shop_id TEXT, ledger_name TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS debts(id TEXT PRIMARY KEY, shop_id TEXT, customer_id TEXT, date TEXT,
    amount_fils INTEGER, note TEXT, created_by TEXT DEFAULT 'seed');
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id TEXT, debt_id TEXT,
    amount_fils INTEGER, date TEXT, source TEXT, transfer_ref TEXT, action_id INTEGER);
CREATE TABLE IF NOT EXISTS transfers(ref TEXT, shop_id TEXT, date TEXT, amount_fils INTEGER,
    sender TEXT, alias TEXT, description TEXT, status TEXT DEFAULT 'new', PRIMARY KEY(shop_id, ref));
CREATE TABLE IF NOT EXISTS aliases(shop_id TEXT, alias TEXT, customer_id TEXT, PRIMARY KEY(shop_id, alias));
CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id TEXT, kind TEXT,
    payload TEXT, summary TEXT, score INTEGER, status TEXT DEFAULT 'pending', created_at TEXT,
    decided_at TEXT, decided_by TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id TEXT, customer_id TEXT,
    sent_on TEXT, text TEXT, action_id INTEGER);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, shop_id TEXT, actor TEXT,
    action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS state(shop_id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id TEXT, action_ids TEXT);
CREATE TABLE IF NOT EXISTS chat(id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id TEXT, role TEXT, text TEXT);
CREATE INDEX IF NOT EXISTS payments_by_debt ON payments(debt_id);
"""


class ApprovalRequired(Exception):
    pass


class Ledger:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.files_dir: Path | None = None  # where this ledger's reports go (None: the data folder)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._migrate_transfers_key()
        self.db.executescript(SCHEMA)
        # side effects of executed actions (e.g. sending a WhatsApp message) plug in here
        self.on_send_reminder: Callable[..., None] | None = None
        # told about every executed / undone action (the Google Sheets mirror listens here)
        self.on_change: Callable[[dict, str, str], None] | None = None

    # ---------------------------------------------------------------- setup
    def _migrate_transfers_key(self):
        """Bank references are unique per bank, not across shops: older databases keyed transfers
        by ref alone, so a second shop's transfer with the same ref was silently dropped."""
        cols = {r["name"]: r["pk"] for r in self.db.execute("PRAGMA table_info(transfers)")}
        if cols and cols.get("shop_id") == 0:
            self.db.execute("ALTER TABLE transfers RENAME TO transfers_old")
            self.db.executescript(SCHEMA)
            self.db.execute("INSERT OR IGNORE INTO transfers(ref,shop_id,date,amount_fils,sender,alias,description,status) "
                            "SELECT ref,shop_id,date,amount_fils,sender,alias,description,status FROM transfers_old")
            self.db.execute("DROP TABLE transfers_old")
            self.db.commit()

    def reset_from_seeds(self, shops_dir: Path = DATA_DIR / "shops"):
        for t in ("shops", "customers", "debts", "payments", "transfers", "aliases", "actions",
                  "reminders", "audit", "state", "batches", "chat"):
            self.db.execute(f"DELETE FROM {t}")
        for seed_path in sorted(shops_dir.glob("*/ledger_seed.json")):
            seed = json.loads(seed_path.read_text(encoding="utf-8"))
            s = seed["shop"]
            self.db.execute("INSERT INTO shops VALUES(?,?,?)", (s["id"], s["name_ar"], s["format"]))
            self.db.executemany("INSERT INTO customers VALUES(?,?,?,?)",
                                [(c["id"], s["id"], c["ledger_name"], c["phone"]) for c in seed["customers"]])
            self.db.executemany("INSERT INTO debts(id,shop_id,customer_id,date,amount_fils,note) VALUES(?,?,?,?,?,?)",
                                [(d["id"], s["id"], d["customer_id"], d["date"], d["amount_fils"], d["note"])
                                 for d in seed["debts"]])
            self.db.executemany(
                "INSERT INTO payments(shop_id,debt_id,amount_fils,date,source) VALUES(?,?,?,?, 'cash')",
                [(s["id"], p["debt_id"], p["amount_fils"], p["date"]) for p in seed["cash_payments"]])
        self.db.commit()

    # ---------------------------------------------------------------- reads
    def shops(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM shops ORDER BY id")]

    def shop(self, shop_id: str) -> dict:
        return dict(self.db.execute("SELECT * FROM shops WHERE id=?", (shop_id,)).fetchone())

    def customers(self, shop_id: str) -> dict[str, dict]:
        return {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM customers WHERE shop_id=?", (shop_id,))}

    def debts_with_remaining(self, shop_id: str, as_of: date | None = None) -> list[Debt]:
        as_of = as_of or TODAY
        rows = self.db.execute("""
            SELECT d.id, d.customer_id, d.date, d.amount_fils,
                   d.amount_fils - COALESCE((SELECT SUM(p.amount_fils) FROM payments p WHERE p.debt_id=d.id), 0) AS rem
            FROM debts d WHERE d.shop_id=? AND date(d.date) <= ?""", (shop_id, as_of.isoformat()))
        return [Debt(r["id"], r["customer_id"], datetime.fromisoformat(r["date"]).date(), r["amount_fils"], r["rem"])
                for r in rows]

    def open_debts(self, shop_id: str) -> list[Debt]:
        return [d for d in self.debts_with_remaining(shop_id) if d.remaining_fils > 0]

    def balance(self, shop_id: str, customer_id: str) -> tuple[int, list[Debt]]:
        ds = [d for d in self.open_debts(shop_id) if d.customer_id == customer_id]
        return sum(d.remaining_fils for d in ds), sorted(ds, key=lambda d: d.date)

    def alias_memory(self, shop_id: str) -> dict[str, str]:
        return {r["alias"]: r["customer_id"] for r in
                self.db.execute("SELECT alias, customer_id FROM aliases WHERE shop_id=?", (shop_id,))}

    def transfers(self, shop_id: str, status: str | None = None, month: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM transfers WHERE shop_id=?", [shop_id]
        if status:
            q += " AND status=?"
            args.append(status)
        if month:
            q += " AND substr(date,1,7)=?"
            args.append(month)
        return [dict(r) for r in self.db.execute(q + " ORDER BY date, ref", args)]

    def last_reminder(self, shop_id: str, customer_id: str) -> date | None:
        r = self.db.execute("SELECT MAX(sent_on) m FROM reminders WHERE shop_id=? AND customer_id=?",
                            (shop_id, customer_id)).fetchone()
        return date.fromisoformat(r["m"]) if r and r["m"] else None

    def action(self, action_id: int) -> dict:
        r = self.db.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
        if not r:
            raise KeyError(action_id)
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        return d

    def pending(self, shop_id: str) -> list[dict]:
        return [self.action(r["id"]) for r in
                self.db.execute("SELECT id FROM actions WHERE shop_id=? AND status='pending' ORDER BY id", (shop_id,))]

    def get_state(self, shop_id: str) -> dict:
        r = self.db.execute("SELECT data FROM state WHERE shop_id=?", (shop_id,)).fetchone()
        return json.loads(r["data"]) if r else {}

    def set_state(self, shop_id: str, data: dict):
        self.db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (shop_id, json.dumps(data, ensure_ascii=False)))
        self.db.commit()

    def remember(self, shop_id: str, role: str, text: str):
        """One line of the conversation, so the next message can refer to it («ابعتله تذكير»)."""
        self.db.execute("INSERT INTO chat(shop_id,role,text) VALUES(?,?,?)", (shop_id, role, text))
        self.db.commit()

    def recent_chat(self, shop_id: str, limit: int) -> list[dict]:
        rows = self.db.execute("SELECT role, text FROM chat WHERE shop_id=? ORDER BY id DESC LIMIT ?", (shop_id, limit))
        return [{"role": r["role"], "content": r["text"]} for r in rows][::-1]

    def create_batch(self, shop_id: str, action_ids: list[int]) -> int:
        """Short id for a group of actions (WhatsApp button payloads are limited to 256 chars)."""
        cur = self.db.execute("INSERT INTO batches(shop_id, action_ids) VALUES(?,?)", (shop_id, json.dumps(action_ids)))
        self.db.commit()
        return cur.lastrowid

    def batch(self, batch_id: int) -> list[int]:
        return json.loads(self.db.execute("SELECT action_ids FROM batches WHERE id=?", (batch_id,)).fetchone()[0])

    # ---------------------------------------------------------------- writes that need no approval
    def store_transfers(self, shop_id: str, txs) -> int:
        n = 0
        for t in txs:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO transfers(ref,shop_id,date,amount_fils,sender,alias,description) VALUES(?,?,?,?,?,?,?)",
                (t.ref, shop_id, t.date.isoformat(), t.amount_fils, t.sender, t.alias, t.description))
            n += cur.rowcount
        self.db.commit()
        return n

    def audit(self, shop_id: str, actor: str, action: str, detail: dict):
        self.db.execute("INSERT INTO audit(ts,shop_id,actor,action,detail) VALUES(?,?,?,?,?)",
                        (local_now().isoformat(timespec="seconds"), shop_id, actor, action,
                         json.dumps(detail, ensure_ascii=False)))
        self.db.commit()

    # ---------------------------------------------------------------- the approval gate
    def propose(self, shop_id: str, kind: str, payload: dict, summary: str, score: int | None = None) -> int:
        if kind not in EXECUTORS:
            raise ValueError(f"unknown action kind {kind}")
        cur = self.db.execute(
            "INSERT INTO actions(shop_id,kind,payload,summary,score,created_at) VALUES(?,?,?,?,?,?)",
            (shop_id, kind, json.dumps(payload, ensure_ascii=False), summary, score,
             local_now().isoformat(timespec="seconds")))
        self.db.commit()
        self.audit(shop_id, "agent", f"propose:{kind}", {"action_id": cur.lastrowid, **payload})
        return cur.lastrowid

    def decide(self, action_id: int, approve: bool, actor: str = "owner") -> dict:
        a = self.action(action_id)
        if a["status"] != "pending":
            return {"ok": False, "error": f"هذا الطلب {a['status']} مسبقًا"}
        now = local_now().isoformat(timespec="seconds")
        if not approve:
            self.db.execute("UPDATE actions SET status='rejected', decided_at=?, decided_by=? WHERE id=?",
                            (now, actor, action_id))
            self.db.commit()
            self.audit(a["shop_id"], actor, f"reject:{a['kind']}", {"action_id": action_id})
            return {"ok": True, "status": "rejected"}
        try:
            result = EXECUTORS[a["kind"]](self, a)
        except ValueError as e:
            self.db.rollback()
            self.db.execute("UPDATE actions SET status='failed', decided_at=?, decided_by=?, result=? WHERE id=?",
                            (now, actor, str(e), action_id))
            self.db.commit()
            return {"ok": False, "error": str(e)}
        self.db.execute("UPDATE actions SET status='executed', decided_at=?, decided_by=?, result=? WHERE id=?",
                        (now, actor, json.dumps(result, ensure_ascii=False), action_id))
        self.db.commit()
        self.audit(a["shop_id"], actor, f"approve:{a['kind']}", {"action_id": action_id, "result": result})
        self._notify(a, "executed", actor)
        return {"ok": True, "status": "executed", "result": result}

    def _notify(self, a: dict, event: str, actor: str):
        if self.on_change:
            try:
                self.on_change(a, event, actor)
            except Exception:  # a mirror must never undo or block a ledger change
                logging.getLogger("daftarji").exception("ledger change listener failed")

    def undo(self, action_id: int, actor: str = "owner") -> dict:
        a = self.action(action_id)
        if a["status"] != "executed":
            return {"ok": False, "error": "لا يمكن التراجع إلا عن طلب منفّذ"}
        try:
            UNDOERS[a["kind"]](self, a)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        self.db.execute("UPDATE actions SET status='undone' WHERE id=?", (action_id,))
        self.db.commit()
        self.audit(a["shop_id"], actor, f"undo:{a['kind']}", {"action_id": action_id})
        self._notify(a, "undone", actor)
        return {"ok": True, "status": "undone"}


# ---------------------------------------------------------------- executors (run only after approval)
def _exec_apply_payment(L: Ledger, a: dict) -> dict:
    p, shop = a["payload"], a["shop_id"]
    t = L.db.execute("SELECT * FROM transfers WHERE shop_id=? AND ref=?", (shop, p["ref"])).fetchone()
    if not t:
        raise ValueError("التحويل غير موجود")
    if t["status"] == "matched":
        raise ValueError("هذا التحويل مربوط بدين مسبقًا")
    remaining = {d.id: d.remaining_fils for d in L.open_debts(shop)}
    if sum(x for _, x in p["allocations"]) > t["amount_fils"]:
        raise ValueError("المبلغ الموزّع أكبر من قيمة التحويل")
    for debt_id, amount in p["allocations"]:
        if remaining.get(debt_id, 0) < amount:
            raise ValueError(f"الدين {debt_id} رصيده أقل من المبلغ")
    for debt_id, amount in p["allocations"]:
        L.db.execute("INSERT INTO payments(shop_id,debt_id,amount_fils,date,source,transfer_ref,action_id) "
                     "VALUES(?,?,?,?,'cliq',?,?)", (shop, debt_id, amount, t["date"], p["ref"], a["id"]))
    L.db.execute("UPDATE transfers SET status='matched' WHERE shop_id=? AND ref=?", (shop, p["ref"]))
    if t["alias"]:
        L.db.execute("INSERT OR REPLACE INTO aliases VALUES(?,?,?)", (shop, t["alias"], p["customer_id"]))
    return {"paid": p["allocations"]}


def _undo_apply_payment(L: Ledger, a: dict):
    L.db.execute("DELETE FROM payments WHERE action_id=?", (a["id"],))
    L.db.execute("UPDATE transfers SET status='new' WHERE shop_id=? AND ref=?", (a["shop_id"], a["payload"]["ref"]))


def _exec_mark_not_debt(L: Ledger, a: dict) -> dict:
    L.db.execute("UPDATE transfers SET status='not_debt' WHERE shop_id=? AND ref=?", (a["shop_id"], a["payload"]["ref"]))
    return {}


def _undo_mark_not_debt(L: Ledger, a: dict):
    L.db.execute("UPDATE transfers SET status='new' WHERE shop_id=? AND ref=?", (a["shop_id"], a["payload"]["ref"]))


def _exec_add_debt(L: Ledger, a: dict) -> dict:
    p, shop = a["payload"], a["shop_id"]
    cid = p.get("customer_id")
    if not cid:
        n = L.db.execute("SELECT COUNT(*) n FROM customers WHERE shop_id=?", (shop,)).fetchone()["n"]
        cid = f"{shop}-c{n + 1:03d}n"
        L.db.execute("INSERT INTO customers VALUES(?,?,?,?)", (cid, shop, p["new_customer_name"], ""))
    debt_id = f"{shop}-d{a['id']:04d}a"
    L.db.execute("INSERT INTO debts VALUES(?,?,?,?,?,?, 'agent')",
                 (debt_id, shop, cid, p.get("date") or TODAY.isoformat(), p["amount_fils"], p.get("note", "")))
    return {"debt_id": debt_id, "customer_id": cid}


def _undo_add_debt(L: Ledger, a: dict):
    res = json.loads(a["result"])
    if L.db.execute("SELECT 1 FROM payments WHERE shop_id=? AND debt_id=?", (a["shop_id"], res["debt_id"])).fetchone():
        raise ValueError("في دفعة مخصومة من هالدين. تراجع عن الدفعة أول.")
    L.db.execute("DELETE FROM debts WHERE id=?", (res["debt_id"],))


def _exec_cash_payment(L: Ledger, a: dict) -> dict:
    """Cash the owner says was handed over: recorded against the oldest debts first."""
    from daftarji.money import fmt
    p, shop = a["payload"], a["shop_id"]
    owed, debts = L.balance(shop, p["customer_id"])
    if p["amount_fils"] > owed:
        raise ValueError(f"المبلغ أكبر من رصيد الزبون هلأ ({fmt(owed)} د.أ)")
    left, paid = p["amount_fils"], []
    for d in debts:
        take = min(left, d.remaining_fils)
        if take <= 0:
            break
        L.db.execute("INSERT INTO payments(shop_id,debt_id,amount_fils,date,source,action_id) "
                     "VALUES(?,?,?,?,'cash',?)", (shop, d.id, take, TODAY.isoformat(), a["id"]))
        paid.append((d.id, take))
        left -= take
    return {"paid": paid}


def _undo_cash_payment(L: Ledger, a: dict):
    L.db.execute("DELETE FROM payments WHERE shop_id=? AND action_id=?", (a["shop_id"], a["id"]))


def _refresh_reminder(L: Ledger, shop: str, p: dict) -> dict:
    """A draft can wait while payments get approved. Send what the customer owes now, not at drafting time."""
    from daftarji.money import fmt
    params = p.get("template_params")
    if not params or len(params) < 4:
        return p
    days = p.get("days", OVERDUE_DAYS)
    _, debts = L.balance(shop, p["customer_id"])
    old = [d for d in debts if (TODAY - d.date).days > days and d.remaining_fils > 0]
    if not old:
        raise ValueError("الزبون سدّد دينه المتأخر بعد ما جهّزت التذكير، فما في داعي نبعثه")
    amount, since = fmt(sum(d.remaining_fils for d in old)), min(d.date for d in old).strftime("%d/%m")
    if [amount, since] == params[2:4]:
        return p
    text = p["text"].replace(f"{params[2]} د.أ", f"{amount} د.أ").replace(f"تاريخ {params[3]}", f"تاريخ {since}")
    return {**p, "text": text, "template_params": [params[0], params[1], amount, since, *params[4:]]}


def _exec_send_reminder(L: Ledger, a: dict) -> dict:
    p, shop = a["payload"], a["shop_id"]
    last = L.last_reminder(shop, p["customer_id"])
    if last and TODAY - last < timedelta(days=REMINDER_COOLDOWN_DAYS):
        raise ValueError(f"تم تذكير هذا الزبون بتاريخ {last}، والحد مرة في الأسبوع")
    customer = L.customers(shop)[p["customer_id"]]
    p = _refresh_reminder(L, shop, p)
    if L.on_send_reminder:
        L.on_send_reminder(shop, customer, p["text"], p.get("template_params"))
    L.db.execute("INSERT INTO reminders(shop_id,customer_id,sent_on,text,action_id) VALUES(?,?,?,?,?)",
                 (shop, p["customer_id"], TODAY.isoformat(), p["text"], a["id"]))
    return {"sent_to": customer["ledger_name"]}


def _undo_send_reminder(L: Ledger, a: dict):
    raise ValueError("الرسالة وصلت للزبون ولا يمكن سحبها")


EXECUTORS = {"apply_payment": _exec_apply_payment, "mark_not_debt": _exec_mark_not_debt,
             "add_debt": _exec_add_debt, "send_reminder": _exec_send_reminder, "cash_payment": _exec_cash_payment}
UNDOERS = {"apply_payment": _undo_apply_payment, "mark_not_debt": _undo_mark_not_debt,
           "add_debt": _undo_add_debt, "send_reminder": _undo_send_reminder, "cash_payment": _undo_cash_payment}
