"""Run: .venv/bin/python -m pytest -q"""
import json

import pytest

from daftarji.config import DATA_DIR
from daftarji.money import fmt, parse_amount, parse_money_phrase
from daftarji.names import name_similarity, skeleton

SHOPS = ("yasmine", "sanabel", "qalam")


@pytest.fixture(scope="session", autouse=True)
def synthetic_data():
    if not (DATA_DIR / "shops" / "qalam" / "ground_truth.json").exists():
        from daftarji.data_gen.generate import main
        main()


@pytest.fixture
def ledger(tmp_path):
    from daftarji.ledger.store import Ledger
    L = Ledger(tmp_path / "test.db")
    L.reset_from_seeds()
    return L


# ---------------------------------------------------------------- money and names
@pytest.mark.parametrize("phrase,fils", [
    ("ليرتين وبريزة", 2100), ("عشرة ونص", 10500), ("نص ليرة", 500), ("خمسة وسبعين قرش", 750),
    ("٣ ليرات", 3000), ("12.5", 12500), ("ليرة ونص", 1500), ("شلن", 50), ("عالكليك عشرة، شيلهم عنها", 10000),
])
def test_dialect_money(phrase, fils):
    assert parse_money_phrase(phrase) == fils


def test_statement_amounts():
    assert parse_amount("١٢٫٥٠٠") == 12500
    assert parse_amount("1,250.000 JOD") == 1250000
    assert parse_amount("+3.250") == 3250
    assert fmt(2100) == "2.100"


@pytest.mark.parametrize("latin,arabic", [
    ("MOHAMMED", "محمد"), ("MUHAMMAD", "محمد"), ("ALZOUBI", "الزعبي"), ("AL-TARAWNEH", "الطراونة"),
    ("OBEIDAT", "عبيدات"), ("YOUSEF", "يوسف"), ("ALQUDAH", "القضاة"),
])
def test_skeletons_match(latin, arabic):
    assert skeleton(latin) == skeleton(arabic)


def test_son_pays_for_father():
    score, why = name_similarity("AHMAD KHALED ALZOUBI", "أبو أحمد الزعبي")
    assert score > 0.9 and "الابن" in why


# ---------------------------------------------------------------- statements
@pytest.mark.parametrize("shop", SHOPS)
def test_every_format_reads_exactly(shop):
    from daftarji.ingest.statements import ingest
    base = DATA_DIR / "shops" / shop
    truth = json.loads((base / "ground_truth.json").read_text(encoding="utf-8"))
    txs, report = ingest(sorted((base / "statements").iterdir()))
    present = {r for r, v in truth.items() if not v["dropped"]}
    assert {t.ref for t in txs} == present                      # duplicates removed, nothing invented
    assert all(truth[t.ref]["amount_fils"] == t.amount_fils for t in txs)
    assert not report.unreadable_rows
    assert report.gaps                                          # missing rows are detected


# ---------------------------------------------------------------- matching quality
def test_high_confidence_precision():
    from daftarji.eval.accuracy import evaluate_shop
    for shop in SHOPS:
        st = evaluate_shop(shop)["all"]
        assert st["high_customer_ok"] / st["high_total"] >= 0.95


# ---------------------------------------------------------------- the approval gate
def test_no_action_can_move_money():
    from daftarji.ledger.store import EXECUTORS
    # cash_payment only writes down money the owner says was handed over: nothing here sends or requests money
    assert set(EXECUTORS) == {"apply_payment", "mark_not_debt", "add_debt", "send_reminder", "cash_payment"}


def test_nothing_changes_before_approval(ledger):
    shop = "yasmine"
    cid = next(iter(ledger.customers(shop)))
    before, _ = ledger.balance(shop, cid)
    aid = ledger.propose(shop, "add_debt", {"customer_id": cid, "amount_fils": 2100, "note": "test"}, "t")
    assert ledger.balance(shop, cid)[0] == before                # proposed only
    assert ledger.decide(aid, True)["ok"]
    assert ledger.balance(shop, cid)[0] == before + 2100         # approved -> written
    assert ledger.undo(aid)["ok"]
    assert ledger.balance(shop, cid)[0] == before                # undo restores
    assert not ledger.decide(aid, True)["ok"]                    # can't approve twice


def test_rejected_action_is_not_executed(ledger):
    shop = "yasmine"
    cid = next(iter(ledger.customers(shop)))
    before, _ = ledger.balance(shop, cid)
    aid = ledger.propose(shop, "add_debt", {"customer_id": cid, "amount_fils": 5000}, "t")
    ledger.decide(aid, False)
    assert ledger.balance(shop, cid)[0] == before


def test_reminder_once_a_week(ledger):
    shop = "yasmine"
    sent = []
    ledger.on_send_reminder = lambda s, c, t, *rest: sent.append(t)
    cid = next(iter(ledger.customers(shop)))
    a1 = ledger.propose(shop, "send_reminder", {"customer_id": cid, "text": "مرحبا"}, "r")
    a2 = ledger.propose(shop, "send_reminder", {"customer_id": cid, "text": "مرحبا"}, "r")
    assert ledger.decide(a1, True)["ok"]
    assert not ledger.decide(a2, True)["ok"]
    assert len(sent) == 1


