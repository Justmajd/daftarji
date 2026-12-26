"""The agent's tools. Both planners (DeepSeek and the offline fallback) call these same
functions. Read tools return facts; propose_* tools only create pending actions and send an
approval card — nothing changes in the ledger until the owner taps «اعتمد»."""
from __future__ import annotations

import re
from datetime import date, timedelta

from rapidfuzz import fuzz, process

from daftarji.config import DATA_DIR, OVERDUE_DAYS, REMINDER_COOLDOWN_DAYS, TODAY
from daftarji.channels.base import Channel
from daftarji.ingest.statements import ingest
from daftarji.ledger.store import Ledger
from daftarji.matching.engine import Matcher
from daftarji.money import fmt, parse_money_phrase
from daftarji.names import name_similarity

MONTHS_AR = {
    "كانون الثاني": 1, "شباط": 2, "آذار": 3, "اذار": 3, "نيسان": 4, "أيار": 5, "ايار": 5, "حزيران": 6,
    "تموز": 7, "آب": 8, "اب": 8, "أيلول": 9, "ايلول": 9, "تشرين الأول": 10, "تشرين الاول": 10,
    "تشرين الثاني": 11, "كانون الأول": 12, "كانون الاول": 12,
}
REMINDER_TEMPLATE = ("مرحبا {name}، معك دفترجي من {shop}. حابّين نذكّرك بلطف إنه على الحساب {amount} د.أ "
                     "من تاريخ {since}. إذا حوّلت عالكليك ابعتلنا صورة التحويل ونصلّح الحساب. يعطيك العافية 🌷")
MAX_BATCH_LINES = 12


def norm_ar(text: str) -> str:
    text = re.sub(r"[ً-ْـ]", "", text)  # diacritics, tatweel
    return text.translate(str.maketrans("أإآةى", "اااهي")).strip()


def resolve_month(text: str) -> str | None:
    t = norm_ar(text)
    if re.search(r"\d{4}-\d{2}", text):
        return re.search(r"\d{4}-\d{2}", text).group(0)
    if "الشهر الماضي" in t or "الشهر اللي فات" in t:
        first = TODAY.replace(day=1) - timedelta(days=1)
        return f"{first:%Y-%m}"
    for name, m in sorted(MONTHS_AR.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"(^|\s){re.escape(norm_ar(name))}($|\s|[،.؟?!])", t):  # whole word: "اب" ≠ "حساب"
            return _latest_year_for(m)
    if re.search(r"(^|\s)تشرين", t):  # "تشرين" alone -> the most recent one
        return _latest_year_for(11 if TODAY.month > 11 or TODAY.month < 10 else 10)
    if "الشهر" in t or "هالشهر" in t:
        first = TODAY.replace(day=1) - timedelta(days=1)
        return f"{first:%Y-%m}"
    return None


def _latest_year_for(month: int) -> str:
    year = TODAY.year if month < TODAY.month or (month == TODAY.month) else TODAY.year - 1
    return f"{year}-{month:02d}"


KUNYA = ("ابو", "ام")


def _name_words(name: str) -> list[str]:
    return [re.sub(r"^ال(?=..)", "", w) for w in norm_ar(name).split()]


def _contains_name(ledger: list[str], said: list[str]) -> bool:
    """Every word said is in the ledger name, and «رامي» alone never means his father «أبو رامي»."""
    if ledger[0] in KUNYA and said[0] not in KUNYA and ledger[1:2] and ledger[1] in said:
        return False
    return all(w in ledger for w in said)


