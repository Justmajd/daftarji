"""Daftarji: takes a goal from the shop owner (Jordanian dialect), plans the steps itself,
calls the tools, and stops at the owner's approval before anything changes.

Planner: DeepSeek V4.1 Flash with function calling when DEEPSEEK_API_KEY is set; otherwise
(or if the API fails) an offline rule-based planner that calls the very same tools."""
from __future__ import annotations

import json
import re
import time
from datetime import timedelta

from daftarji import config
from daftarji.agent.tools import Tools, norm_ar, resolve_month
from daftarji.channels.base import Channel
from daftarji.ledger.store import Ledger
from daftarji.money import KNOWN, _clean_token, fmt, parse_money_phrase

STEP_NAMES = {
    "close_month": "قراءة كشف {month} ومطابقته مع الدفتر",
    "list_overdue": "استعلام الديون الأقدم من {days} يوم",
    "customer_balance": "حساب رصيد «{name}»",
    "check_transfers_from": "البحث عن تحويلات من «{name}»",
    "propose_add_debt": "تجهيز قيد دين على «{name}» للموافقة",
    "propose_link_payment": "البحث عن تحويل «{name}» وتجهيزه للموافقة",
    "propose_reminders": "صياغة تذكيرات للمتأخرين أكثر من {days} يوم للموافقة",
    "parse_money": "فهم المبلغ «{phrase}»",
    "monthly_report": "تجهيز تقرير {month} PDF",
    "list_transfers": "عدّ حوالات CliQ الواردة {period}",
    "withdraw_proposal": "سحب الاقتراح السابق رقم {action_id}",
    "propose_cash_payment": "تجهيز دفعة كاش من «{name}» للموافقة",
    "sales_summary": "جمع اللي مسجّل عندي {period}",
}
HISTORY = 16  # lines of conversation sent with each request
NAME_STOP = {"عالكليك", "الكليك", "كليك", "على", "عال", "هل", "اليوم", "امبارح", "مبارح", "من", "عن", "يا", "دفترجي"}

SYSTEM_PROMPT = """أنت «دفترجي»، وكيل ذكي لصاحب محل صغير في الأردن. تتكلم باللهجة الأردنية باختصار ولطف.
مهمتك: مطابقة تحويلات CliQ مع دفتر الدَّين، وإخبار صاحب المحل بمن عليه دين، وتجهيز تذكيرات مهذبة.

قواعد لا تُكسر:
- لا تنفذ أي حركة مالية أبدًا (لا تحويل، لا طلب دفع، لا استرداد). لا توجد عندك أداة لذلك.
- لا تقرر من يستحق البيع بالدين ولا تقيّم الزبائن. اعرض الحقائق فقط.
- أي تعديل على الدفتر أو رسالة لزبون تتم عبر أدوات propose_* فقط، وهي تنتظر موافقة صاحب المحل. لا تقل إن شيئًا «تم» قبل موافقته.
- لا تحسب المبالغ بنفسك: مرّر عبارة المبلغ كما قالها صاحب المحل (مثل «ليرتين وبريزة») والأدوات تحسبها. ليرة = دينار، بريزة = 10 قروش، شلن = 5 قروش.
- قسّم الهدف إلى خطوات واستدعِ الأدوات بالترتيب اللازم، ثم اكتب ردًا قصيرًا يلخّص ما وجدته وما ينتظر موافقته.
- ردّك يُقرأ على واتساب: نص عادي وأسطر قصيرة تبدأ بـ •. ممنوع الجداول والعناوين (#) و**. للتأكيد استعمل *كلمة* بنجمة وحدة.
- الأرقام بالأرقام العادية (12.500) والتواريخ يوم/شهر.
- إذا ما لقيت الزبون بالاسم، لا تخمّن: اسأل صاحب المحل عن الاسم مثل ما هو مكتوب بالدفتر.
- إذا زبون دفع كاش (بالإيد) أو قال «دفع» بدون ما يذكر كليك، استعمل propose_cash_payment. إذا قال «حوّل» أو «كليك»، استعمل propose_link_payment.
- دفعة أكبر من دين الزبون ما بتتسجّل أبدًا: قلّه قديش عليه، واعرض تسجيل اللي عليه أو أقل. لا تعرض تسجيل المبلغ الأكبر.
- ما بتعرف مبيعات المحل كلها: البيع الكاش عالكاونتر مش مسجّل. لسؤال «كم بعت» استعمل sales_summary، وقلّه بوضوح إنك مش شايف البيع الكاش، واعرض الأرقام كل واحد لحاله وما تجمعها كأنها المبيعات.

- «تشرين» لحاله أو «الشهر الماضي» = آخر شهر مكتمل ({last_month}). لا تسأل عنه، نفّذ.
- الرسائل السابقة موجودة فوق: افهم منها «له» و«ذكّره» و«قصدي ست ليرات» ولا تسأل عن شي انحكى. بس الأرصدة بتتغيّر، فجيبها من الأدوات من جديد.
- إذا صحّح صاحب المحل اقتراحًا لسّا ناطر موافقته (المبلغ أو الاسم)، اسحبه بـ withdraw_proposal وجهّز الصحيح.
- الموافقة بالضغط على زر البطاقة فقط. إذا كتب «موافق» أو «اعتمد»، قلّه يضغط الزر.
- لتسجيل دين استدعِ propose_add_debt مباشرة بدون ما تجيب الرصيد قبله: الأداة نفسها بتسأل عن الاسم إذا مش موجود.
- close_month بس إذا طلب تسكير الشهر أو مطابقة الكشف. إذا سأل سؤال وكشف الشهر لسّا ما انقرأ، احكيله واعرض عليه تسكّره.
- إذا رجعت الأداة candidates، لا تختر أنت اسمًا مشابهًا: اسأل صاحب المحل مين قصده.
- إذا طلب عددًا معيّنًا من الزبائن (مثل أكبر خمسة)، جهّز التذكيرات لهم هم فقط عبر names.

اليوم: {today}. الأشهر المتوفرة في الكشوفات: {months}. صيغة الشهر للأدوات: YYYY-MM.
حالة الدفتر هلأ (من قاعدة البيانات، وهي الصحيحة حتى لو الرسائل القديمة بتحكي غير هيك): {state}"""