def test_reminder_sends_what_is_owed_now(ledger):
    """A payment approved after the draft was written must not leave a stale amount in the message."""
    from daftarji.agent.tools import Tools
    from daftarji.channels.base import MemoryChannel
    shop, sent = "yasmine", []
    ledger.on_send_reminder = lambda s, c, t, *rest: sent.append(t)
    tools = Tools(ledger, MemoryChannel())
    row = tools.list_overdue(shop)["customers"][0]
    tools.propose_reminders(shop, names=[row["name"]])
    draft = next(a for a in ledger.pending(shop) if a["kind"] == "send_reminder")
    _, debts = ledger.balance(shop, row["customer_id"])
    oldest = min((d for d in debts if d.remaining_fils), key=lambda d: d.date)
    aid = ledger.propose(shop, "add_debt", {"customer_id": row["customer_id"], "amount_fils": 1000}, "t")
    ledger.decide(aid, True)  # unrelated new debt: not overdue, must not change the reminder
    pay = ledger.propose(shop, "apply_payment", {"ref": "TEST-PAY", "customer_id": row["customer_id"],
                                                 "allocations": [[oldest.id, 1000]]}, "t")
    ledger.db.execute("INSERT INTO transfers(ref,shop_id,date,amount_fils,sender,alias,description,status) "
                      "VALUES('TEST-PAY',?, '2026-11-30', 1000, 'X', '', '', 'new')", (shop,))
    assert ledger.decide(pay, True)["ok"]
    assert ledger.decide(draft["id"], True)["ok"]
    now = tools.list_overdue(shop)["customers"]
    expected = next(r["overdue"] for r in now if r["customer_id"] == row["customer_id"])
    assert expected != row["overdue"] and f"{expected} د.أ" in sent[0]


def test_payment_cannot_exceed_debt(ledger):
    from datetime import date
    from daftarji.ingest.statements import Transaction
    shop = "yasmine"
    debt = ledger.open_debts(shop)[0]
    ledger.store_transfers(shop, [Transaction("T1", date(2026, 11, 30), debt.remaining_fils + 5000, "X", "", "", "", 0)])
    aid = ledger.propose(shop, "apply_payment", {"ref": "T1", "customer_id": debt.customer_id,
                                                 "allocations": [[debt.id, debt.remaining_fils + 5000]]}, "t")
    assert not ledger.decide(aid, True)["ok"]


# ---------------------------------------------------------------- the agent (offline planner)
def test_agent_dialect_debt_waits_for_approval(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    ag = Agent(ledger, ch, use_llm=False)
    shop = "yasmine"
    name = next(c["ledger_name"] for c in ledger.customers(shop).values() if not c["ledger_name"].startswith(("أبو", "أم")))
    ag.handle_text(shop, f"سجّل على {name} عشرة ونص")
    pending = ledger.pending(shop)
    assert len(pending) == 1 and pending[0]["kind"] == "add_debt"
    assert pending[0]["payload"]["amount_fils"] == 10500
    card = [m for m in ch.messages[shop] if m.get("buttons")][-1]
    assert len(card["buttons"]) <= 3


def test_agent_closes_month_with_plan_and_cards(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    ag = Agent(ledger, ch, use_llm=False)
    ag.handle_text("sanabel", "سكّرلي حساب تشرين")
    texts = [m["text"] for m in ch.messages["sanabel"]]
    assert texts[0].startswith("🧭 خطتي")
    assert any("فجوة" in t for t in texts)
    assert ledger.pending("sanabel")                     # proposals exist ...
    assert not ledger.db.execute("SELECT 1 FROM payments WHERE source='cliq'").fetchone()  # ... nothing applied


def test_deepseek_planner_loop_with_fake_api(ledger, monkeypatch):
    """The LLM path: the model asks for tools, we run them, it answers. (Fake API, no network.)"""
    import types
    import openai
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel

    def tool_call(i, name, args):
        tc = types.SimpleNamespace(id=f"call_{i}", type="function",
                                   function=types.SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)))
        tc.model_dump = lambda: {"id": tc.id, "type": "function",
                                 "function": {"name": name, "arguments": tc.function.arguments}}
        return tc

    script = [
        [tool_call(1, "close_month", {"month": "2026-11"}), tool_call(2, "propose_reminders", {"days": 30})],
        "سكّرت حساب تشرين، والبطاقات فوق بانتظار موافقتك.",
    ]
    seen_messages = []

    class FakeClient:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

        def create(self, model, messages, tools, tool_choice):
            seen_messages.append(list(messages))
            step = script[len(seen_messages) - 1]
            msg = types.SimpleNamespace(content=step if isinstance(step, str) else "",
                                        tool_calls=None if isinstance(step, str) else step)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    ch = MemoryChannel()
    Agent(ledger, ch, use_llm=True).handle_text("qalam", "سكّرلي حساب تشرين وذكّر المتأخرين")
    texts = [m["text"] for m in ch.messages["qalam"]]
    assert texts[-1].startswith("سكّرت حساب تشرين")
    assert any(t.startswith("🧭 خطتي") for t in texts)
    kinds = {a["kind"] for a in ledger.pending("qalam")}
    assert kinds == {"apply_payment", "send_reminder"}
    tool_msgs = [m for m in seen_messages[-1] if m["role"] == "tool"]
    assert len(tool_msgs) == 2


