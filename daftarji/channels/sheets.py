"""Google Sheets mirror of the ledger: a real, external record anyone can open and check.

Every action the owner approves (or undoes) is written as a row in the «السجل» tab, and each
shop's «أرصدة» tab is rewritten with every customer's current balance. The sheet is a mirror:
the ledger (SQLite) stays the source of truth, and a Google outage never blocks an approval.

Auth: a Google Cloud service account. We sign its JWT ourselves (RS256, `cryptography`) and
call the Sheets REST API with httpx, so no Google SDK is needed. See docs/GOOGLE_SHEETS_SETUP.md.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path
from threading import RLock
from urllib.parse import quote

import httpx

from daftarji.config import ROOT, TODAY, local_now
from daftarji.money import fmt

log = logging.getLogger("daftarji.sheets")
SCOPE = "https://www.googleapis.com/auth/spreadsheets"
API = "https://sheets.googleapis.com/v4/spreadsheets"
JOURNAL = "السجل"
JOURNAL_HEADER = ["الوقت", "المحل", "الإجراء", "الزبون", "المبلغ (د.أ)", "التفاصيل", "رقم الطلب", "بقرار"]
BALANCE_HEADER = ["الزبون", "الرصيد (د.أ)", "عدد الديون المفتوحة", "أقدم دين مفتوح", "آخر تحديث"]
KIND_AR = {"apply_payment": "ربط دفعة CliQ بدين", "add_debt": "دين جديد", "send_reminder": "إرسال تذكير",
           "mark_not_debt": "تحويل مش عن دين", "cash_payment": "دفعة كاش"}


class SheetsConfig:
    def __init__(self, env=os.environ):
        self.sheet_id = env.get("GOOGLE_SHEET_ID", "").strip()
        key = env.get("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
        self.key_file = (ROOT / key) if key and not Path(key).is_absolute() else Path(key) if key else None

    @property
    def enabled(self) -> bool:
        return bool(self.sheet_id and self.key_file and self.key_file.exists())

    @property
    def url(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SheetsClient:
    """The few Sheets API calls Daftarji needs, with a cached access token."""

    def __init__(self, cfg: SheetsConfig, http: httpx.Client | None = None, key: dict | None = None):
        self.cfg = cfg
        self.lock = RLock()  # demo copies share one sheet: a tab is cleared and rewritten in one piece
        self.http = http or httpx.Client(timeout=30)
        self.key = key or json.loads(cfg.key_file.read_text())
        self._token, self._token_exp = "", 0.0
        self._tabs: set[str] | None = None

    # ------------------------------------------------------------ auth (service-account JWT -> access token)
    def _access_token(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        now = int(time.time())
        token_uri = self.key.get("token_uri", "https://oauth2.googleapis.com/token")
        header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64(json.dumps({"iss": self.key["client_email"], "scope": SCOPE, "aud": token_uri,
                                  "iat": now, "exp": now + 3600}).encode())
        pkey = serialization.load_pem_private_key(self.key["private_key"].encode(), password=None)
        sig = pkey.sign(f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
        r = self.http.post(token_uri, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                            "assertion": f"{header}.{claims}.{_b64(sig)}"})
        r.raise_for_status()
        self._token, self._token_exp = r.json()["access_token"], time.time() + r.json().get("expires_in", 3600)
        return self._token

    def _call(self, method: str, path: str, **kw) -> dict:
        r = self.http.request(method, f"{API}/{self.cfg.sheet_id}{path}",
                              headers={"Authorization": f"Bearer {self._access_token()}"}, **kw)
        if r.status_code >= 400:
            log.error("Sheets API %s: %s", r.status_code, r.text[:300])
            r.raise_for_status()
        return r.json() if r.content else {}

    # ------------------------------------------------------------ operations
    def ensure_tab(self, title: str, header: list[str]):
        if self._tabs is None:
            meta = self._call("GET", "", params={"fields": "sheets.properties.title"})
            self._tabs = {s["properties"]["title"] for s in meta.get("sheets", [])}
        if title not in self._tabs:
            self._call("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {
                "title": title, "rightToLeft": True, "gridProperties": {"frozenRowCount": 1}}}}]})
            self._tabs.add(title)
            self.write(title, [header])

    def append(self, title: str, rows: list[list]):
        self._call("POST", f"/values/{quote(title + '!A1')}:append",
                   params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"}, json={"values": rows})

    def write(self, title: str, rows: list[list]):
        self._call("POST", f"/values/{quote(title)}:clear", json={})
        self._call("PUT", f"/values/{quote(title + '!A1')}", params={"valueInputOption": "RAW"},
                   json={"values": rows})


class SheetsMirror:
    """Collects ledger changes during one agent step and writes them in a few calls (Sheets
    allows ~60 writes a minute, and «اعتمد الكل» can approve 40 actions at once)."""

    def __init__(self, ledger, client: SheetsClient):
        self.L, self.client = ledger, client
        self.journal: list[list] = []
        self.dirty: set[str] = set()

    # called by the ledger right after an action is executed or undone
    def record(self, action: dict, event: str, actor: str):
        if actor == "history":  # the months reconciled before the demo are not news
            return
        shop, p = action["shop_id"], action["payload"]
        customers = self.L.customers(shop)
        name = customers.get(p.get("customer_id"), {}).get("ledger_name", "")
        if action["kind"] == "apply_payment":
            fils = sum(x for _, x in p["allocations"])
            detail = f"حوالة {p['ref']}"
        elif action["kind"] == "add_debt":
            fils, detail = p["amount_fils"], p.get("note", "")
        elif action["kind"] == "cash_payment":
            fils, detail = p["amount_fils"], "كاش"
        elif action["kind"] == "send_reminder":
            fils, detail = None, "رسالة تذكير بعد موافقة صاحب المحل"
        else:
            t = self.L.db.execute("SELECT amount_fils, sender FROM transfers WHERE shop_id=? AND ref=?",
                                  (shop, p.get("ref"))).fetchone()
            fils, detail = (t["amount_fils"] if t else None), f"حوالة {p.get('ref')} من {t['sender'] if t else ''}"
        what = KIND_AR.get(action["kind"], action["kind"]) + (" (تراجع)" if event == "undone" else "")
        self.journal.append([local_now().strftime("%Y-%m-%d %H:%M:%S"), self.L.shop(shop)["name_ar"], what, name,
                             fmt(fils) if fils else "", detail, action["id"], actor])
        self.dirty.add(shop)

    def balances_tab(self, shop: str) -> str:
        return f"أرصدة - {self.L.shop(shop)['name_ar']}"

    def write_balances(self, shop: str):
        customers = self.L.customers(shop)
        per: dict[str, list] = {}
        for d in self.L.open_debts(shop):
            per.setdefault(d.customer_id, []).append(d)
        rows = sorted(([customers[cid]["ledger_name"], sum(d.remaining_fils for d in ds), len(ds),
                        min(d.date for d in ds).strftime("%d/%m/%Y")] for cid, ds in per.items()),
                      key=lambda r: -r[1])
        stamp = f"{TODAY:%d/%m/%Y} · {local_now():%H:%M}"
        tab = self.balances_tab(shop)
        self.client.ensure_tab(tab, BALANCE_HEADER)
        self.client.write(tab, [BALANCE_HEADER] + [[r[0], fmt(r[1]), r[2], r[3], stamp] for r in rows])

    def flush(self) -> dict:
        """Write what changed. Returns {'rows': n, 'shops': [...]}; raises if Google refuses."""
        if not self.journal and not self.dirty:
            return {"rows": 0, "shops": []}
        with self.client.lock:
            return self._write_changes()

    def _write_changes(self) -> dict:
        rows, shops = self.journal, sorted(self.dirty)
        self.journal, self.dirty = [], set()
        appended = False
        try:
            if rows:
                self.client.ensure_tab(JOURNAL, JOURNAL_HEADER)
                self.client.append(JOURNAL, rows)
            appended = True
            for shop in shops:
                self.write_balances(shop)
        except Exception:
            if not appended:
                self.journal = rows + self.journal  # keep them for the next try; the ledger is already right
            self.dirty |= set(shops)
            raise
        return {"rows": len(rows), "shops": shops}

    def sync_all(self):
        """Full refresh of every shop's balances (server start, or `cli sync-sheet`)."""
        with self.client.lock:
            self.client.ensure_tab(JOURNAL, JOURNAL_HEADER)
            for s in self.L.shops():
                self.write_balances(s["id"])