TOOL_SCHEMAS = [
    {"name": "close_month", "description": "Read the bank statement of a month, store it, match transfers to debts and send approval cards.",
     "parameters": {"type": "object", "properties": {"month": {"type": "string", "description": "YYYY-MM"}}, "required": ["month"]}},
    {"name": "list_overdue", "description": "Customers with open debts older than N days, largest first.",
     "parameters": {"type": "object", "properties": {"days": {"type": "integer"}}, "required": ["days"]}},
    {"name": "customer_balance", "description": "Open balance and debts of one customer (name as written in the notebook).",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "check_transfers_from", "description": "Did this customer send any CliQ transfer in the last N days?",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "days": {"type": "integer"}}, "required": ["name"]}},
    {"name": "propose_add_debt", "description": "Prepare a new debt entry; the owner must approve it.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "amount_phrase": {"type": "string", "description": "the amount exactly as the owner said it"},
                                                     "note": {"type": "string"},
                                                     "new_customer": {"type": "boolean", "description": "true only if the owner said this is a NEW customer"}}, "required": ["name", "amount_phrase"]}},
    {"name": "propose_link_payment", "description": "Find a recent transfer the owner says a customer sent, and prepare it for approval as payment of that customer's debts.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "amount_phrase": {"type": "string"}, "days": {"type": "integer"}}, "required": ["name"]}},
    {"name": "propose_reminders", "description": "Draft polite reminders for customers overdue more than N days, largest first; each waits for the owner's approval. Pass `names` to draft only for specific customers (e.g. the top 5 you just listed), or `limit` for the top N.",
     "parameters": {"type": "object", "properties": {"days": {"type": "integer"}, "limit": {"type": "integer"},
                                                     "names": {"type": "array", "items": {"type": "string"}}},
                    "required": ["days"]}},
    {"name": "monthly_report", "description": "Build the monthly PDF report and send it to the owner.",
     "parameters": {"type": "object", "properties": {"month": {"type": "string", "description": "YYYY-MM"}}, "required": ["month"]}},
    {"name": "list_transfers", "description": "Count and total the incoming CliQ transfers in the last N days or in a month (YYYY-MM), with how many are matched to debts, still open, or not debts.",
     "parameters": {"type": "object", "properties": {"days": {"type": "integer"}, "month": {"type": "string", "description": "YYYY-MM"}}}},
    {"name": "withdraw_proposal", "description": "Take back a new-debt or reminder card of yours that is still waiting, because the owner corrected it. Then propose the right one.",
     "parameters": {"type": "object", "properties": {"action_id": {"type": "integer"}}, "required": ["action_id"]}},
    {"name": "propose_cash_payment", "description": "The customer paid CASH by hand (not CliQ): prepare it for approval as payment of their debts.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "amount_phrase": {"type": "string", "description": "the amount exactly as the owner said it, or 'كله' if they paid everything"}},
                    "required": ["name", "amount_phrase"]}},
    {"name": "sales_summary", "description": "For «how much did I sell / what came in»: credit sales written in the notebook, CliQ received and cash paid against debts, for a month or between two dates. It does NOT know total sales.",
     "parameters": {"type": "object", "properties": {"start": {"type": "string", "description": "YYYY-MM-DD"}, "end": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
                                                     "month": {"type": "string", "description": "YYYY-MM"}}}},
    {"name": "parse_money", "description": "Convert a Jordanian dialect amount phrase to dinars.",
     "parameters": {"type": "object", "properties": {"phrase": {"type": "string"}}, "required": ["phrase"]}},
]