def test_model_repeating_a_step_does_not_run_it_twice(ledger, monkeypatch):
    """Seen with real DeepSeek: it asked to close the same month twice and a second batch of cards appeared."""
    import types
    import openai
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel

    def call(i):
        tc = types.SimpleNamespace(id=f"c{i}", type="function",
                                   function=types.SimpleNamespace(name="close_month", arguments='{"month": "2026-11"}'))
        tc.model_dump = lambda: {"id": tc.id, "type": "function", "function": {"name": "close_month",
                                                                                "arguments": tc.function.arguments}}
        return tc

    script, n = [[call(1)], [call(2)], "تمام."], []

    class FakeClient:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

        def create(self, model, messages, tools, tool_choice):
            step = script[len(n)]
            n.append(1)
            msg = types.SimpleNamespace(content=step if isinstance(step, str) else "",
                                        tool_calls=None if isinstance(step, str) else step)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    ch = MemoryChannel()
    Agent(ledger, ch, use_llm=True).handle_text("qalam", "سكّرلي حساب الشهر الماضي")
    texts = [m["text"] for m in ch.messages["qalam"]]
    assert sum(t.startswith("📄 قرأت") for t in texts) == 1
    assert not any(t.startswith("↪") for t in texts)


# ---------------------------------------------------------------- WhatsApp Cloud API adapter (fake HTTP, no network)
def _wa(env_extra=None):
    import httpx
    from daftarji.channels.whatsapp import WhatsAppChannel, WhatsAppConfig
    env = {"WHATSAPP_TOKEN": "t", "WHATSAPP_PHONE_NUMBER_ID": "123", "WHATSAPP_OWNER_PHONES": "yasmine=+962 79 000 0001",
           **(env_extra or {})}
    sent = []

    def handler(request: httpx.Request):
        sent.append(request)
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "media-1"})
        return httpx.Response(200, json={"messages": [{"id": "wamid.x"}]})

    return WhatsAppChannel(WhatsAppConfig(env), httpx.Client(transport=httpx.MockTransport(handler))), sent


def test_whatsapp_card_shape_and_limits():
    ch, sent = _wa()
    ch.send_card("yasmine", "نص", [("a:1:approve", "✅ اعتمد"), ("pick:x", "اسم طويل جدًا أكثر من عشرين حرف")])
    body = json.loads(sent[0].content)
    assert sent[0].url.path == "/v23.0/123/messages"
    assert sent[0].headers["Authorization"] == "Bearer t"
    assert body["to"] == "962790000001" and body["type"] == "interactive"
    titles = [b["reply"]["title"] for b in body["interactive"]["action"]["buttons"]]
    assert all(len(t) <= 20 for t in titles)
    long_ch, long_sent = _wa()
    long_ch.send_card("yasmine", "س" * 2000, [("b:1:approve", "✅ اعتمد الكل")])
    assert [json.loads(r.content)["type"] for r in long_sent] == ["text", "interactive"]  # long text split off


def test_whatsapp_customers_only_reach_the_test_phone():
    ch, sent = _wa()
    ch.send_to_customer("yasmine", {"ledger_name": "x", "phone": "0790012345"}, "مرحبا", ["x", "محل", "1.000", "01/11"])
    assert sent == []  # no test phone configured -> nothing goes out
    ch, sent = _wa({"WHATSAPP_TEST_CUSTOMER_PHONE": "962790000009"})
    ch.send_to_customer("yasmine", {"ledger_name": "x", "phone": "0790012345"}, "مرحبا", ["x", "محل", "1.000", "01/11"])
    body = json.loads(sent[0].content)
    assert body["to"] == "962790000009" and body["type"] == "template"
    assert [p["text"] for p in body["template"]["components"][0]["parameters"]] == ["x", "محل", "1.000", "01/11"]


def test_whatsapp_document_upload_then_send(tmp_path):
    ch, sent = _wa()
    f = tmp_path / "2026-11.pdf"
    f.write_bytes(b"%PDF-1.4")
    ch.send_document("yasmine", f, "تقرير")
    assert sent[0].url.path.endswith("/media")
    assert json.loads(sent[1].content)["document"]["id"] == "media-1"


def test_webhook_signature_and_parsing():
    import hashlib
    import hmac
    from daftarji.channels.whatsapp import WhatsAppConfig, parse_webhook, verify_signature
    body = json.dumps({"entry": [{"changes": [{"value": {"messages": [
        {"from": "962790000001", "id": "m1", "type": "text", "text": {"body": "سكّرلي حساب تشرين"}},
        {"from": "962790000001", "id": "m2", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"id": "a:5:approve", "title": "✅ اعتمد"}}},
    ]}}]}]}).encode()
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature("secret", body, sig)
    assert not verify_signature("secret", body, "sha256=bad")
    events = parse_webhook(json.loads(body))
    assert [(e["kind"], e["value"]) for e in events] == [("text", "سكّرلي حساب تشرين"), ("button", "a:5:approve")]
    cfg = WhatsAppConfig({"WHATSAPP_OWNER_PHONES": "yasmine=962790000001"})
    assert cfg.shop_for_phone("962790000001") == "yasmine"
    assert cfg.shop_for_phone("962799999999") is None  # strangers can't command the agent


