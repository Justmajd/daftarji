"""Synthetic data generator (100% fictional — the finance track forbids real data).

Creates 3 fictional shops x 6 months (Jun–Nov 2026):
  data/shops/<shop>/statements/2026-MM.<csv|xlsx|pdf>   bank statement exports, deliberately messy
  data/shops/<shop>/ledger_seed.json                    the owner's notebook: customers, debts, cash payments
  data/shops/<shop>/ground_truth.json                   the right answer for every transfer (for evaluation only)

Run:  python -m daftarji.data_gen.generate
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
from fpdf import FPDF

from daftarji.config import DATA_DIR
from daftarji.money import fmt
from daftarji.names import FAMILIES, FEMALE_FIRST, MALE_FIRST

MONTHS = [(2026, m) for m in range(6, 12)]
START, END = date(2026, 6, 1), date(2026, 11, 30)
SHOPS = [
    {"id": "yasmine", "name_ar": "بقالة الياسمين", "format": "csv", "customers": 130},
    {"id": "sanabel", "name_ar": "ميني ماركت السنابل", "format": "xlsx", "customers": 120},
    {"id": "qalam", "name_ar": "مكتبة القلم", "format": "pdf", "customers": 100},
]
NOTES = ["أغراض", "خبز وحليب", "خضرة", "دخان", "معلبات", "منظفات", "قرطاسية", "غاز", "سكر ورز", "حاجات البيت"]
SUPPLIERS = ["AL-NAJAH TRADING CO", "JORDAN DAIRY SUPPLY", "IRBID WHOLESALE FOODS", "AL-AMAL DISTRIBUTION",
             "NORTH BAKERY SUPPLY"]
ARABIC_INDIC = str.maketrans("0123456789.", "٠١٢٣٤٥٦٧٨٩٫")


@dataclass
class Payer:
    spellings: list[str]
    alias: str

    def name(self, rng: random.Random) -> str:
        return self.spellings[0] if rng.random() < 0.85 else rng.choice(self.spellings)


@dataclass
class Customer:
    id: str
    ledger_name: str
    phone: str
    payers: list[Payer] = field(default_factory=list)


def _latin_name(rng, first_lat, family_lat, father_lat=None) -> list[str]:
    """All spellings a bank might print for one person; first entry is their usual one."""
    fam_main = family_lat[0]
    mid = f" {father_lat[0]}" if father_lat else ""
    out = [f"{first_lat[0]}{mid} {fam_main}"]
    for f in first_lat[1:]:
        out.append(f"{f}{mid} {fam_main}")
    for fam in family_lat[1:]:
        out.append(f"{first_lat[0]}{mid} {fam}")
    return out


def _alias(rng, first_lat, family_lat) -> str:
    core = family_lat[0].replace("AL-", "").replace("AL ", "").replace(" ", "")
    if core.startswith("AL") and len(core) > 5:
        core = core[2:]
    return f"{first_lat[0][0]}{core}{rng.randint(10, 99)}"


def make_customers(rng: random.Random, shop_id: str, n: int) -> list[Customer]:
    customers, used = [], set()
    for i in range(n):
        kind = rng.random()
        fam_ar, fam_lat = rng.choice(FAMILIES)
        father = rng.choice(MALE_FIRST)
        if kind < 0.45:  # "محمد الزعبي"
            first_ar, first_lat = rng.choice(MALE_FIRST if rng.random() < 0.8 else FEMALE_FIRST)
            ledger = f"{first_ar} {fam_ar}"
            payers = [Payer(_latin_name(rng, first_lat, fam_lat, father[1] if rng.random() < 0.5 else None),
                            _alias(rng, first_lat, fam_lat))]
        elif kind < 0.85:  # "أبو أحمد الزعبي" — father or son pays
            child_ar, child_lat = rng.choice(MALE_FIRST)
            own_ar, own_lat = rng.choice(MALE_FIRST)
            ledger = f"أبو {child_ar} {fam_ar}"
            payers = [Payer(_latin_name(rng, own_lat, fam_lat), _alias(rng, own_lat, fam_lat))]
            if rng.random() < 0.6:
                payers.append(Payer(_latin_name(rng, child_lat, fam_lat, own_lat), _alias(rng, child_lat, fam_lat)))
        else:  # "أم خالد" — no family name in the notebook
            child_ar, _ = rng.choice(MALE_FIRST)
            own_ar, own_lat = rng.choice(FEMALE_FIRST)
            ledger = f"أم {child_ar}"
            payers = [Payer(_latin_name(rng, own_lat, fam_lat), _alias(rng, own_lat, fam_lat))]
        if ledger in used:
            ledger = f"{ledger} {rng.choice(['الكبير', 'الصغير', 'الثاني', 'الجار'])}"
        used.add(ledger)
        phone = f"07000{rng.randint(10000, 99999)}"  # clearly fake: 070 is not a Jordanian mobile prefix
        customers.append(Customer(f"{shop_id}-c{i + 1:03d}", ledger, phone, payers))
    return customers


def _rand_dt(rng, d: date) -> datetime:
    return datetime(d.year, d.month, d.day, rng.randint(8, 22), rng.randint(0, 59), rng.randint(0, 59))


def _amount(rng, lo=0.5, hi=35.0) -> int:
    if rng.random() < 0.25:
        return rng.randint(int(lo) + 1, int(hi)) * 1000
    return max(250, round(rng.uniform(lo, hi) * 20) * 50)


def generate_shop(shop: dict, seed: int) -> dict:
    rng = random.Random(seed)
    customers = make_customers(rng, shop["id"], shop["customers"])
    active = rng.sample(customers, int(len(customers) * 0.7))
    debts, cash, transfers = [], [], []
    days = (END - START).days + 1

    # 1) debts written in the notebook
    for _ in range(95 * len(MONTHS)):
        c = rng.choice(active)
        d = START + timedelta(days=rng.randrange(days))
        debts.append({"id": None, "customer_id": c.id, "date": _rand_dt(rng, d), "amount_fils": _amount(rng),
                      "note": rng.choice(NOTES)})
    debts.sort(key=lambda x: x["date"])
    for i, d in enumerate(debts):
        d["id"] = f"{shop['id']}-d{i + 1:04d}"

    # 2) how each debt gets paid
    by_customer: dict[str, list[dict]] = {}
    for d in debts:
        by_customer.setdefault(d["customer_id"], []).append(d)
    cust_by_id = {c.id: c for c in customers}
    end_dt = datetime(END.year, END.month, END.day, 23, 59)

    def cliq(c: Customer, when: datetime, amount: int, allocations):
        payer = rng.choice(c.payers)
        transfers.append({"dt": when, "amount": amount, "sender": payer.name(rng), "alias": payer.alias,
                          "kind": "debt_payment", "customer_id": c.id, "allocations": allocations})

    for cid, ds in by_customer.items():
        c, i = cust_by_id[cid], 0
        while i < len(ds):
            d, r = ds[i], rng.random()
            pay_dt = d["date"] + timedelta(days=rng.randint(1, 25), hours=rng.randint(0, 10))
            if pay_dt > end_dt or r >= 0.90:  # stays open
                i += 1
                continue
            if r < 0.55:
                cliq(c, pay_dt, d["amount_fils"], [[d["id"], d["amount_fils"]]])
            elif r < 0.65 and i + 1 < len(ds) and (ds[i + 1]["date"] - d["date"]).days <= 20:
                d2 = ds[i + 1]
                when = d2["date"] + timedelta(days=rng.randint(1, 12))
                if when <= end_dt:
                    cliq(c, when, d["amount_fils"] + d2["amount_fils"],
                         [[d["id"], d["amount_fils"]], [d2["id"], d2["amount_fils"]]])
                    i += 2
                    continue
            elif r < 0.75 and d["amount_fils"] >= 3000:
                part = max(500, int(d["amount_fils"] * rng.uniform(0.3, 0.8)) // 500 * 500)
                cliq(c, pay_dt, part, [[d["id"], part]])
                rest_dt = pay_dt + timedelta(days=rng.randint(3, 20))
                if rest_dt <= end_dt and rng.random() < 0.6:
                    cash.append({"debt_id": d["id"], "date": rest_dt, "amount_fils": d["amount_fils"] - part})
            else:
                cash.append({"debt_id": d["id"], "date": pay_dt, "amount_fils": d["amount_fils"]})
            i += 1

    # 3) counter sales paid by CliQ (not debts) and outgoing supplier payments
    strangers = make_customers(random.Random(seed + 99), "x", 150)
    for _ in range(210 * len(MONTHS)):
        who = rng.choice(customers if rng.random() < 0.5 else strangers)
        payer = rng.choice(who.payers)
        d = START + timedelta(days=rng.randrange(days))
        transfers.append({"dt": _rand_dt(rng, d), "amount": _amount(rng, 0.75, 25), "sender": payer.name(rng),
                          "alias": payer.alias, "kind": "sale", "customer_id": None, "allocations": []})
    for _ in range(12 * len(MONTHS)):
        d = START + timedelta(days=rng.randrange(days))
        transfers.append({"dt": _rand_dt(rng, d), "amount": -rng.randint(50, 400) * 1000,
                          "sender": rng.choice(SUPPLIERS), "alias": "", "kind": "outgoing",
                          "customer_id": None, "allocations": []})
    transfers.sort(key=lambda t: t["dt"])

    # 4) bank rows with running balance, refs, and the mess
    balance, rows, truth = 1_500_000, [], {}
    for n, t in enumerate(transfers, 1):
        balance += t["amount"]
        ref = f"FT{t['dt']:%y%j}{n:05d}"
        rows.append({**t, "ref": ref, "balance": balance})
    out_rows = []
    for row in rows:
        dropped = rng.random() < 0.03
        truth[row["ref"]] = {"kind": row["kind"], "customer_id": row["customer_id"],
                             "allocations": row["allocations"], "amount_fils": row["amount"],
                             "date": row["dt"].isoformat(), "alias": row["alias"], "dropped": dropped}
        if dropped:
            continue
        out_rows.append(row)
        if rng.random() < 0.01:
            out_rows.append(dict(row))  # exported twice
    return {"customers": customers, "debts": debts, "cash": cash, "rows": out_rows, "truth": truth}


# --- statement writers (one file per month, three different bank formats) -------------
def _desc_en(row) -> str:
    if row["kind"] == "outgoing":
        return f"CliQ Outward Transfer - {row['sender']}"
    return f"CliQ Inward Transfer - {row['sender']} - Alias: {row['alias']}"


def write_csv(rows, path: Path, rng):
    recs = []
    for r in rows:
        amt = fmt(abs(r["amount"])) + (" JOD" if rng.random() < 0.15 else "")
        recs.append({"Transaction Date": f"{r['dt']:%d/%m/%Y}", "Value Date": f"{r['dt']:%d/%m/%Y}",
                     "Description": _desc_en(r), "Debit": amt if r["amount"] < 0 else "",
                     "Credit": amt if r["amount"] > 0 else "", "Balance": fmt(r["balance"]), "Reference": r["ref"]})
    pd.DataFrame(recs).to_csv(path, index=False, encoding="utf-8-sig")


def write_xlsx(rows, path: Path, rng):
    recs = []
    for r in rows:
        arabic = rng.random() < 0.3

        def cell(f):
            return fmt(f).translate(ARABIC_INDIC) if arabic else round(f / 1000, 3)
        if r["kind"] == "outgoing":
            desc = f"حوالة كليك صادرة إلى {r['sender']}"
        else:
            desc = f"حوالة كليك واردة من {r['sender']} ({r['alias']})"
        recs.append({"التاريخ": f"{r['dt']:%Y-%m-%d}", "البيان": desc,
                     "مدين": cell(-r["amount"]) if r["amount"] < 0 else None,
                     "دائن": cell(r["amount"]) if r["amount"] > 0 else None,
                     "الرصيد": cell(r["balance"]), "رقم المرجع": r["ref"]})
    pd.DataFrame(recs).to_excel(path, index=False)


def write_pdf(rows, path: Path, shop_name_en: str):
    pdf = FPDF(orientation="L")
    pdf.set_auto_page_break(True, 12)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, f"Account Statement - {shop_name_en}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=8)
    with pdf.table(col_widths=(22, 150, 25, 28, 32), text_align=("LEFT", "LEFT", "RIGHT", "RIGHT", "LEFT")) as table:
        table.row(["Date", "Details", "Amount", "Balance", "Ref"])
        for r in rows:
            sign = "+" if r["amount"] > 0 else "-"
            table.row([f"{r['dt']:%d-%b-%Y}", _desc_en(r), f"{sign}{fmt(abs(r['amount']))}", fmt(r["balance"]), r["ref"]])
    pdf.output(str(path))


def main(seed: int = 2026):
    for k, shop in enumerate(SHOPS):
        data = generate_shop(shop, seed + k)
        base = DATA_DIR / "shops" / shop["id"]
        (base / "statements").mkdir(parents=True, exist_ok=True)
        rng = random.Random(seed + 500 + k)
        for y, m in MONTHS:
            month_rows = [r for r in data["rows"] if (r["dt"].year, r["dt"].month) == (y, m)]
            path = base / "statements" / f"{y}-{m:02d}.{shop['format']}"
            if shop["format"] == "csv":
                write_csv(month_rows, path, rng)
            elif shop["format"] == "xlsx":
                write_xlsx(month_rows, path, rng)
            else:
                write_pdf(month_rows, path, "AL-QALAM STATIONERY")
        seed_doc = {
            "shop": {k2: shop[k2] for k2 in ("id", "name_ar", "format")},
            "customers": [{"id": c.id, "ledger_name": c.ledger_name, "phone": c.phone} for c in data["customers"]],
            "debts": [{**d, "date": d["date"].isoformat()} for d in data["debts"]],
            "cash_payments": [{**p, "date": p["date"].isoformat()} for p in data["cash"]],
        }
        (base / "ledger_seed.json").write_text(json.dumps(seed_doc, ensure_ascii=False, indent=1), encoding="utf-8")
        (base / "ground_truth.json").write_text(json.dumps(data["truth"], ensure_ascii=False, indent=1), encoding="utf-8")
        t = data["truth"].values()
        print(f"{shop['id']:8} customers={len(data['customers'])} debts={len(data['debts'])} "
              f"cash={len(data['cash'])} transfers={len(data['truth'])} "
              f"debt_payments={sum(1 for x in t if x['kind'] == 'debt_payment')} "
              f"dropped={sum(1 for x in t if x['dropped'])}")


if __name__ == "__main__":
    main()