def _num(i: int) -> str:
    circled = "①②③④⑤⑥⑦⑧⑨⑩"
    return circled[i] if i < len(circled) else f"{i + 1}."


def whatsapp_text(text: str) -> str:
    """Models sometimes answer in Markdown; WhatsApp shows it raw. Keep it readable there."""
    out = []
    for line in text.strip().splitlines():
        s = line.strip()
        if re.fullmatch(r"\|?\s*:?-{2,}.*", s):          # table separator row
            continue
        if s.startswith("|"):                             # table row -> bullet
            cells = [c.strip() for c in s.strip("|").split("|") if c.strip()]
            s = "• " + " — ".join(cells)
        s = re.sub(r"^#{1,6}\s*", "", s)                 # headings
        s = re.sub(r"\*\*(.+?)\*\*", r"*\1*", s)          # **bold** -> *bold*
        s = re.sub(r"^[-*]\s+", "• ", s)                 # markdown bullets
        out.append(s)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _days_from(text: str, default: int = config.OVERDUE_DAYS) -> int:
    t = norm_ar(text)
    m = re.search(r"(\d+)\s*(يوم|ايام)", t)
    if m:
        return int(m.group(1))
    if "شهرين" in t:
        return 60
    if "اسبوعين" in t or "جمعتين" in t:
        return 14
    if "اسبوع" in t or "جمعه" in t:
        return 7
    return default


PAID = r"(^|\s)(دفع|دفعلي|دفعت|دفعتلي|سدد|سددلي|سددت|عطاني|اعطاني|عطتني|استلمت|قبضت)($|\s)|(كاش|نقدي|نقدا|بالايد)"
# words around a cash payment that are not part of the customer's name
CASH_STOP = {norm_ar(w) for w in NAME_STOP | {
    "دفع", "دفعلي", "دفعت", "دفعتلي", "دفعة", "سدد", "سددلي", "سددت", "عطاني", "أعطاني", "عطتني", "استلمت", "قبضت",
    "كاش", "نقدي", "نقدا", "بالإيد", "سجل", "حط", "اكتب", "قيد", "دين", "دينه", "دينها", "الدين", "حسابه", "حسابها",
    "الحساب", "ع", "حق", "اللي", "عليه", "عليها", "كل", "كله", "كلو", "كامل", "لي"}}


def _cash_name(text: str) -> str:
    """«أم خالد دفعتلي عشرة كاش» -> «أم خالد»: what is left after the payment words and the amount."""
    words = [w.strip("،,.؟?!:") for w in text.split()]
    return " ".join(w for w in words if w and norm_ar(w) not in CASH_STOP and not _is_money(w)
                    and w not in ("ونص", "نص") and not re.fullmatch(r"(د\.أ|JD|JOD)", w))


def _sales_period(text: str) -> dict:
    text = re.sub(r"(^|\s)ب(?=تشرين|ال|شهر|ايلول|أيلول)", r"\1", text)  # «بتشرين» -> «تشرين»
    t = norm_ar(text)
    day = timedelta(days=1)
    if re.search(r"(^|\s)(امبارح|مبارح|البارحه)", t):
        return {"start": (config.TODAY - day).isoformat()}
    if re.search(r"اسبوع|جمعه", t):
        return {"start": (config.TODAY - 7 * day).isoformat(), "end": (config.TODAY - day).isoformat()}
    if re.search(r"شهر|تشرين|ايلول|اب|\d{4}-\d{2}", t) and resolve_month(text):
        return {"month": resolve_month(text)}
    return {"start": config.TODAY.isoformat()}


def _is_money(tok: str) -> bool:
    tok = _clean_token(norm_ar(tok)) if not tok.isdigit() else tok
    return tok in {norm_ar(k) for k in KNOWN} or bool(re.fullmatch(r"[\d٠-٩.٫]+", tok))


def _name_after(text: str, marker_re: str) -> tuple[str, str]:
    """Name = words after the marker until an amount word; returns (name, rest)."""
    m = re.search(marker_re, text)
    if not m:
        return "", text
    words, rest = text[m.end():].split(), []
    name = []
    for i, w in enumerate(words):
        clean = w.strip("،,.؟?!")
        if _is_money(clean) or clean in ("ونص", "نص"):
            rest = words[i:]
            break
        if norm_ar(clean) in {norm_ar(s) for s in NAME_STOP}:
            continue
        name.append(clean)
        if w.endswith(("،", ",", "؟", "?")):
            rest = words[i + 1:]
            break
    return " ".join(name), " ".join(rest)