# ---------------------------------------------------------------- monthly PDF report
def test_monthly_report_from_button(ledger):
    import pypdfium2
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    Agent(ledger, ch, use_llm=False).handle_button("qalam", "r:2026-10")
    msg = ch.messages["qalam"][-1]
    assert msg["file"] == "/reports/qalam/2026-10.pdf"
    pdf = pypdfium2.PdfDocument(str(DATA_DIR / "reports" / "qalam" / "2026-10.pdf"))
    assert len(pdf) >= 1 and "CliQ" in pdf[0].get_textpage().get_text_range()


# ---------------------------------------------------------------- statement upload (simulator 📎 / WhatsApp document)
def test_uploaded_statement_is_read_and_matched_but_nothing_applied(ledger, tmp_path, monkeypatch):
    import shutil
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    from daftarji.ingest import uploads
    monkeypatch.setattr(uploads, "DATA_DIR", tmp_path)
    ch = MemoryChannel()
    ag = Agent(ledger, ch, use_llm=False)
    src = DATA_DIR / "shops" / "yasmine" / "statements" / "2026-11.csv"
    path = uploads.save_upload("yasmine", "كشف تشرين.csv", src.read_bytes())
    assert path.parent == tmp_path / "uploads" / "yasmine"
    assert uploads.display_name(path) == "كشف_تشرين.csv"
    ag.handle_upload("yasmine", path)
    texts = [m["text"] for m in ch.messages["yasmine"]]
    assert any("جديدة" in t for t in texts)
    pending = len(ledger.pending("yasmine"))
    assert pending and not ledger.db.execute("SELECT 1 FROM payments WHERE source='cliq'").fetchone()
    assert any(b["id"] == "r:2026-11" for m in ch.messages["yasmine"] for b in m.get("buttons", []))
    # the same statement sent again: nothing new, no duplicate proposals
    again = tmp_path / "again.csv"
    shutil.copy(src, again)
    n = len(ch.messages["yasmine"])
    ag.handle_upload("yasmine", again)
    assert any("كلها كانت عندي" in m["text"] for m in ch.messages["yasmine"][n:])
    assert len(ledger.pending("yasmine")) == pending


def test_upload_refuses_wrong_files(ledger, tmp_path, monkeypatch):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    from daftarji.ingest import uploads
    monkeypatch.setattr(uploads, "DATA_DIR", tmp_path)
    assert uploads.clean_name("../../etc/passwd.csv") == "passwd.csv"
    assert uploads.clean_name("statement", "application/pdf") == "statement.pdf"  # WhatsApp may drop the extension
    with pytest.raises(uploads.UploadError):
        uploads.save_upload("yasmine", "run.sh", b"echo hi")
    with pytest.raises(uploads.UploadError):
        uploads.save_upload("yasmine", "big.csv", b"x" * (uploads.MAX_BYTES + 1))
    ch = MemoryChannel()
    junk = uploads.save_upload("yasmine", "notes.csv", "اسم,ملاحظة\nأحمد,مرحبا\n".encode())
    before = ledger.db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0]
    Agent(ledger, ch, use_llm=False).handle_upload("yasmine", junk)
    assert "ما قدرت أقرأ" in ch.messages["yasmine"][-1]["text"]
    assert ledger.db.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == before


def test_statement_without_reference_column_is_not_counted_twice(tmp_path):
    from daftarji.ingest.statements import ingest
    rows = "Date,Description,Amount\n01/11/2026,CliQ Inward Transfer - A B - Alias: AB1,5.000\n" * 2
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text(rows), b.write_text(rows)
    txs_a, _ = ingest([a])
    txs_b, _ = ingest([b])
    assert len(txs_a) == 2 and len({t.ref for t in txs_a}) == 2          # two real identical transfers stay two
    assert {t.ref for t in txs_a} == {t.ref for t in txs_b}               # same rows -> same refs, whatever the file name


def test_whatsapp_document_is_parsed_and_downloaded_only_from_meta():
    import httpx
    from daftarji.channels.whatsapp import WhatsAppChannel, WhatsAppConfig, parse_webhook
    events = parse_webhook({"entry": [{"changes": [{"value": {"messages": [
        {"from": "962790000001", "id": "m3", "type": "document",
         "document": {"id": "MEDIA9", "filename": "statement.pdf", "mime_type": "application/pdf"}}]}}]}]})
    assert events == [{"from": "962790000001", "kind": "document", "value": "MEDIA9", "filename": "statement.pdf",
                       "mime": "application/pdf", "id": "m3"}]
    cfg = WhatsAppConfig({"WHATSAPP_TOKEN": "t", "WHATSAPP_PHONE_NUMBER_ID": "123", "WHATSAPP_OWNER_PHONES": "yasmine=1"})
    for url, ok in [("https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=9", True),
                    ("https://evil.example.com/steal", False)]:
        hits = []

        def handler(request, url=url):
            hits.append(str(request.url))
            if request.url.path.endswith("/MEDIA9"):
                return httpx.Response(200, json={"url": url, "mime_type": "application/pdf", "file_size": 8})
            return httpx.Response(200, content=b"%PDF-1.4")

        ch = WhatsAppChannel(cfg, httpx.Client(transport=httpx.MockTransport(handler)))
        if ok:
            assert ch.download_media("MEDIA9") == (b"%PDF-1.4", "application/pdf")
        else:
            with pytest.raises(ValueError):
                ch.download_media("MEDIA9")
            assert not any("evil" in h for h in hits)  # the token was never sent there


