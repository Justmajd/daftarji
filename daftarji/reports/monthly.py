"""Monthly PDF report for the shop owner (Arabic, right-to-left).

Generating a report changes nothing in the ledger, so it needs no approval.
Run:  python -m daftarji.reports.monthly yasmine 2026-11
"""
from __future__ import annotations

import sys
from calendar import monthrange
from datetime import date
from pathlib import Path

from fpdf import FPDF
from fpdf.fonts import FontFace

from daftarji.config import DATA_DIR, OVERDUE_DAYS
from daftarji.ledger.store import Ledger
from daftarji.money import fmt

FONTS = Path(__file__).parent / "fonts"
MONTH_NAMES = {1: "كانون الثاني", 2: "شباط", 3: "آذار", 4: "نيسان", 5: "أيار", 6: "حزيران", 7: "تموز",
               8: "آب", 9: "أيلول", 10: "تشرين الأول", 11: "تشرين الثاني", 12: "كانون الأول"}
NAVY, TEAL, MUTED = (31, 58, 95), (15, 118, 110), (100, 110, 120)


def month_bounds(month: str) -> tuple[date, date]:
    y, m = map(int, month.split("-"))
    return date(y, m, 1), date(y, m, monthrange(y, m)[1])


def compute(L: Ledger, shop: str, month: str) -> dict:
    start, end = month_bounds(month)
    s, e = start.isoformat(), end.isoformat()
    q = lambda sql, *a: L.db.execute(sql, a).fetchone()  # noqa: E731
    incoming = q("SELECT COUNT(*) n, COALESCE(SUM(amount_fils),0) t FROM transfers WHERE shop_id=? AND amount_fils>0 "
                 "AND date BETWEEN ? AND ?", shop, s, e)
    by_status = {r["status"]: (r["n"], r["t"]) for r in L.db.execute(
        "SELECT status, COUNT(*) n, SUM(amount_fils) t FROM transfers WHERE shop_id=? AND amount_fils>0 "
        "AND date BETWEEN ? AND ? GROUP BY status", (shop, s, e))}
    pending_refs = {a["payload"]["ref"] for a in L.pending(shop) if a["kind"] == "apply_payment"}
    pending_in_month = q(f"SELECT COUNT(*) n FROM transfers WHERE shop_id=? AND date BETWEEN ? AND ? AND ref IN "
                         f"({','.join('?' * len(pending_refs)) or 'NULL'})", shop, s, e, *pending_refs)["n"]
    new_debts = q("SELECT COUNT(*) n, COALESCE(SUM(amount_fils),0) t FROM debts WHERE shop_id=? "
                  "AND date(date) BETWEEN ? AND ?", shop, s, e)
    collected = {r["source"]: r["t"] for r in L.db.execute(
        "SELECT source, SUM(amount_fils) t FROM payments WHERE shop_id=? AND date(date) BETWEEN ? AND ? "
        "GROUP BY source", (shop, s, e))}
    debts = L.debts_with_remaining(shop, as_of=end)
    paid_after = {r["debt_id"]: r["t"] for r in L.db.execute(  # payments after month end don't count yet
        "SELECT debt_id, SUM(amount_fils) t FROM payments WHERE shop_id=? AND date(date) > ? GROUP BY debt_id",
        (shop, e))}
    customers = L.customers(shop)
    outstanding, overdue = 0, {}
    for d in debts:
        rem = d.remaining_fils + paid_after.get(d.id, 0)
        if rem <= 0:
            continue
        outstanding += rem
        if (end - d.date).days > OVERDUE_DAYS:
            o = overdue.setdefault(d.customer_id, {"name": customers[d.customer_id]["ledger_name"], "fils": 0,
                                                   "oldest": d.date})
            o["fils"] += rem
            o["oldest"] = min(o["oldest"], d.date)
    top = sorted(overdue.values(), key=lambda o: -o["fils"])[:10]
    matched = [dict(r) for r in L.db.execute(
        "SELECT t.date, t.sender, t.amount_fils, c.ledger_name FROM transfers t "
        "JOIN payments p ON p.transfer_ref=t.ref AND p.shop_id=t.shop_id JOIN debts d ON d.id=p.debt_id JOIN customers c ON c.id=d.customer_id "
        "WHERE t.shop_id=? AND t.status='matched' AND t.date BETWEEN ? AND ? "
        "GROUP BY t.ref ORDER BY t.amount_fils DESC LIMIT 12", (shop, s, e))]
    approvals = q("SELECT COUNT(*) n FROM actions WHERE shop_id=? AND status='executed' AND decided_by='owner'", shop)["n"]
    return {
        "shop": L.shop(shop), "month": month, "start": start, "end": end,
        "incoming": (incoming["n"], incoming["t"]),
        "matched": by_status.get("matched", (0, 0)),
        "not_debt": (by_status.get("not_debt", (0, 0))[0] + by_status.get("reviewed", (0, 0))[0]),
        "unmatched": by_status.get("new", (0, 0))[0] - pending_in_month,
        "pending": pending_in_month,
        "new_debts": (new_debts["n"], new_debts["t"]),
        "collected_cliq": collected.get("cliq", 0) or 0, "collected_cash": collected.get("cash", 0) or 0,
        "outstanding": outstanding, "overdue_count": len(overdue),
        "overdue_total": sum(o["fils"] for o in overdue.values()), "top_overdue": top,
        "matched_list": matched, "approvals": approvals,
    }