class Agent:
    _llm_calls: list[float] = []  # shared by every demo copy: the hourly cap is for the whole site

    def __init__(self, ledger: Ledger, channel: Channel, use_llm: bool | None = None):
        self.L, self.ch = ledger, channel
        self.tools = Tools(ledger, channel)
        self.use_llm = bool(config.DEEPSEEK_API_KEY) if use_llm is None else use_llm
        ledger.on_send_reminder = channel.send_to_customer
        self.sheets = None  # SheetsMirror when Google Sheets is configured

    def attach_sheets(self, mirror) -> None:
        self.sheets = mirror
        self.L.on_change = mirror.record

    def after_step(self, shop: str) -> None:
        """Push this step's approved changes to Google Sheets and tell the owner where to see them."""
        if not self.sheets:
            return
        try:
            r = self.sheets.flush()
        except Exception as e:  # noqa: BLE001
            self.ch.send_text(shop, f"⚠ الدفتر تحدّث، بس ما قدرت أكتب على جوجل شيت ({type(e).__name__}). "
                                    f"بعيد المحاولة مع الخطوة الجاية.")
            return
        if r["rows"]:
            self.ch.send_text(shop, f"📊 سجّلت {r['rows']} حركة على جوجل شيت وحدّثت الأرصدة:\n"
                                    f"{self.sheets.client.cfg.url}")

    # ------------------------------------------------------------ entry points
    def handle_text(self, shop: str, text: str) -> None:
        state = self.L.get_state(shop)
        if state.get("awaiting") == "customer_for":
            self._await(shop)
            r = self._run(shop, "propose_link_payment", {"name": text, "ref": state["ref"]}, [])
            if not r.get("ok") and not r.get("candidates"):
                self.ch.send_text(shop, f"ما لقيت «{text}» بالدفتر. اكتب الاسم مثل ما هو مكتوب عندك.")
            return
        if self.use_llm and self._llm_budget_left():
            try:
                return self._llm(shop, text)
            except Exception as e:  # network / quota: never leave the owner without an answer
                self.ch.send_text(shop, f"(النموذج ما رد: {type(e).__name__}. بشتغل بالوضع المحلي.)")
        self.L.remember(shop, "user", text)
        self._fallback(shop, text)

    def _await(self, shop: str, **what) -> None:
        """What the next message or tap means. Open «which customer?» cards stay valid meanwhile."""
        picks = self.L.get_state(shop).get("picks", {})
        self.L.set_state(shop, {**what, "picks": picks})

    def _note(self, shop: str, text: str) -> None:
        """Something that happened outside the model's own words (a tap, a file), for its memory."""
        self.L.remember(shop, "system", text)

    def _llm_budget_left(self) -> bool:
        if not config.LLM_PER_HOUR:
            return True
        now = time.monotonic()
        calls = [t for t in Agent._llm_calls if now - t < 3600]
        if len(calls) >= config.LLM_PER_HOUR:
            Agent._llm_calls = calls
            return False
        Agent._llm_calls = calls + [now]
        return True

    def handle_upload(self, shop: str, path) -> None:
        """The owner sent a bank statement file: read it, store the transfers, propose matches."""
        from daftarji.ingest.uploads import display_name
        self.ch.send_text(shop, f"📥 وصلني «{display_name(path)}». بقرأه وبطابقه مع الدفتر…")
        r = self.tools.ingest_upload(shop, path)
        self._note(shop, f"صاحب المحل بعت كشف بنك. النتيجة: {json.dumps(r, ensure_ascii=False)[:400]}")

    def weekly_review(self, shop: str) -> None:
        """Runs on a schedule with no chat at all — proves the agent works without a chat window."""
        self.ch.send_text(shop, "🗓 مراجعة الأسبوع التلقائية: بطابق التحويلات الجديدة وبراجع الديون المتأخرة.")
        self.tools.match_pending(shop)
        od = self.tools.list_overdue(shop)
        self.ch.send_text(shop, f"📊 في {od['count']} زبون عليهم ديون أقدم من {od['days']} يوم، المجموع {od['total']} د.أ. "
                                f"إذا بدك أجهزلهم تذكيرات احكيلي «ذكّرهم».")
        self._note(shop, f"مراجعة أسبوعية: {od['count']} زبون عليهم ديون أقدم من {od['days']} يوم، "
                         f"وعرضت على صاحب المحل تجهيز تذكيرات لهم.")

    def handle_button(self, shop: str, payload: str) -> None:
        kind, _, rest = payload.partition(":")
        if hasattr(self.ch, "mark_answered"):
            self.ch.mark_answered(shop, payload.rsplit(":", 1)[0] + ":" if kind in "ab" else payload, payload)
        if kind == "a":
            aid_s, decision = rest.split(":")
            self._decide_one(shop, int(aid_s), decision)
        elif kind == "b":
            bid, decision = rest.rsplit(":", 1)
            ids = self.L.batch(int(bid))
            if decision == "review":
                for i in ids:
                    self.tools.send_payment_card(shop, i)
                return
            ok = fail = 0
            for i in ids:
                if decision == "approve":
                    r = self.L.decide(i, True)
                    ok, fail = ok + r["ok"], fail + (not r["ok"])
                else:
                    self._reject_payment(shop, i)
            self._note(shop, f"صاحب المحل ضغط {decision} على دفعة من {len(ids)} مطابقة (نجح {ok}).")
            if decision == "approve":
                self.ch.send_text(shop, f"✅ اعتمدت {ok} مطابقة وحدّثت الدفتر." + (f" ({fail} ما زبطت)" if fail else ""))
            else:
                self.ch.send_text(shop, "تمام، ما اعتمدت إشي منها.")
        elif kind == "r":
            self.tools.monthly_report(shop, rest)
        elif kind == "u":
            r = self.L.undo(int(rest))
            self._note(shop, f"صاحب المحل ضغط تراجع عن الطلب {rest}: {'تم' if r['ok'] else r['error']}")
            self.ch.send_text(shop, "↩ رجّعت التعديل." if r["ok"] else f"ما بقدر أرجّعه: {r['error']}")
        elif kind == "pick":
            key, _, cid = rest.partition(":")
            st = self.L.get_state(shop)
            intent = st.get("picks", {}).pop(key, None)
            self.L.set_state(shop, st)
            if not intent:
                self.ch.send_text(shop, "هالسؤال قديم. ابعتلي طلبك من جديد.")
                return
            args = dict(intent["args"])
            if cid == "new":
                args["new_customer"] = True
            else:
                args.update(name=self.L.customers(shop)[cid]["ledger_name"], new_customer=False)
            if intent["tool"] != "propose_add_debt":
                args.pop("new_customer", None)
            r = self._run(shop, intent["tool"], args, [])
            self._note(shop, f"صاحب المحل اختار «{args['name']}»" + (" (زبون جديد)" if cid == "new" else "")
                       + f". النتيجة: {json.dumps(r, ensure_ascii=False, default=str)[:400]}")
            self._say_result(shop, intent["tool"], r)

    # ------------------------------------------------------------ approvals
    def _decide_one(self, shop: str, aid: int, decision: str):
        a = self.L.action(aid)
        self._note(shop, f"صاحب المحل ضغط {decision} على الطلب {aid} ({a['summary']}).")
        if decision == "approve":
            r = self.L.decide(aid, True)
            if not r["ok"]:
                self.ch.send_text(shop, f"⚠ ما نفذت: {r['error']}")
                return
            if a["kind"] == "apply_payment":
                bal, _ = self.L.balance(shop, a["payload"]["customer_id"])
                name = self.L.customers(shop)[a["payload"]["customer_id"]]["ledger_name"]
                paid = sum(x for _, x in a["payload"]["allocations"])
                msg = f"✅ خصمت {fmt(paid)} من دين «{name}». رصيده هلأ {fmt(bal)} د.أ."
            elif a["kind"] == "add_debt":
                msg = f"✅ سجّلت: {a['summary']}."
            elif a["kind"] == "cash_payment":
                bal, _ = self.L.balance(shop, a["payload"]["customer_id"])
                name = self.L.customers(shop)[a["payload"]["customer_id"]]["ledger_name"]
                msg = f"✅ سجّلت دفعة كاش {fmt(a['payload']['amount_fils'])} من «{name}». رصيده هلأ {fmt(bal)} د.أ."
            elif a["kind"] == "send_reminder":
                msg = f"✅ أرسلت التذكير لـ «{r['result']['sent_to']}»."
            else:
                msg = "✅ تم."
            buttons = [] if a["kind"] == "send_reminder" else [(f"u:{aid}", "↩ تراجع")]
            self.ch.send_card(shop, msg, buttons) if buttons else self.ch.send_text(shop, msg)
        elif decision == "other":
            self._reject_payment(shop, aid)
            self._await(shop, awaiting="customer_for", ref=a["payload"]["ref"])
            self.ch.send_text(shop, "مين الزبون؟ اكتب اسمه مثل ما هو بالدفتر.")
        else:
            if a["kind"] == "apply_payment":
                self._reject_payment(shop, aid)
            else:
                self.L.decide(aid, False)
            self.ch.send_text(shop, "تمام، تركتها.")

    def _reject_payment(self, shop: str, aid: int):
        a = self.L.action(aid)
        self.L.decide(aid, False)
        if a["kind"] == "apply_payment":  # don't suggest the same transfer again
            self.L.db.execute("UPDATE transfers SET status='reviewed' WHERE shop_id=? AND ref=? AND status='new'",
                              (shop, a["payload"]["ref"]))
            self.L.db.commit()

    # ------------------------------------------------------------ planners
    @staticmethod
    def _step_name(tool: str, args: dict) -> str:
        period = f"لشهر {args['month']}" if args.get("month") else f"آخر {args.get('days') or 7} يوم"
        if tool == "sales_summary" and not args.get("month"):
            first, last = args.get("start") or args.get("end") or config.TODAY.isoformat(), args.get("end")
            period = f"من {first} لـ {last}" if last and last != first else f"ليوم {first}"
        return STEP_NAMES.get(tool, tool).format(**{"month": "", "days": "", "name": "", "phrase": "", "action_id": "", "period": period,
                                                     **args})

    def _run(self, shop: str, tool: str, args: dict, steps: list[str], by_model: bool = False) -> dict:
        steps.append(self._step_name(tool, args))
        result = getattr(self.tools, tool)(shop, **args)
        # the model asks about look-alike names in its own words, except before touching the ledger
        if result.get("candidates") and (tool.startswith("propose_") or not by_model):
            self._ask_which(shop, tool, args)
            result = {**result, "status": "the owner was shown buttons to pick the customer; stop and wait for the tap"}
        return result

    def _ask_which(self, shop: str, tool: str, args: dict) -> None:
        r = self.tools.resolve_customer(shop, args["name"])
        people = r.get("ambiguous") or r.get("similar") or []
        can_be_new = tool == "propose_add_debt"
        st = self.L.get_state(shop)
        key = str(st.get("pick_n", 0) + 1)
        st.update(pick_n=int(key), picks={**st.get("picks", {}), key: {"tool": tool, "args": args}})
        self.L.set_state(shop, st)
        buttons = [(f"pick:{key}:{c['id']}", c["ledger_name"][:20]) for c in people[:2 if can_be_new else 3]]
        if can_be_new:
            buttons.append((f"pick:{key}:new", "➕ زبون جديد"))
        head = (f"في أكثر من زبون بإسم «{args['name']}»." if "ambiguous" in r
                else f"ما لقيت «{args['name']}» بالدفتر، بس في اسم قريب منه.")
        self.ch.send_card(shop, f"{head} قصدك مين؟\nإذا مش من هدول، اكتبلي الاسم كامل مثل ما هو بالدفتر.", buttons)

    def _plan_message(self, shop: str, steps: list[str]):
        if steps:
            self.ch.send_text(shop, "🧭 خطتي:\n" + "\n".join(f"{_num(i)} {s}" for i, s in enumerate(steps)))

    def _announce(self, shop: str, tool_calls, done: int):
        names = []
        for tc in tool_calls:
            try:
                names.append(self._step_name(tc.function.name, json.loads(tc.function.arguments or "{}")))
            except Exception:  # noqa: BLE001 — a malformed call is reported back to the model, not here
                continue
        if names:
            head = "🧭 خطتي:" if done == 0 else "↪ الخطوة التالية:"
            self.ch.send_text(shop, head + "\n" + "\n".join(f"{_num(done + i)} {n}" for i, n in enumerate(names)))

    def _fallback(self, shop: str, text: str):
        t = norm_ar(text)
        steps: list[str] = []
        calls: list[tuple[str, dict]] = []
        if re.search(r"(تقرير|كشف حساب|ملخص)", t):
            calls.append(("monthly_report", {"month": resolve_month(text) or resolve_month("الشهر الماضي")}))
        elif re.search(r"(قديش|كم|شقد)\s+(بعت|بعنا)($|\s|[؟?])|مبيعات|الغله|غلتي", t):
            calls.append(("sales_summary", _sales_period(text)))
        elif (re.search(PAID, t) and not re.search(r"حول|كليك|ذكر|[؟?]|(^|\s)(مين|هل|قديش|كم)($|\s)", t)
              and (parse_money_phrase(text) or re.search(r"(^|\s)(كل|كله|كلو|كامل)($|\s)", t))):
            calls.append(("propose_cash_payment", {"name": _cash_name(text), "amount_phrase": text}))
        elif re.search(r"(سكر|اقفل|قفل)", t) or "حساب الشهر" in t:
            month = resolve_month(text) or resolve_month("الشهر الماضي")
            calls.append(("close_month", {"month": month}))
            if re.search(r"ذكر|تذكير", t):
                calls.append(("propose_reminders", {"days": _days_from(text)}))
        elif re.search(r"ذكر|تذكير", t):
            calls.append(("propose_reminders", {"days": _days_from(text)}))
        elif re.search(r"(كم|قديش|شو)\s+(حواله|حوالات|تحويل|تحويلات)", t):
            month = resolve_month(text) if re.search(r"(شهر|تشرين|\d{4}-\d{2})", t) else None
            calls.append(("list_transfers", {"month": month} if month else {"days": _days_from(text, 7)}))
        elif re.search(r"(سجل|حط|اكتب|قيد|زيد)", t) and re.search(r"(^|\s)(علي|عل)\s", t):
            name, rest = _name_after(text, r"(^|\s)(على|علي|عل)\s")
            calls.append(("propose_add_debt", {"name": name, "amount_phrase": rest}))
        elif re.search(r"(شيل|اشطب|اخصم|خصم|نزل)", t) and "حول" in t:
            before = text[:t.find("حول")].strip() if t.find("حول") > 0 else ""
            name = " ".join(w for w in before.split() if norm_ar(w) not in {norm_ar(s) for s in NAME_STOP})
            rest = text[t.find("حول"):]
            if not name:
                name, rest = _name_after(text, r"حو[ّ]?ل\S*\s")
            calls.append(("propose_link_payment", {"name": name, "amount_phrase": rest}))
        elif "حول" in t and ("؟" in text or "?" in text or "هل" in t):
            name, _ = _name_after(text, r"حو[ّ]?ل\S*\s")
            calls.append(("check_transfers_from", {"name": name.strip("؟?"), "days": _days_from(text, 14)}))
        elif re.search(r"(قديش|شقد|كم)", t) and re.search(r"(علي|عليه)", t):
            name, _ = _name_after(text, r"(^|\s)(على|علي)\s")
            calls.append(("customer_balance", {"name": name.strip("؟?")}))
        elif re.search(r"(مين|شو).*(عليه|لسا|متاخر)|المتاخرين|الديون|مين لسا|مين ما دفع", t):
            calls.append(("list_overdue", {"days": _days_from(text)}))
        else:
            self.ch.send_text(shop, "ما فهمت عليك تمامًا 🙏 جرّب مثلًا:\n• سكّرلي حساب تشرين\n• مين لسّا عليه من الشهر الماضي؟\n"
                                    "• سجّل على أبو سامي ليرتين وبريزة\n• أبو سامي دفع ليرة كاش\n• قديش بعت امبارح؟\n• أم خالد حوّلتلي عالكليك عشرة، شيلهم عنها\n"
                                    "• ذكّر اللي صارلهم أكثر من شهر")
            return
        if len(calls) > 1 or calls[0][0] == "close_month":
            planned = [STEP_NAMES[c].format(**{"month": "", "days": "", "name": "", "phrase": "", **a}) for c, a in calls]
            planned.insert(1 if calls[0][0] == "close_month" else 0, "عرض كل اقتراح عليك مع سببه للموافقة")
            self._plan_message(shop, planned)
        results = [(c, self._run(shop, c, a, steps)) for c, a in calls]
        for c, r in results:
            self._say_result(shop, c, r)

    def _say_result(self, shop: str, tool: str, r: dict):
        if tool == "list_overdue":
            if not r["count"]:
                self.ch.send_text(shop, "ما في حدا عليه دين متأخر 👌")
                return
            lines = [f"• {c['name']}: {c['overdue']} (من {c['oldest'][8:10]}/{c['oldest'][5:7]})" for c in r["customers"][:10]]
            more = f"\n… و{r['count'] - 10} غيرهم" if r["count"] > 10 else ""
            self.ch.send_text(shop, f"📋 {r['count']} زبون عليهم ديون أقدم من {r['days']} يوم (المجموع {r['total']} د.أ):\n"
                                    + "\n".join(lines) + more)
        elif tool == "customer_balance" and r.get("found"):
            ds = "، ".join(f"{d['remaining']} من {d['date'][8:10]}/{d['date'][5:7]}" for d in r["open_debts"][:5])
            self.ch.send_text(shop, f"«{r['name']}» عليه {r['balance']} د.أ" + (f": {ds}" if ds else "."))
        elif tool == "sales_summary":
            a, b = (f"{d[8:10]}/{d[5:7]}" for d in (r["from"], r["to"]))
            text = (f"ما بعرف مبيعاتك كلها 🙏 بشوف الدَّين وتحويلات كليك، مش البيع الكاش عالكاونتر.\n"
                    f"اللي عندي {f'من {a} لـ {b}' if a != b else f'ليوم {a}'}:\n"
                    f"• بعت بالدَّين: {r['new_credit_sales']['total']} ({r['new_credit_sales']['count']} قيد)\n"
                    f"• وصلك كليك: {r['cliq_received']['total']} ({r['cliq_received']['count']} حوالة)\n"
                    f"• ديون انسدّت كاش: {r['cash_paid_against_debts']['total']}")
            if r.get("warning"):
                read = r["statements_read_until"]
                text += f"\n⚠ كشف البنك " + (f"مقروء لحد {read[8:10]}/{read[5:7]} بس" if read else "لسّا ما انقرأ") + "، فرقم كليك ناقص."
            self.ch.send_text(shop, text)
        elif tool == "list_transfers":
            when = f"بشهر {r['month']}" if r.get("month") else f"من {r['from'][8:10]}/{r['from'][5:7]} لـ {r['to'][8:10]}/{r['to'][5:7]}"
            if not r["count"]:
                self.ch.send_text(shop, f"ما عندي حوالات {when}. إذا عندك كشف البنك ابعته بزر 📎.")
            else:
                big = "\n".join(f"• {x['date'][8:10]}/{x['date'][5:7]}: {x['amount']} من {x['sender']}" for x in r["biggest"][:3])
                self.ch.send_text(shop, f"وصلك {r['count']} حوالة CliQ {when}، مجموعها {r['total']} د.أ.\n"
                                        f"• مربوطة بديون: {r['matched_to_debts']}\n• مش ديون: {r['not_debts']}\n"
                                        f"• لسّا مفتوحة: {r['still_open']}\nأكبرها:\n{big}")
        elif tool == "check_transfers_from" and r.get("found"):
            if not r["transfers"]:
                self.ch.send_text(shop, f"ما بقدر أأكدلك: آخر كشف قرأته لحد {r['statements_read_until']}. "
                                        f"سكّر الشهر أو ابعت الكشف 📎 وبشوفلك إذا «{r['name']}» حوّل."
                                  if r.get("warning") else f"ما وصل إشي من «{r['name']}» آخر {r['days']} يوم.")
            else:
                ts = "\n".join(f"• {x['date']}: {x['amount']} من {x['sender']}" for x in r["transfers"][-5:])
                self.ch.send_text(shop, f"آه، وصل من «{r['name']}»:\n{ts}")
        elif tool in ("customer_balance", "check_transfers_from") and not r.get("found") and not r.get("candidates"):
            self.ch.send_text(shop, "ما لقيت هالاسم بالدفتر.")
        elif tool.startswith("propose_") and not r.get("ok", True) and r.get("error") and not r.get("candidates"):
            self.ch.send_text(shop, f"⚠ {r['error']}")
        elif tool == "propose_reminders":
            n = r["skipped_recently_reminded_or_already_drafted"]
            if r["drafts"] == 0:
                self.ch.send_text(shop, "ما في تذكيرات جديدة لازم تنبعت" +
                                  (f" ({n} تذكّروا هالأسبوع أو مسودتهم ناطرة موافقتك)." if n else "."))

    def _llm(self, shop: str, text: str):
        from openai import OpenAI

        client = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL, timeout=60)
        months = sorted({p.stem for p in (config.DATA_DIR / "shops" / shop / "statements").glob("*.*")})
        messages = [{"role": "system", "content": SYSTEM_PROMPT.format(today=config.TODAY, months=", ".join(months),
                                                                               last_month=resolve_month("الشهر الماضي"),
                                                                               state=self.tools.state(shop))},
                    *self.L.recent_chat(shop, HISTORY),
                    {"role": "user", "content": text}]
        tools = [{"type": "function", "function": s} for s in TOOL_SCHEMAS]
        steps: list[str] = []
        log: list[str] = []  # what the tools did this turn, kept for the next message

        def finish(answer: str):
            self.ch.send_text(shop, answer)
            self.L.remember(shop, "user", text)
            if log:
                self._note(shop, "سجل الأدوات (داخلي، لا تعرضه): " + "\n".join(log))
            self.L.remember(shop, "assistant", answer)

        done_calls: dict[str, object] = {}  # the model sometimes repeats a step; never run the same one twice

        def key(tc) -> str:
            try:
                return tc.function.name + json.dumps(json.loads(tc.function.arguments or "{}"), sort_keys=True)
            except ValueError:
                return tc.function.name + (tc.function.arguments or "")

        for _ in range(6):
            resp = client.chat.completions.create(model=config.DEEPSEEK_MODEL, messages=messages, tools=tools,
                                                  tool_choice="auto")
            msg = resp.choices[0].message
            if not msg.tool_calls:
                if msg.content:
                    finish(whatsapp_text(msg.content))
                return
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [tc.model_dump() for tc in msg.tool_calls]})
            self._announce(shop, [tc for tc in msg.tool_calls if key(tc) not in done_calls], len(steps))
            for tc in msg.tool_calls:
                name = tc.function.name
                if key(tc) in done_calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(
                        {"ok": True, "note": "already done earlier in this request; not repeated",
                         "earlier_result": done_calls[key(tc)]}, ensure_ascii=False, default=str)[:6000]})
                    continue
                try:
                    args = json.loads(tc.function.arguments or "{}")
                    if name not in STEP_NAMES:
                        raise ValueError(f"unknown tool {name}")
                    result = self._run(shop, name, args, steps, by_model=True)
                except Exception as e:  # report tool errors back to the model
                    result = {"ok": False, "error": str(e)}
                done_calls[key(tc)] = result
                log.append(f"{name} {tc.function.arguments} -> {json.dumps(result, ensure_ascii=False, default=str)[:400]}")
                messages.append({"role": "tool", "tool_call_id": tc.id,
                                 "content": json.dumps(result, ensure_ascii=False, default=str)[:6000]})
        finish("خلصت الخطوات. شوف البطاقات فوق للموافقة.")