def test_same_bank_reference_in_two_shops_is_kept_for_both(tmp_path):
    import sqlite3
    from datetime import date
    from daftarji.ingest.statements import Transaction
    from daftarji.ledger.store import Ledger
    # an old database keyed transfers by ref alone; opening it migrates the key to (shop, ref)
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("CREATE TABLE transfers(ref TEXT PRIMARY KEY, shop_id TEXT, date TEXT, amount_fils INTEGER, "
                "sender TEXT, alias TEXT, description TEXT, status TEXT DEFAULT 'new')")
    old.execute("INSERT INTO transfers VALUES('FT1','qalam','2026-11-01',5000,'A','a','d','matched')")
    old.commit(), old.close()
    L = Ledger(tmp_path / "old.db")
    t = Transaction("FT1", date(2026, 11, 2), 7000, "B", "b", "d", "x.csv", 2)
    assert L.store_transfers("yasmine", [t]) == 1                       # not swallowed by qalam's FT1
    rows = {(r["shop_id"], r["status"]) for r in L.db.execute("SELECT * FROM transfers WHERE ref='FT1'")}
    assert rows == {("qalam", "matched"), ("yasmine", "new")}


# ---------------------------------------------------------------- found while testing real DeepSeek
def test_model_markdown_becomes_whatsapp_text():
    from daftarji.agent.agent import _num, whatsapp_text
    md = "## النتيجة\n**أطول زباين**:\n| الزبون | المبلغ |\n|---|---|\n| سارة | 8.700 |\n- بند"
    out = whatsapp_text(md)
    assert "|" not in out and "**" not in out and "#" not in out
    assert "*أطول زباين*" in out and "• سارة — 8.700" in out and "• بند" in out
    assert _num(0) == "①" and _num(11) == "12."   # long plans no longer crash


def test_kunya_needs_the_same_child_name(ledger):
    from daftarji.agent.tools import Tools
    from daftarji.channels.base import MemoryChannel
    tools = Tools(ledger, MemoryChannel())
    for c, _ in tools.find_customers("qalam", "أبو خالد"):
        assert "خالد" in c["ledger_name"]       # never «أبو محمود …» just because both start with «أبو»


