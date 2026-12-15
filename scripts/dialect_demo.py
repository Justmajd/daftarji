"""Scripted conversation against the offline planner (no API key needed)."""
from daftarji.agent.agent import Agent
from daftarji.channels.base import MemoryChannel
from daftarji.ledger.store import Ledger

L = Ledger(); ch = MemoryChannel(); ag = Agent(L, ch, use_llm=False); shop = "yasmine"
n = 0


def dump():
    global n
    for m in ch.since(shop, n):
        b = " | ".join(x["label"] + "=" + x["id"] for x in m.get("buttons", []))
        print(f"[{m['who']}] {m['text'][:320]}" + (f"\n   BUTTONS: {b[:160]}" if b else ""))
    n = ch.messages[shop][-1]["id"] if ch.messages.get(shop) else n


def say(t):
    print("\n>>> OWNER:", t); ag.handle_text(shop, t); dump()


def press_last(i=0):
    last = [m for m in ch.messages[shop] if m.get("buttons")][-1]
    pid = last["buttons"][i]["id"]
    print("\n>>> PRESS:", last["buttons"][i]["label"]); ag.handle_button(shop, pid); dump()


say("مين لسّا عليه من الشهر الماضي؟")
say("سجّل على أبو سامي ليرتين وبريزة")
say("سجل على مريم الخوالدة عشرة ونص")
press_last(0)
say("قديش على مريم الخوالدة؟")
press_last(0)  # undo button from previous? (no: balance has none) -> presses last card's first button
say("هل حوّل محمود الخطيب؟")
say("ذكّر اللي صارلهم أكثر من شهرين")
press_last(0)
say("ذكّر اللي صارلهم أكثر من شهرين")
say("شو الأخبار")
