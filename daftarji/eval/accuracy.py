"""Measure the matching engine against the ground truth, month by month.

The owner is simulated by the ground truth: after each transfer the notebook is updated
with the *true* answer (as a careful owner would) and the alias is remembered, so the
numbers show how good each suggestion is and how the agent learns over the months.

Run:  python -m daftarji.eval.accuracy
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime

from daftarji.config import DATA_DIR
from daftarji.ingest.statements import ingest
from daftarji.matching.engine import Debt, Matcher


def evaluate_shop(shop: str) -> dict:
    base = DATA_DIR / "shops" / shop
    seed = json.loads((base / "ledger_seed.json").read_text(encoding="utf-8"))
    truth = json.loads((base / "ground_truth.json").read_text(encoding="utf-8"))
    txs, _ = ingest(sorted((base / "statements").iterdir()))
    customers = {c["id"]: c["ledger_name"] for c in seed["customers"]}
    debts = {d["id"]: Debt(d["id"], d["customer_id"], datetime.fromisoformat(d["date"]).date(),
                           d["amount_fils"], d["amount_fils"]) for d in seed["debts"]}
    cash = sorted(seed["cash_payments"], key=lambda p: p["date"])
    matcher = Matcher(customers)
    stats: dict = defaultdict(Counter)
    ci = 0
    for t in sorted(txs, key=lambda x: x.date):
        if not t.incoming:
            continue
        while ci < len(cash) and datetime.fromisoformat(cash[ci]["date"]).date() <= t.date:
            debts[cash[ci]["debt_id"]].remaining_fils -= cash[ci]["amount_fils"]
            ci += 1
        truth_row = truth[t.ref]
        month = f"{t.date:%Y-%m}"
        s = matcher.suggest(t.ref, t.date, t.amount_fils, t.sender, t.alias, list(debts.values()))
        band = s.band if s else "none"
        is_payment = truth_row["kind"] == "debt_payment"
        right_customer = bool(s and is_payment and s.customer_id == truth_row["customer_id"])
        right_alloc = right_customer and sorted(map(tuple, truth_row["allocations"])) == sorted(s.allocations)
        for key in ("all", month):
            st = stats[key]
            st[f"{band}_total"] += 1
            st[f"{band}_customer_ok"] += right_customer
            st[f"{band}_alloc_ok"] += right_alloc
            st["payments"] += is_payment
            st["payments_found"] += right_customer and band in ("high", "medium")
        # the owner settles it correctly; the agent remembers the alias
        for debt_id, amount in truth_row["allocations"]:
            debts[debt_id].remaining_fils -= amount
        if is_payment:
            matcher.learn_alias(t.alias, truth_row["customer_id"])
    return stats


def pct(a, b):
    return f"{100 * a / b:5.1f}%" if b else "   — "


def main():
    for shop in ("yasmine", "sanabel", "qalam"):
        stats = evaluate_shop(shop)
        print(f"\n=== {shop} ===")
        print("month     high: n  precision | medium: n  precision | found payments")
        for key in sorted(k for k in stats if k != "all") + ["all"]:
            st = stats[key]
            print(f"{key:8}  {st['high_total']:6} {pct(st['high_customer_ok'], st['high_total'])}"
                  f"   | {st['medium_total']:8} {pct(st['medium_customer_ok'], st['medium_total'])}"
                  f"   | {pct(st['payments_found'], st['payments'])}")
        st = stats["all"]
        print(f"high exact-allocation precision: {pct(st['high_alloc_ok'], st['high_total'])}; "
              f"low/none shown as 'unknown': {st['low_total'] + st['none_total']}")


if __name__ == "__main__":
    main()