def test_how_many_transfers_last_week_offline(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    ag = Agent(ledger, ch, use_llm=False)
    ag.handle_text("yasmine", "سكّرلي حساب تشرين")
    ag.handle_text("yasmine", "كم حوالة كليك وصلتني الأسبوع الماضي؟")
    assert "حوالة CliQ" in ch.messages["yasmine"][-1]["text"]


# ---------------------------------------------------------------- Google Sheets mirror (fake Google, real JWT signing)
def _fake_google(fail_writes=False):
    import httpx
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from daftarji.channels.sheets import SheetsClient, SheetsConfig
    pkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = pkey.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()
    key = {"client_email": "daftarji@test.iam.gserviceaccount.com", "private_key": pem,
           "token_uri": "https://oauth2.googleapis.com/token"}
    calls, tabs = [], {"Sheet1"}

    def handler(req: httpx.Request):
        calls.append(req)
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer tok"
        if fail_writes and req.method in ("POST", "PUT"):
            return httpx.Response(503, json={"error": "unavailable"})
        if req.method == "GET":
            return httpx.Response(200, json={"sheets": [{"properties": {"title": t}} for t in tabs]})
        if req.url.path.endswith(":batchUpdate"):
            tabs.add(json.loads(req.content)["requests"][0]["addSheet"]["properties"]["title"])
        return httpx.Response(200, json={})

    cfg = SheetsConfig({"GOOGLE_SHEET_ID": "SHEET123"})
    return SheetsClient(cfg, httpx.Client(transport=httpx.MockTransport(handler)), key), calls, pkey


def test_sheets_login_is_a_real_signed_jwt():
    import base64
    from urllib.parse import parse_qs
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    client, calls, pkey = _fake_google()
    client.append("السجل", [["x"]])
    form = parse_qs(calls[0].content.decode())
    header, claims, sig = form["assertion"][0].split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    pkey.public_key().verify(pad(sig), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    c = json.loads(pad(claims))
    assert c["scope"].endswith("/spreadsheets") and c["iss"].startswith("daftarji@")
    assert "/v4/spreadsheets/SHEET123/values/" in str(calls[1].url)


def test_approved_batch_lands_in_the_sheet_in_few_calls(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    from daftarji.channels.sheets import SheetsMirror
    client, calls, _ = _fake_google()
    ch = MemoryChannel()
    ag = Agent(ledger, ch, use_llm=False)
    ag.attach_sheets(SheetsMirror(ledger, client))
    cids = list(ledger.customers("yasmine"))[:35]
    ids = [ledger.propose("yasmine", "add_debt", {"customer_id": c, "amount_fils": 1250, "note": "خبز", "date": "2026-12-01"},
                          "دين") for c in cids]
    ag.after_step("yasmine")
    assert not [c for c in calls if c.method in ("POST", "PUT")]       # proposals alone write nothing
    ag.handle_button("yasmine", f"b:{ledger.create_batch('yasmine', ids)}:approve")
    ag.after_step("yasmine")
    appended = [json.loads(c.content)["values"] for c in calls if ":append" in str(c.url)]
    assert len(appended) == 1 and len(appended[0]) == 35               # one call for the whole batch
    assert all(r[2] == "دين جديد" and r[4] == "1.250" for r in appended[0])
    before = len(calls)                                                 # first time also logs in and makes the tabs
    more = [ledger.propose("yasmine", "add_debt", {"customer_id": c, "amount_fils": 500, "date": "2026-12-01"}, "دين")
            for c in cids]
    ag.handle_button("yasmine", f"b:{ledger.create_batch('yasmine', more)}:approve")
    ag.after_step("yasmine")
    assert len(calls) - before == 3            # append journal + clear/write balances: far under Google's quota
    assert "📊 سجّلت" in ch.messages["yasmine"][-1]["text"] and "SHEET123" in ch.messages["yasmine"][-1]["text"]


def test_google_outage_never_blocks_an_approval(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    from daftarji.channels.sheets import SheetsMirror
    client, _, _ = _fake_google(fail_writes=True)
    ch = MemoryChannel()
    ag = Agent(ledger, ch, use_llm=False)
    mirror = SheetsMirror(ledger, client)
    ag.attach_sheets(mirror)
    ag.handle_text("sanabel", "سجّل على أبو أنس العزام ليرتين وبريزة")
    aid = ledger.pending("sanabel")[0]["id"]
    ag.handle_button("sanabel", f"a:{aid}:approve")
    ag.after_step("sanabel")
    assert ledger.action(aid)["status"] == "executed"                 # the ledger changed anyway
    assert "ما قدرت أكتب على جوجل شيت" in ch.messages["sanabel"][-1]["text"]
    assert len(mirror.journal) == 1                                     # kept for the next try


# ---------------------------------------------------------------- names, memory, fast start
def _agent(ledger, use_llm=False):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    return Agent(ledger, ch, use_llm=use_llm), ch


def test_new_name_never_lands_on_a_look_alike(ledger):
    """«رامي التل» was silently proposed on «أبو رامي الشرع»."""
    agent, ch = _agent(ledger)
    agent.handle_text("yasmine", "سجّل على رامي التل ثلاث ليرات")
    assert ledger.pending("yasmine") == []
    card = ch.messages["yasmine"][-1]
    assert [b["label"] for b in card["buttons"]][-1] == "➕ زبون جديد"
    agent.handle_button("yasmine", card["buttons"][-1]["id"])
    [a] = ledger.pending("yasmine")
    assert a["payload"]["new_customer_name"] == "رامي التل" and a["payload"]["amount_fils"] == 3000
    ledger.decide(a["id"], True)
    assert agent.tools.resolve_customer("yasmine", "رامي التل")["customer"]["ledger_name"] == "رامي التل"


def test_picking_the_similar_customer_uses_that_customer(ledger):
    agent, ch = _agent(ledger)
    agent.handle_text("yasmine", "سجّل على رامي التل ثلاث ليرات")
    first = ch.messages["yasmine"][-1]["buttons"][0]
    agent.handle_button("yasmine", first["id"])
    [a] = ledger.pending("yasmine")
    assert a["payload"]["customer_id"] == first["id"].split(":")[2]
    agent.handle_button("yasmine", first["id"])          # an old card does nothing the second time
    assert len(ledger.pending("yasmine")) == 1


def test_every_ledger_name_still_finds_its_customer(ledger):
    agent, _ = _agent(ledger)
    for shop in SHOPS:
        for c in ledger.customers(shop).values():
            r = agent.tools.resolve_customer(shop, c["ledger_name"])
            found = [r["customer"]] if "customer" in r else r["ambiguous"]
            assert c["ledger_name"] in [x["ledger_name"] for x in found]


def test_no_reminders_left_gets_an_answer(ledger):
    agent, ch = _agent(ledger)
    agent.tools.propose_reminders("yasmine", limit=500)
    agent.handle_text("yasmine", "جهّز تذكيرات للي صارلهم أكثر من شهر")
    assert ch.messages["yasmine"][-1]["text"].startswith("ما في تذكيرات جديدة")


def test_agent_can_withdraw_only_its_own_waiting_cards(ledger):
    agent, ch = _agent(ledger)
    aid = agent.tools.propose_add_debt("yasmine", "سامي الخوالدة", "خمس ليرات")["action_id"]
    assert not agent.tools.withdraw_proposal("qalam", aid)["ok"]      # another shop's
    assert agent.tools.withdraw_proposal("yasmine", aid)["ok"]
    assert ledger.pending("yasmine") == [] and ch.messages["yasmine"][-1]["answered"]
    done = agent.tools.propose_add_debt("yasmine", "سامي الخوالدة", "خمس ليرات")["action_id"]
    ledger.decide(done, True)
    assert not agent.tools.withdraw_proposal("yasmine", done)["ok"]   # approved: only the owner can undo


def test_model_sees_the_earlier_messages_of_the_same_shop_only(ledger, monkeypatch):
    import types
    import openai
    seen = []

    class FakeClient:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

        def create(self, model, messages, tools, tool_choice):
            seen.append(list(messages))
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content="أبو محمد أكثر واحد.", tool_calls=None))])

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    agent, _ = _agent(ledger, use_llm=True)
    agent.handle_text("yasmine", "مين أكثر واحد عليه دين؟")
    agent.handle_text("yasmine", "ابعتله تذكير")
    agent.handle_text("qalam", "مرحبا")
    assert [m["content"] for m in seen[1][1:]] == ["مين أكثر واحد عليه دين؟", "أبو محمد أكثر واحد.", "ابعتله تذكير"]
    assert len(seen[2]) == 2
    ledger.reset_from_seeds()
    assert ledger.recent_chat("yasmine", 10) == []