class Tools:
    def __init__(self, ledger: Ledger, channel: Channel):
        self.L, self.ch = ledger, channel

    # ------------------------------------------------------------ helpers
    def find_customers(self, shop: str, name: str, limit: int = 3) -> list[tuple[dict, float]]:
        customers = self.L.customers(shop)
        choices = {cid: norm_ar(c["ledger_name"]) for cid, c in customers.items()}
        query = norm_ar(name)
        hits = process.extract(query, choices, scorer=fuzz.WRatio, limit=limit + 7)
        kunya = re.match(r"^(ابو|ام)\s+(\S+)", query)
        if kunya:  # «أبو خالد» must share the child's name, not just «أبو»
            child = kunya.group(2)
            hits = [h for h in hits if (m := re.match(r"^(ابو|ام)\s+(\S+)", h[0]))
                    and m.group(1) == kunya.group(1) and fuzz.ratio(m.group(2), child) >= 80]
        return [(customers[cid], score) for _, score, cid in hits[:limit]]

    def resolve_customer(self, shop: str, name: str) -> dict:
        """Returns {'customer': ...}, {'ambiguous': [...]}, {'similar': [...]} or {'none': True}.

        A customer is taken as meant only when every word the owner said is in the ledger name
        («سامي» → «سامي الخوالدة»). A name that merely looks alike («رامي التل» / «أبو رامي الشرع»)
        is 'similar': money must never land on a look-alike, so the owner is asked."""
        said = _name_words(name)
        if not said:
            return {"none": True}
        customers = self.L.customers(shop).values()
        exact = [c for c in customers if _name_words(c["ledger_name"]) == said]
        if exact:
            return {"customer": exact[0]} if len(exact) == 1 else {"ambiguous": exact[:3]}
        meant = [c for c in customers if _contains_name(_name_words(c["ledger_name"]), said)]
        if meant:
            return {"customer": meant[0]} if len(meant) == 1 else {"ambiguous": meant[:3]}
        similar = [c for c, s in self.find_customers(shop, name) if s >= 75 and any(
            fuzz.ratio(a, b) >= 80 for a in said for b in _name_words(c["ledger_name"]) if a not in KUNYA)]
        return {"similar": similar} if similar else {"none": True}

    @staticmethod
    def _candidates(r: dict) -> list[str]:
        return [c["ledger_name"] for c in r.get("ambiguous") or r.get("similar") or []]

    def _debts_text(self, debts) -> str:
        return "، ".join(f"{fmt(d.remaining_fils)} من {d.date:%d/%m}" for d in debts[:4]) + (
            f" و{len(debts) - 4} غيرها" if len(debts) > 4 else "")

    # ------------------------------------------------------------ read tools
    def close_month(self, shop: str, month: str) -> dict:
        files = sorted((DATA_DIR / "shops" / shop / "statements").glob(f"{month}.*"))
        gaps = 0
        if files:
            txs, report = ingest(files)
            self.L.store_transfers(shop, txs)
            self.ch.send_text(shop, "📄 " + report.summary_ar())
            self._warn_gaps(shop, report)
            gaps = len(report.gaps)
        elif not self.L.transfers(shop, month=month):  # nothing on disk and nothing uploaded for that month
            self.ch.send_text(shop, f"ما لقيت كشف لشهر {month}. ابعتلي ملف كشف البنك (CSV أو Excel أو PDF) "
                                    f"هون بالمحادثة وأنا بكمّل.")
            return {"ok": False, "error": "no statement for month", "month": month}
        result = self.match_pending(shop, month)
        self.ch.send_card(shop, "📄 بعد ما تخلص الموافقات، بجهزلك تقرير الشهر PDF.", [(f"r:{month}", "📄 ابعت التقرير")])
        return {"ok": True, "month": month, **result, "gaps": gaps}

    def _warn_gaps(self, shop: str, report) -> None:
        if report.gaps:
            g = report.gaps[0]
            self.ch.send_text(shop, f"⚠ الكشف ناقص: الرصيد ما بتسلسل بعد الحركة {g['after_ref']} ({g['date']}). "
                                    f"إذا عندك الصفحة الناقصة ابعتها. بكمّل هلأ على الموجود.")

    def ingest_upload(self, shop: str, path) -> dict:
        """A statement file the owner sent (simulator 📎 or a WhatsApp document). Reading it and
        storing the transfers needs no approval; every match it leads to still does."""
        try:
            txs, report = ingest([path])
        except Exception as e:  # noqa: BLE001 — a bad file must get a clear answer, not a crash
            reason = str(e) if isinstance(e, ValueError) else type(e).__name__
            from daftarji.ingest.uploads import display_name
            self.ch.send_text(shop, f"ما قدرت أقرأ «{display_name(path)}» كـكشف بنك ({reason}). "
                                    f"ابعت الكشف مثل ما بنزل من تطبيق البنك: CSV أو Excel أو PDF.")
            return {"ok": False, "error": reason}
        before = {r["ref"] for r in self.L.db.execute("SELECT ref FROM transfers WHERE shop_id=?", (shop,))}
        new = self.L.store_transfers(shop, txs)
        fresh = [t for t in txs if t.ref not in before]
        self.L.audit(shop, "owner", "upload_statement", {"file": path.name, "rows": len(txs), "new": new})
        old = len(txs) - new
        self.ch.send_text(shop, "📄 " + report.summary_ar()
                          + (f" منها {new} جديدة" if new else "")
                          + (f" و{old} كانت عندي من قبل." if old and new else (" كلها كانت عندي من قبل." if old else "")))
        self._warn_gaps(shop, report)
        if not new:
            return {"ok": True, "new": 0}
        incoming = [t for t in fresh if t.amount_fils > 0]
        result = self.match_pending(shop, refs={t.ref for t in incoming})
        months = sorted({f"{t.date:%Y-%m}" for t in incoming})
        if months:
            self.ch.send_card(shop, "📄 بعد ما تخلص الموافقات، بجهزلك تقرير الشهر PDF.",
                              [(f"r:{months[-1]}", "📄 ابعت التقرير")])
        return {"ok": True, "new": new, "months": months, **result, "gaps": len(report.gaps)}

    def state(self, shop: str) -> str:
        """The notebook's present state in one line, read from the ledger on every request, so the model
        never has to remember (or guess) whether a statement was read or how many cards are waiting."""
        read = [r["m"] for r in self.L.db.execute(
            "SELECT DISTINCT substr(date,1,7) m FROM transfers WHERE shop_id=? ORDER BY m", (shop,))]
        last = self.L.db.execute("SELECT MAX(date) m FROM transfers WHERE shop_id=?", (shop,)).fetchone()["m"]
        kinds = [a["kind"] for a in self.L.pending(shop)]
        return (f"كشوفات انقرأت وانطابقت: {', '.join(read) or 'ولا واحد'}" + (f" (لحد {last})" if last else "")
                + f". بطاقات ناطرة موافقته: {len(kinds)} (مطابقات {kinds.count('apply_payment')}، "
                  f"تذكيرات {kinds.count('send_reminder')}).")

    def monthly_report(self, shop: str, month: str) -> dict:
        from daftarji.reports.monthly import build, compute
        path = build(self.L, shop, month)
        r = compute(self.L, shop, month)
        self.ch.send_document(shop, path, f"📄 تقرير {month}: المستحق {fmt(r['outstanding'])} د.أ، "
                                          f"تحصيل الشهر {fmt(r['collected_cliq'] + r['collected_cash'])} د.أ، "
                                          f"متأخر {fmt(r['overdue_total'])} د.أ على {r['overdue_count']} زبون.")
        return {"ok": True, "file": path.name, "outstanding": fmt(r["outstanding"]),
                "overdue": fmt(r["overdue_total"]), "pending_approvals": len(self.L.pending(shop))}

    def match_pending(self, shop: str, month: str | None = None, refs: set[str] | None = None) -> dict:
        customers = {cid: c["ledger_name"] for cid, c in self.L.customers(shop).items()}
        matcher = Matcher(customers, self.L.alias_memory(shop))
        open_debts = self.L.open_debts(shop)
        already = {a["payload"].get("ref") for a in self.L.pending(shop)}
        high, medium, unknown = [], [], 0
        for t in self.L.transfers(shop, status="new", month=month):
            if t["amount_fils"] <= 0 or t["ref"] in already or (refs is not None and t["ref"] not in refs):
                continue
            s = matcher.suggest(t["ref"], date.fromisoformat(t["date"]), t["amount_fils"], t["sender"],
                                t["alias"], open_debts)
            if not s or s.band == "low":
                unknown += 1
                continue
            # reserve the debts so two transfers are not proposed for the same debt
            for debt_id, amount in s.allocations:
                for d in open_debts:
                    if d.id == debt_id:
                        d.remaining_fils -= amount
            (high if s.band == "high" else medium).append((t, s))
        if high:
            ids = [self.L.propose(shop, "apply_payment", {"ref": t["ref"], "customer_id": s.customer_id,
                                                          "allocations": s.allocations},
                                  f"{fmt(t['amount_fils'])} من {t['sender']} ← {s.ledger_name}", s.score)
                   for t, s in high]
            lines = [f"• {fmt(t['amount_fils'])} من {t['sender']} ← {s.ledger_name} ({s.score})" for t, s in high]
            more = f"\n… و{len(lines) - MAX_BATCH_LINES} غيرها" if len(lines) > MAX_BATCH_LINES else ""
            key = self.L.create_batch(shop, ids)
            self.ch.send_card(shop, f"✅ لقيت {len(high)} مطابقة قوية (ثقة 85 أو أكثر). راجعها قبل الاعتماد:\n"
                                    + "\n".join(lines[:MAX_BATCH_LINES]) + more,
                              [(f"b:{key}:approve", "✅ اعتمد الكل"), (f"b:{key}:review", "👀 وحدة وحدة"),
                               (f"b:{key}:reject", "❌ ألغِ")])
        for t, s in medium:
            aid = self.L.propose(shop, "apply_payment", {"ref": t["ref"], "customer_id": s.customer_id,
                                                         "allocations": s.allocations},
                                 f"{fmt(t['amount_fils'])} من {t['sender']} ← {s.ledger_name}", s.score)
            self.send_payment_card(shop, aid)
        if unknown:
            self.ch.send_text(shop, f"🔎 و{unknown} تحويل ما لقيت إلهم دين مفتوح (غالبًا مشتريات على الكاونتر). "
                                    f"إذا واحد منهم عن دين احكيلي: «فلان حوّل كذا».")
        return {"strong": len(high), "to_review": len(medium), "unknown": unknown}

    def send_payment_card(self, shop: str, action_id: int):
        a = self.L.action(action_id)
        p = a["payload"]
        t = self.L.db.execute("SELECT * FROM transfers WHERE shop_id=? AND ref=?", (shop, p["ref"])).fetchone()
        customers = {cid: c["ledger_name"] for cid, c in self.L.customers(shop).items()}
        matcher = Matcher(customers, self.L.alias_memory(shop))
        s = matcher.suggest(t["ref"], date.fromisoformat(t["date"]), t["amount_fils"], t["sender"], t["alias"],
                            self.L.open_debts(shop))
        why = s.explain_ar() if s and s.customer_id == p["customer_id"] else ""
        bal, debts = self.L.balance(shop, p["customer_id"])
        text = (f"🔎 حوالة CliQ: {fmt(t['amount_fils'])} د.أ من {t['sender']} بتاريخ {t['date']}\n"
                f"بقترح إنها دفعة «{customers[p['customer_id']]}» — عليه {self._debts_text(debts)}.\n"
                f"الثقة {a['score']}/100، وليش:\n{why}")
        self.ch.send_card(shop, text, [(f"a:{action_id}:approve", "✅ اعتمد"), (f"a:{action_id}:other", "🔁 لزبون ثاني"),
                                       (f"a:{action_id}:reject", "❌ مش إله")])

    def list_overdue(self, shop: str, days: int = OVERDUE_DAYS) -> dict:
        customers = self.L.customers(shop)
        per: dict[str, list] = {}
        for d in self.L.open_debts(shop):
            per.setdefault(d.customer_id, []).append(d)
        rows = []
        for cid, ds in per.items():
            old = [d for d in ds if (TODAY - d.date).days > days]
            if old:
                rows.append({"customer_id": cid, "name": customers[cid]["ledger_name"],
                             "overdue_fils": sum(d.remaining_fils for d in old),
                             "oldest": min(d.date for d in old).isoformat()})
        rows.sort(key=lambda r: -r["overdue_fils"])
        return {"days": days, "count": len(rows), "total": fmt(sum(r["overdue_fils"] for r in rows)),
                "customers": [{**r, "overdue": fmt(r.pop("overdue_fils"))} for r in rows]}

    def customer_balance(self, shop: str, name: str) -> dict:
        r = self.resolve_customer(shop, name)
        if "customer" not in r:
            return {"found": False, "candidates": self._candidates(r)}
        c = r["customer"]
        bal, debts = self.L.balance(shop, c["id"])
        return {"found": True, "name": c["ledger_name"], "balance": fmt(bal),
                "open_debts": [{"date": d.date.isoformat(), "remaining": fmt(d.remaining_fils)} for d in debts]}

    def list_transfers(self, shop: str, days: int | None = None, month: str | None = None) -> dict:
        """Incoming CliQ transfers already read from statements, for a period: count, total, status."""
        if month:
            rows = self.L.transfers(shop, month=month)
            period = {"month": month}
        else:
            days = days or 7
            since = (TODAY - timedelta(days=days)).isoformat()
            rows = [dict(r) for r in self.L.db.execute("SELECT * FROM transfers WHERE shop_id=? AND date>=? AND date<?",
                                                       (shop, since, TODAY.isoformat()))]
            period = {"days": days, "from": since, "to": (TODAY - timedelta(days=1)).isoformat()}
        incoming = [r for r in rows if r["amount_fils"] > 0]
        by_status: dict[str, int] = {}
        for r in incoming:
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        biggest = sorted(incoming, key=lambda r: -r["amount_fils"])[:5]
        return {**period, "count": len(incoming), "total": fmt(sum(r["amount_fils"] for r in incoming)),
                "matched_to_debts": by_status.get("matched", 0), "not_debts": by_status.get("not_debt", 0),
                "still_open": by_status.get("new", 0) + by_status.get("reviewed", 0),
                "biggest": [{"date": r["date"], "amount": fmt(r["amount_fils"]), "sender": r["sender"]} for r in biggest],
                "note": "" if rows else "no statement read for this period yet"}

    def check_transfers_from(self, shop: str, name: str, days: int = 14) -> dict:
        r = self.resolve_customer(shop, name)
        if "customer" not in r:
            return {"found": False, "candidates": self._candidates(r)}
        c = r["customer"]
        aliases = {a for a, cid in self.L.alias_memory(shop).items() if cid == c["id"]}
        since = (TODAY - timedelta(days=days)).isoformat()
        hits = []
        for t in self.L.db.execute("SELECT * FROM transfers WHERE shop_id=? AND date>=? AND amount_fils>0",
                                   (shop, since)):
            sim, _ = name_similarity(t["sender"], c["ledger_name"])
            if t["alias"] in aliases or sim >= 0.7:
                hits.append({"date": t["date"], "amount": fmt(t["amount_fils"]), "sender": t["sender"],
                             "status": t["status"]})
        out = {"found": True, "name": c["ledger_name"], "days": days, "transfers": hits}
        last = self.L.db.execute("SELECT MAX(date) m FROM transfers WHERE shop_id=?", (shop,)).fetchone()["m"] or ""
        if last < (TODAY - timedelta(days=7)).isoformat():  # silence in the ledger is not proof he didn't pay
            out["statements_read_until"] = last
            out["warning"] = (f"Statements after {last or 'the start'} have NOT been read. Do not say the customer sent "
                              "nothing; say you can't know until the owner closes the month or sends the statement.")
        return out

    # ------------------------------------------------------------ propose tools (need approval)
    def propose_add_debt(self, shop: str, name: str, amount_phrase: str, note: str = "",
                         new_customer: bool = False) -> dict:
        fils = parse_money_phrase(amount_phrase)
        if not fils:
            return {"ok": False, "error": f"ما فهمت المبلغ «{amount_phrase}»"}
        r = self.resolve_customer(shop, name)
        is_exact = "customer" in r and _name_words(r["customer"]["ledger_name"]) == _name_words(name)
        if new_customer and not is_exact:
            r = {"none": True}
        if self._candidates(r):
            return {"ok": False, "error": "no customer has exactly this name", "candidates": self._candidates(r)}
        if not name.strip():
            return {"ok": False, "error": "مين الزبون؟ اكتب اسمه مع المبلغ."}
        payload = {"amount_fils": fils, "note": note, "date": TODAY.isoformat()}
        if "customer" in r:
            payload["customer_id"] = r["customer"]["id"]
            who = r["customer"]["ledger_name"]
        else:
            payload["new_customer_name"] = name.strip()
            who = f"{name.strip()} (زبون جديد)"
        aid = self.L.propose(shop, "add_debt", payload, f"دين {fmt(fils)} على {who}")
        self.ch.send_card(shop, f"📝 بسجّل دين جديد: {fmt(fils)} د.أ على «{who}»"
                                + (f" ({note})" if note else "") + ". صح؟",
                          [(f"a:{aid}:approve", "✅ سجّل"), (f"a:{aid}:reject", "❌ لا")])
        return {"ok": True, "action_id": aid, "amount": fmt(fils), "customer": who, "status": "waiting_for_owner"}

    def propose_link_payment(self, shop: str, name: str, amount_phrase: str = "", days: int = 3,
                             ref: str | None = None) -> dict:
        r = self.resolve_customer(shop, name)
        if "customer" not in r:
            return {"ok": False, "error": "ما لقيت هالاسم بالدفتر.", "candidates": self._candidates(r)}
        c = r["customer"]
        if ref:
            ts = [dict(self.L.db.execute("SELECT * FROM transfers WHERE shop_id=? AND ref=?", (shop, ref)).fetchone())]
        else:
            fils = parse_money_phrase(amount_phrase) if amount_phrase else None
            since = (TODAY - timedelta(days=days)).isoformat()
            ts = [dict(t) for t in self.L.db.execute(
                "SELECT * FROM transfers WHERE shop_id=? AND status='new' AND amount_fils>0 AND date>=?"
                + (" AND amount_fils=?" if fils else "") + " ORDER BY date DESC",
                (shop, since, fils) if fils else (shop, since))]
            ts.sort(key=lambda t: -name_similarity(t["sender"], c["ledger_name"])[0])
        if not ts:
            return {"ok": False, "error": "no matching transfer found in the statement"}
        t = ts[0]
        bal, debts = self.L.balance(shop, c["id"])
        if not debts:
            return {"ok": False, "error": f"{c['ledger_name']} ما عليه دين مفتوح"}
        alloc, left = [], t["amount_fils"]
        for d in debts:
            if left <= 0:
                break
            take = min(left, d.remaining_fils)
            alloc.append((d.id, take))
            left -= take
        aid = self.L.propose(shop, "apply_payment", {"ref": t["ref"], "customer_id": c["id"], "allocations": alloc},
                             f"{fmt(t['amount_fils'])} من {t['sender']} ← {c['ledger_name']}")
        extra = f" (يبقى من التحويل {fmt(left)} ما إله دين)" if left > 0 else ""
        self.ch.send_card(shop, f"🔗 لقيت التحويل: {fmt(t['amount_fils'])} د.أ من {t['sender']} بتاريخ {t['date']}.\n"
                                f"بخصمه من دين «{c['ledger_name']}» (عليه {fmt(bal)}){extra}. أعتمد؟",
                          [(f"a:{aid}:approve", "✅ اعتمد"), (f"a:{aid}:reject", "❌ لا")])
        return {"ok": True, "action_id": aid, "status": "waiting_for_owner"}

    def propose_cash_payment(self, shop: str, name: str, amount_phrase: str) -> dict:
        """The customer paid in cash. Nothing changes until the owner approves."""
        r = self.resolve_customer(shop, name)
        if "customer" not in r:
            return {"ok": False, "error": "ما لقيت هالاسم بالدفتر.", "candidates": self._candidates(r)}
        c = r["customer"]
        owed, debts = self.L.balance(shop, c["id"])
        if not owed:
            return {"ok": False, "error": f"{c['ledger_name']} ما عليه دين مفتوح"}
        fils = parse_money_phrase(amount_phrase)
        if not fils and re.search(r"(^|\s)(كل|كله|كلو|كامل|all)($|\s)", norm_ar(amount_phrase)):
            fils = owed  # «دفع كل اللي عليه»
        if not fils:
            return {"ok": False, "error": f"قديش دفع؟ ما فهمت المبلغ «{amount_phrase}»"}
        if fils > owed:
            return {"ok": False, "error": f"{c['ledger_name']} عليه {fmt(owed)} د.أ بس، فما بقدر أسجّل دفعة {fmt(fils)}."}
        aid = self.L.propose(shop, "cash_payment", {"customer_id": c["id"], "amount_fils": fils},
                             f"دفعة كاش {fmt(fils)} من {c['ledger_name']}")
        self.ch.send_card(shop, f"💵 دفعة *كاش*: {fmt(fils)} د.أ من «{c['ledger_name']}».\n"
                                f"عليه {fmt(owed)}، وبعدها بيضل {fmt(owed - fils)}. بخصمها من أقدم دين. صح؟",
                          [(f"a:{aid}:approve", "✅ سجّل"), (f"a:{aid}:reject", "❌ لا")])
        return {"ok": True, "action_id": aid, "amount": fmt(fils), "customer": c["ledger_name"],
                "status": "waiting_for_owner"}

    def sales_summary(self, shop: str, start: str | None = None, end: str | None = None,
                      month: str | None = None) -> dict:
        """What the notebook and the bank statement know about a period. Counter cash sales are
        recorded nowhere, so this is never the shop's total sales."""
        if month:
            first = date.fromisoformat(f"{month}-01")
            last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        else:
            last = date.fromisoformat(end or start or TODAY.isoformat())
            first = date.fromisoformat(start) if start else last
        span = (shop, first.isoformat(), last.isoformat())
        def total(sql: str) -> tuple[int, int]:
            r = self.L.db.execute(sql, span).fetchone()
            return r["n"], r["t"]
        debts = total("SELECT COUNT(*) n, COALESCE(SUM(amount_fils),0) t FROM debts "
                      "WHERE shop_id=? AND date(date) BETWEEN ? AND ?")
        cliq = total("SELECT COUNT(*) n, COALESCE(SUM(amount_fils),0) t FROM transfers "
                     "WHERE shop_id=? AND amount_fils>0 AND date BETWEEN ? AND ?")
        cash = total("SELECT COUNT(*) n, COALESCE(SUM(amount_fils),0) t FROM payments "
                     "WHERE shop_id=? AND source='cash' AND date(date) BETWEEN ? AND ?")
        out = {"from": first.isoformat(), "to": last.isoformat(),
               "new_credit_sales": {"count": debts[0], "total": fmt(debts[1])},
               "cliq_received": {"count": cliq[0], "total": fmt(cliq[1])},
               "cash_paid_against_debts": {"count": cash[0], "total": fmt(cash[1])},
               "note": "Total sales are UNKNOWN: counter cash sales are not recorded. Never add these up as sales."}
        read = self.L.db.execute("SELECT MAX(date) m FROM transfers WHERE shop_id=?", (shop,)).fetchone()["m"] or ""
        if first < TODAY and read < (min(last, TODAY - timedelta(days=1)) - timedelta(days=2)).isoformat():
            out["statements_read_until"] = read
            out["warning"] = "The bank statement for this period has NOT been fully read, so the CliQ figure is incomplete."
        return out

    def propose_reminders(self, shop: str, days: int = OVERDUE_DAYS, limit: int = 8,
                          names: list[str] | None = None) -> dict:
        shop_name = self.L.shop(shop)["name_ar"]
        overdue = self.list_overdue(shop, days)["customers"]
        not_found, similar, drafted = [], {}, []
        if names:  # only the customers the owner asked about
            wanted = set()
            for n in names:
                r = self.resolve_customer(shop, n)
                if "customer" in r:
                    wanted.add(r["customer"]["id"])
                elif self._candidates(r):
                    similar[n] = self._candidates(r)
                else:
                    not_found.append(n)
            overdue = [r for r in overdue if r["customer_id"] in wanted]
            limit = max(limit, len(wanted))
        made, skipped = 0, 0
        waiting = {a["payload"]["customer_id"] for a in self.L.pending(shop) if a["kind"] == "send_reminder"}
        for r in overdue:
            if made >= limit:
                break
            if r["customer_id"] in waiting:  # a draft is already waiting for the owner
                skipped += 1
                continue
            last = self.L.last_reminder(shop, r["customer_id"])
            if last and TODAY - last < timedelta(days=REMINDER_COOLDOWN_DAYS):
                skipped += 1
                continue
            text = REMINDER_TEMPLATE.format(name=r["name"], shop=shop_name, amount=r["overdue"],
                                            since=date.fromisoformat(r["oldest"]).strftime("%d/%m"))
            params = [r["name"], shop_name, r["overdue"], date.fromisoformat(r["oldest"]).strftime("%d/%m")]
            aid = self.L.propose(shop, "send_reminder", {"customer_id": r["customer_id"], "text": text,
                                                         "template_params": params, "days": days},
                                 f"تذكير {r['name']}")
            self.ch.send_card(shop, f"✉️ مسودة تذكير لـ «{r['name']}» (عليه {r['overdue']} أقدم من {days} يوم):\n\n{text}",
                              [(f"a:{aid}:approve", "✅ أرسل"), (f"a:{aid}:reject", "⏸ لا هلأ")])
            made += 1
            drafted.append({"action_id": aid, "name": r["name"]})
        return {"drafts": made, "drafted": drafted, "skipped_recently_reminded_or_already_drafted": skipped,
                "overdue_customers": len(overdue), "names_not_found": not_found,
                "ask_owner_which_customer": similar, "status": "waiting_for_owner"}

    def withdraw_proposal(self, shop: str, action_id: int) -> dict:
        """The agent takes back its own waiting card (the owner corrected it). It can never approve one."""
        try:
            a = self.L.action(action_id)
        except KeyError:
            a = None
        if not a or a["shop_id"] != shop or a["kind"] not in ("add_debt", "send_reminder", "cash_payment"):
            return {"ok": False, "error": "no such proposal"}
        if a["status"] != "pending":
            return {"ok": False, "error": f"already {a['status']}; the owner can press «تراجع» on it"}
        self.L.decide(action_id, False, actor="agent")
        if hasattr(self.ch, "mark_answered"):
            self.ch.mark_answered(shop, f"a:{action_id}:", "withdrawn")
        return {"ok": True, "withdrawn": a["summary"]}

    def parse_money(self, phrase: str) -> dict:
        fils = parse_money_phrase(phrase)
        return {"phrase": phrase, "jod": fmt(fils) if fils else None}