class ReportPDF(FPDF):
    def footer(self):
        self.set_y(-12)
        self.set_font("naskh", size=8)
        self.set_text_color(*MUTED)
        self.cell(0, 6, f"دفترجي · تقرير آلي من بيانات مصطنعة · صفحة {self.page_no()}", align="C")


def render(r: dict, path: Path) -> Path:
    pdf = ReportPDF(format="A4")
    pdf.add_font("naskh", "", FONTS / "NotoNaskhArabic-Regular.ttf")
    pdf.add_font("naskh", "B", FONTS / "NotoNaskhArabic-Bold.ttf")
    pdf.add_font("latin", "", FONTS / "NotoSans-Regular.ttf")
    pdf.set_fallback_fonts(["latin"])
    pdf.set_text_shaping(use_shaping_engine=True)
    pdf.set_margins(14, 14, 14)
    pdf.add_page()
    y, m = map(int, r["month"].split("-"))

    pdf.set_font("naskh", "B", 20)
    pdf.set_text_color(*NAVY)
    pdf.cell(0, 12, f"تقرير شهر {MONTH_NAMES[m]} {y}", align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("naskh", "", 11)
    pdf.set_text_color(*MUTED)
    pdf.cell(0, 7, f"{r['shop']['name_ar']} · من {r['start']:%d/%m} إلى {r['end']:%d/%m/%Y}", align="R",
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(*NAVY)
    pdf.set_line_width(0.8)
    pdf.line(14, pdf.get_y() + 2, 196, pdf.get_y() + 2)
    pdf.ln(6)

    # KPI tiles (right to left)
    tiles = [
        ("المستحق على الزبائن", fmt(r["outstanding"]), f"نهاية الشهر"),
        ("تحصيل الشهر", fmt(r["collected_cliq"] + r["collected_cash"]),
         f"كليك {fmt(r['collected_cliq'])} · كاش {fmt(r['collected_cash'])}"),
        ("ديون جديدة", fmt(r["new_debts"][1]), f"{r['new_debts'][0]} قيد"),
        ("متأخر أكثر من 30 يوم", fmt(r["overdue_total"]), f"{r['overdue_count']} زبون"),
    ]
    w, h, x0, top = 43, 26, 196, pdf.get_y()
    for i, (label, value, sub) in enumerate(tiles):
        x = x0 - (i + 1) * w - i * 3.3
        pdf.set_fill_color(243, 246, 250)
        pdf.set_draw_color(209, 213, 219)
        pdf.set_line_width(0.2)
        pdf.rect(x, top, w, h, style="DF")
        pdf.set_xy(x, top + 2)
        pdf.set_font("naskh", "", 9)
        pdf.set_text_color(*MUTED)
        pdf.cell(w - 3, 5, label, align="R")
        pdf.set_xy(x, top + 8)
        pdf.set_font("naskh", "B", 15)
        pdf.set_text_color(*NAVY)
        pdf.cell(w - 3, 8, f"{value} د.أ", align="R")
        pdf.set_xy(x, top + 17)
        pdf.set_font("naskh", "", 8)
        pdf.set_text_color(*MUTED)
        pdf.cell(w - 3, 5, sub, align="R")
    pdf.set_y(top + h + 6)

    def heading(text):
        pdf.set_font("naskh", "B", 13)
        pdf.set_text_color(*TEAL)
        pdf.cell(0, 9, text, align="R", new_x="LMARGIN", new_y="NEXT")

    def table(headers, rows, widths):
        """RTL table: the first column is drawn on the right."""
        pdf.set_font("naskh", "", 9.5)
        pdf.set_text_color(31, 41, 55)
        pdf.set_draw_color(209, 213, 219)
        hdr = FontFace(emphasis="BOLD", color=NAVY, fill_color=(236, 242, 248))
        with pdf.table(col_widths=tuple(reversed(widths)), text_align="RIGHT", headings_style=hdr,
                       line_height=6.5, first_row_as_headings=True) as t:
            t.row(list(reversed(headers)))
            for row in rows:
                t.row([str(c) for c in reversed(row)])
        pdf.ln(3)

    heading("مطابقة تحويلات CliQ")
    table(["البند", "العدد", "المبلغ (د.أ)"], [
        ["تحويلات واردة في الكشف", r["incoming"][0], fmt(r["incoming"][1])],
        ["مربوطة بديون (بموافقتك)", r["matched"][0], fmt(r["matched"][1] or 0)],
        ["بانتظار موافقتك", r["pending"], "—"],
        ["مشتريات أو ليست عن دين", r["not_debt"] + max(r["unmatched"], 0), "—"],
    ], [90, 40, 52])

    heading("أكبر الديون المتأخرة (أكثر من 30 يوم)")
    if r["top_overdue"]:
        table(["الزبون", "المتأخر (د.أ)", "أقدم دين"],
              [[o["name"], fmt(o["fils"]), f"{o['oldest']:%d/%m/%Y}"] for o in r["top_overdue"]], [90, 46, 46])
    else:
        pdf.set_font("naskh", "", 10)
        pdf.cell(0, 7, "لا يوجد ديون متأخرة.", align="R", new_x="LMARGIN", new_y="NEXT")

    if r["matched_list"]:
        heading("أكبر الدفعات التي ربطها دفترجي هذا الشهر")
        table(["التاريخ", "المرسل كما في الكشف", "الزبون في الدفتر", "المبلغ"],
              [[x["date"][8:10] + "/" + x["date"][5:7], x["sender"], x["ledger_name"], fmt(x["amount_fils"])]
               for x in r["matched_list"]], [22, 66, 58, 36])

    pdf.set_font("naskh", "", 9)
    pdf.set_text_color(*MUTED)
    pdf.multi_cell(0, 5.5, f"كل قيد في هذا التقرير اعتمده صاحب المحل بنفسه ({r['approvals']} موافقة مسجّلة في سجل التدقيق). "
                           "دفترجي لا ينفّذ أي حركة مالية ولا يقرر من يستحق البيع بالدين.", align="R")
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(path))
    return path


def build(L: Ledger, shop: str, month: str) -> Path:
    return render(compute(L, shop, month), (L.files_dir or DATA_DIR) / "reports" / shop / f"{month}.pdf")


if __name__ == "__main__":
    shop, month = sys.argv[1], sys.argv[2]
    print(build(Ledger(), shop, month))