def test_prepared_demo_copy_is_up_to_date():
    """If this fails, run: python -m daftarji.cli build-demo"""
    import gzip
    from daftarji.cli import PREPARED, _fingerprint
    assert json.loads(gzip.decompress(PREPARED.read_bytes()))["fingerprint"] == _fingerprint()


def test_unread_statement_is_not_reported_as_no_payment(ledger):
    """The customer had paid, but the month's statement was still unread and the answer was «ما حوّل»."""
    agent, ch = _agent(ledger)
    agent.handle_text("yasmine", "هل حوّل سامي الخوالدة؟")
    assert ch.messages["yasmine"][-1]["text"].startswith("ما بقدر أأكدلك")
    agent.tools.close_month("yasmine", "2026-11")
    assert "warning" not in agent.tools.check_transfers_from("yasmine", "سامي الخوالدة", days=30)


# ---------------------------------------------------------------- cash payments
def _someone_who_owes(ledger, shop="yasmine"):
    from daftarji.agent.tools import Tools
    from daftarji.channels.base import MemoryChannel
    customers = ledger.customers(shop)
    row = Tools(ledger, MemoryChannel()).list_overdue(shop)["customers"][0]
    return row["customer_id"], customers[row["customer_id"]]["ledger_name"]


def test_cash_payment_waits_for_approval_and_can_be_undone(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    agent = Agent(ledger, ch, use_llm=False)
    cid, name = _someone_who_owes(ledger)
    owed, _ = ledger.balance("yasmine", cid)
    agent.handle_text("yasmine", f"{name} دفع ليرتين وبريزة كاش")
    action = ledger.pending("yasmine")[0]
    assert action["kind"] == "cash_payment" and action["payload"] == {"customer_id": cid, "amount_fils": 2100}
    assert ledger.balance("yasmine", cid)[0] == owed  # nothing before the tap
    agent.handle_button("yasmine", f"a:{action['id']}:approve")
    assert ledger.balance("yasmine", cid)[0] == owed - 2100
    agent.handle_button("yasmine", f"u:{action['id']}")
    assert ledger.balance("yasmine", cid)[0] == owed


def test_cash_payment_never_exceeds_the_debt(ledger):
    from daftarji.agent.tools import Tools
    from daftarji.channels.base import MemoryChannel
    tools = Tools(ledger, MemoryChannel())
    cid, name = _someone_who_owes(ledger)
    owed, _ = ledger.balance("yasmine", cid)
    assert not tools.propose_cash_payment("yasmine", name, "999999")["ok"]
    assert not ledger.pending("yasmine")
    everything = tools.propose_cash_payment("yasmine", name, "دفع كل اللي عليه")
    second = tools.propose_cash_payment("yasmine", name, "ليرة")
    assert ledger.decide(everything["action_id"], True)["ok"]
    assert ledger.balance("yasmine", cid)[0] == 0
    assert not ledger.decide(second["action_id"], True)["ok"]  # nothing left to pay when it is approved


def test_a_debt_with_a_payment_cannot_be_undone_first(ledger):
    from daftarji.agent.tools import Tools
    from daftarji.channels.base import MemoryChannel
    tools = Tools(ledger, MemoryChannel())
    debt = tools.propose_add_debt("yasmine", "زبون تجربة جديد", "خمس ليرات", new_customer=True)
    assert ledger.decide(debt["action_id"], True)["ok"]
    cash = tools.propose_cash_payment("yasmine", "زبون تجربة جديد", "ليرتين")
    assert ledger.decide(cash["action_id"], True)["ok"]
    assert not ledger.undo(debt["action_id"])["ok"]
    assert ledger.undo(cash["action_id"])["ok"] and ledger.undo(debt["action_id"])["ok"]


# ---------------------------------------------------------------- «قديش بعت»
def test_sales_answer_never_claims_to_know_total_sales(ledger):
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    ch = MemoryChannel()
    Agent(ledger, ch, use_llm=False).handle_text("yasmine", "قديش بعت بتشرين؟")
    answer = ch.since("yasmine")[-1]["text"]
    assert "ما بعرف مبيعاتك كلها" in answer
    assert "ناقص" in answer  # November's statement has not been read yet
    assert not ledger.pending("yasmine")


# ---------------------------------------------------------------- a private copy per visitor
@pytest.fixture
def site(ledger, tmp_path, monkeypatch):
    """The web app, offline, with its visitor copies in a temporary folder."""
    from fastapi.testclient import TestClient

    from daftarji import cli, config
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "")
    from daftarji import app as web
    from daftarji.visitors import Visitors

    clean = tmp_path / "clean.db"
    ledger.db.execute("VACUUM INTO ?", (str(clean),))
    monkeypatch.setattr(cli, "snapshot_path", lambda: clean)
    monkeypatch.setattr(web, "PER_VISITOR", True)
    monkeypatch.setattr(web, "sheets_client", None)
    monkeypatch.setattr(web, "visitors", Visitors(tmp_path / "visitors", web._new_copy))

    def visitor():
        client = TestClient(web.app)
        client.get("/")
        return client
    return visitor


