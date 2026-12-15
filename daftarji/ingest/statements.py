"""Read bank statement exports in any of the three formats and turn them into one clean
list of transactions plus a data-quality report. Column names are detected, not hard-coded."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pdfplumber

from daftarji.money import fmt, parse_amount, to_ascii_digits

COLUMN_SYNONYMS = {
    "date": ["transaction date", "date", "التاريخ", "تاريخ الحركة", "posting date"],
    "description": ["description", "details", "narrative", "البيان", "التفاصيل", "الوصف"],
    "debit": ["debit", "مدين", "سحب", "withdrawal"],
    "credit": ["credit", "دائن", "ايداع", "إيداع", "deposit"],
    "amount": ["amount", "المبلغ"],
    "balance": ["balance", "الرصيد"],
    "ref": ["reference", "ref", "رقم المرجع", "المرجع", "ref no"],
}
DATE_FORMATS = ["%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y"]
SENDER_PATTERNS = [
    re.compile(r"CliQ Inward Transfer - (?P<name>.+?) - Alias: (?P<alias>\S+)", re.I),
    re.compile(r"حوالة كليك واردة من (?P<name>.+?) \((?P<alias>[^)]+)\)"),
    re.compile(r"CliQ Outward Transfer - (?P<name>.+)", re.I),
    re.compile(r"حوالة كليك صادرة إلى (?P<name>.+)"),
]


@dataclass
class Transaction:
    ref: str
    date: date
    amount_fils: int          # positive = money in, negative = money out
    sender: str               # as printed by the bank (Latin)
    alias: str
    description: str
    source: str
    row: int

    @property
    def incoming(self) -> bool:
        return self.amount_fils > 0


@dataclass
class QualityReport:
    files: list[str] = field(default_factory=list)
    rows_read: int = 0
    duplicates_removed: int = 0
    unreadable_rows: list[str] = field(default_factory=list)
    gaps: list[dict] = field(default_factory=list)   # balance does not continue -> rows missing
    columns_detected: dict = field(default_factory=dict)

    def summary_ar(self) -> str:
        parts = [f"قرأت {self.rows_read} حركة من {len(self.files)} ملف"]
        if self.duplicates_removed:
            parts.append(f"وحذفت {self.duplicates_removed} حركة مكررة")
        if self.unreadable_rows:
            parts.append(f"و{len(self.unreadable_rows)} صف ما قدرت أقرأه")
        if self.gaps:
            parts.append(f"ولقيت {len(self.gaps)} فجوة بالكشف (الرصيد ما بتسلسل، يعني في حركات ناقصة)")
        return "، ".join(parts) + "."

    def to_dict(self):
        return asdict(self)


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s).strip().lower())


def detect_columns(headers: list[str]) -> dict[str, str]:
    found = {}
    for key, names in COLUMN_SYNONYMS.items():
        for h in headers:
            if _norm(h) in names:
                found[key] = h
                break
    if "date" not in found or "description" not in found or (
            "amount" not in found and not ("credit" in found or "debit" in found)):
        raise ValueError(f"لم أتعرف على أعمدة الكشف: {headers}")
    return found


def parse_date(value) -> date | None:
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.date()
    if isinstance(value, date):
        return value
    text = to_ascii_digits(str(value)).strip()
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(text, f).date()
        except ValueError:
            continue
    return None


def parse_sender(desc: str) -> tuple[str, str]:
    for p in SENDER_PATTERNS:
        m = p.search(desc)
        if m:
            return m.group("name").strip(), (m.groupdict().get("alias") or "").strip()
    return "", ""


def read_table(path: Path) -> pd.DataFrame:
    ext = path.suffix.lower()
    if ext == ".csv":
        return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(path, dtype=object)
    if ext == ".pdf":
        rows, header = [], None
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables():
                    for r in table:
                        cells = [(c or "").replace("\n", " ").strip() for c in r]
                        if header is None:
                            header = cells
                        elif cells == header:
                            continue  # header repeated on every page
                        else:
                            rows.append(cells)
        if header is None:
            raise ValueError(f"لا يوجد جدول في {path.name}")
        return pd.DataFrame(rows, columns=header)
    raise ValueError(f"صيغة غير مدعومة: {path.name}")


def read_statement(path: Path, report: QualityReport) -> list[Transaction]:
    df = read_table(path)
    cols = detect_columns([str(c) for c in df.columns])
    report.files.append(path.name)
    report.columns_detected[path.name] = cols
    out, occurrences = [], {}
    for i, rec in enumerate(df.to_dict("records"), start=2):
        report.rows_read += 1
        d = parse_date(rec.get(cols["date"]))
        desc = str(rec.get(cols["description"]) or "").strip()
        if "amount" in cols:
            amount = parse_amount(rec.get(cols["amount"]))
        else:
            credit = parse_amount(rec.get(cols.get("credit"))) if "credit" in cols else None
            debit = parse_amount(rec.get(cols.get("debit"))) if "debit" in cols else None
            amount = credit if credit else (-debit if debit else None)
        balance = parse_amount(rec.get(cols["balance"])) if "balance" in cols else None
        if d is None or amount is None:
            report.unreadable_rows.append(f"{path.name}:{i}")
            continue
        ref = str(rec.get(cols.get("ref"), "") or "").strip()
        if not ref:  # no bank reference: derive one from the row itself, not the file name,
            key = (d.isoformat(), amount, desc)  # so the same statement sent twice is not counted twice
            occurrences[key] = occurrences.get(key, 0) + 1
            ref = "nr-" + hashlib.sha1("|".join(map(str, (*key, occurrences[key]))).encode()).hexdigest()[:16]
        sender, alias = parse_sender(desc)
        t = Transaction(ref, d, amount, sender, alias, desc, path.name, i)
        t._balance = balance  # type: ignore[attr-defined]
        out.append(t)
    return out


def ingest(paths: list[Path]) -> tuple[list[Transaction], QualityReport]:
    """Read files in order, drop exact duplicates (same bank reference), and find gaps
    where the running balance does not continue."""
    report = QualityReport()
    seen, txs = set(), []
    for p in sorted(paths):
        for t in read_statement(p, report):
            if t.ref in seen:
                report.duplicates_removed += 1
                continue
            seen.add(t.ref)
            txs.append(t)
    prev = None
    for t in txs:
        bal = getattr(t, "_balance", None)
        if prev is not None and bal is not None and getattr(prev, "_balance", None) is not None:
            expected = prev._balance + t.amount_fils
            if expected != bal:
                report.gaps.append({"after_ref": prev.ref, "before_ref": t.ref, "date": t.date.isoformat(),
                                    "missing_net": fmt(bal - expected)})
        prev = t
    return txs, report