def test_each_visitor_has_a_private_copy(site):
    one, two = site(), site()
    assert one.cookies["daftarji_demo"] != two.cookies["daftarji_demo"]
    before = two.get("/api/summary?shop=yasmine").json()
    one.post("/api/send", json={"shop": "yasmine", "text": "سجّل على زبون تجربة جديد ليرتين"})
    card = one.get("/api/messages?shop=yasmine").json()[-1]
    one.post("/api/button", json={"shop": "yasmine", "payload": card["buttons"][0]["id"]})
    mine = one.get("/api/summary?shop=yasmine").json()
    assert mine["outstanding"] != before["outstanding"]
    assert two.get("/api/summary?shop=yasmine").json() == before
    assert two.get("/api/messages?shop=yasmine").json() == []

    two.post("/api/send", json={"shop": "yasmine", "text": "مين لسّا عليه؟"})
    two.post("/api/reset")
    assert one.get("/api/summary?shop=yasmine").json() == mine  # their reset leaves mine alone


def test_reset_tells_the_page_to_start_over(site):
    one = site()
    first = one.get("/api/messages?shop=yasmine").headers["X-Demo-Epoch"]
    one.post("/api/reset")
    assert one.get("/api/messages?shop=yasmine").headers["X-Demo-Epoch"] != first


def test_reports_stay_in_the_visitors_own_folder(site):
    one, two = site(), site()
    one.post("/api/send", json={"shop": "yasmine", "text": "ابعتلي تقرير تشرين"})
    url = next(m["file"] for m in one.get("/api/messages?shop=yasmine").json() if m.get("file"))
    assert one.get(url).status_code == 200
    assert two.get(url).status_code == 404


def test_a_made_up_cookie_cannot_name_a_folder(site):
    one = site()
    one.cookies.clear()
    one.cookies.set("daftarji_demo", "../../../etc")
    assert one.get("/api/summary?shop=yasmine").status_code == 200  # falls back to the shared notebook


def test_old_copies_are_dropped_when_there_are_too_many(tmp_path):
    from daftarji.channels.base import MemoryChannel
    from daftarji.ledger.store import Ledger
    from daftarji.visitors import Visitors, Workspace

    def create(folder):
        return Workspace(Ledger(folder / "ledger.db"), MemoryChannel(), None, None, folder)

    visitors = Visitors(tmp_path / "v", create, max_copies=2)
    for i in range(3):
        visitors.get(str(i) * 20)
    assert len(visitors.active()) == 2 and not (tmp_path / "v" / ("0" * 20)).exists()


def test_model_call_cap_is_shared_by_all_copies(ledger, monkeypatch):
    from daftarji import config
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel
    monkeypatch.setattr(config, "LLM_PER_HOUR", 1)
    monkeypatch.setattr(Agent, "_llm_calls", [])
    one = Agent(ledger, MemoryChannel(), use_llm=True)
    two = Agent(ledger, MemoryChannel(), use_llm=True)
    assert one._llm_budget_left() and not two._llm_budget_left()


def test_model_is_told_which_statements_are_read(ledger, monkeypatch):
    """Seen on the live site: after a long chat the model said November was never read, right after matching it.
    The state now comes from the ledger on every request, not from the chat history."""
    import types
    import openai
    from daftarji.agent.agent import Agent
    from daftarji.channels.base import MemoryChannel

    prompts = []

    class FakeClient:
        def __init__(self, **kw):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

        def create(self, model, messages, tools, tool_choice):
            prompts.append(messages[0]["content"])
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content="تمام.", tool_calls=None))])

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    ag = Agent(ledger, MemoryChannel(), use_llm=True)
    assert "2026-11" not in ag.tools.state("qalam")
    ag.tools.close_month("qalam", "2026-11")
    ag.handle_text("qalam", "شكرًا")
    state = ag.tools.state("qalam")
    assert "2026-11" in state and f"ناطرة موافقته: {len(ledger.pending('qalam'))}" in state
    assert state in prompts[-1]
