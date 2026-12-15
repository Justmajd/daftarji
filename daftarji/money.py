"""Money helpers. All amounts are integer fils (1 JOD = 1000 fils) so no float error
ever touches a balance. The language model never does arithmetic: it hands phrases
to parse_money_phrase, which is plain deterministic code."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")


def to_ascii_digits(text: str) -> str:
    return text.translate(ARABIC_DIGITS)


def fmt(fils: int) -> str:
    """12500 -> '12.500' (Jordanian dinars always shown with 3 decimals)."""
    sign = "-" if fils < 0 else ""
    fils = abs(int(fils))
    return f"{sign}{fils // 1000}.{fils % 1000:03d}"


def parse_amount(value) -> int | None:
    """Parse a statement amount cell: '12.500', '١٢٫٥٠٠', '1,250.000 JOD', '+3.250', 12.5 -> fils."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value != value:  # NaN
            return None
        return int((Decimal(str(value)) * 1000).quantize(Decimal(1)))
    text = to_ascii_digits(str(value)).strip()
    text = re.sub(r"(JOD|JD|د\.أ|دينار|\s)", "", text, flags=re.I)
    text = text.replace(",", "")
    if text in ("", "-", "nan", "None"):
        return None
    try:
        return int((Decimal(text) * 1000).quantize(Decimal(1)))
    except InvalidOperation:
        return None


# --- Jordanian dialect money phrases -------------------------------------------------
# value of each unit in dinars
UNITS = {
    "ليرة": Decimal(1), "ليره": Decimal(1), "ليرات": Decimal(1), "دينار": Decimal(1),
    "دنانير": Decimal(1), "ليرة،": Decimal(1),
    "بريزة": Decimal("0.1"), "بريزه": Decimal("0.1"), "بريزات": Decimal("0.1"),
    "شلن": Decimal("0.05"), "شلنات": Decimal("0.05"),
    "قرش": Decimal("0.01"), "قروش": Decimal("0.01"), "قرشات": Decimal("0.01"),
    "تعريفة": Decimal("0.005"), "تعريفه": Decimal("0.005"),
    "فلس": Decimal("0.001"), "فلسات": Decimal("0.001"), "فلوس": Decimal("0.001"),
}
DUALS = {
    "ليرتين": Decimal(1), "دينارين": Decimal(1), "بريزتين": Decimal("0.1"),
    "شلنين": Decimal("0.05"), "قرشين": Decimal("0.01"),
}
NUMBERS = {
    "واحد": 1, "وحدة": 1, "وحده": 1, "اثنين": 2, "إثنين": 2, "تنين": 2, "ثنتين": 2, "اتنين": 2,
    "ثلاث": 3, "ثلاثة": 3, "ثلاثه": 3, "تلات": 3, "تلاتة": 3, "تلاته": 3,
    "أربع": 4, "اربع": 4, "أربعة": 4, "اربعة": 4, "اربعه": 4,
    "خمس": 5, "خمسة": 5, "خمسه": 5, "ست": 6, "ستة": 6, "سته": 6,
    "سبع": 7, "سبعة": 7, "سبعه": 7, "ثمان": 8, "ثمانية": 8, "تمن": 8, "تمانية": 8, "تمنية": 8, "تمنيه": 8,
    "تسع": 9, "تسعة": 9, "تسعه": 9, "عشر": 10, "عشرة": 10, "عشره": 10,
    "حدعش": 11, "احدعش": 11, "اطنعش": 12, "اتنعش": 12, "ثلطعش": 13, "تلطعش": 13,
    "اربعطعش": 14, "خمسطعش": 15, "ستطعش": 16, "سبعطعش": 17, "تمنطعش": 18, "تسعطعش": 19,
    "عشرين": 20, "ثلاثين": 30, "تلاتين": 30, "أربعين": 40, "اربعين": 40, "خمسين": 50,
    "ستين": 60, "سبعين": 70, "ثمانين": 80, "تمانين": 80, "تسعين": 90,
    "مية": 100, "ميه": 100, "مئة": 100, "مائة": 100, "ميتين": 200,
}
FRACTIONS = {"نص": Decimal("0.5"), "نصف": Decimal("0.5"), "ربع": Decimal("0.25")}
KNOWN = set(UNITS) | set(DUALS) | set(NUMBERS) | set(FRACTIONS)


def _clean_token(tok: str) -> str:
    tok = tok.strip("،,.!؟?:;«»\"'()")
    if tok in KNOWN:
        return tok
    for prefix in ("و", "ب", "وب", "بـ"):
        if tok.startswith(prefix) and tok[len(prefix):] in KNOWN:
            return tok[len(prefix):]
    if tok.startswith("ال") and tok[2:] in KNOWN:
        return tok[2:]
    return tok


def parse_money_phrase(text: str) -> int | None:
    """'ليرتين وبريزة' -> 2100, 'عشرة ونص' -> 10500, 'نص ليرة' -> 500,
    'خمسة وسبعين قرش' -> 750, '12.5' -> 12500. Returns None when no amount is found."""
    text = to_ascii_digits(text)
    total = Decimal(0)
    pending: Decimal | None = None
    last_unit: Decimal | None = None
    found = False
    for raw in text.split():
        tok = _clean_token(raw)
        num = None
        if re.fullmatch(r"\d+(\.\d+)?", tok):
            num = Decimal(tok)
        elif tok in NUMBERS:
            num = Decimal(NUMBERS[tok])
        if num is not None:
            pending = num if pending is None else pending + num
            found = True
            continue
        if tok in UNITS:
            total += (pending if pending is not None else Decimal(1)) * UNITS[tok]
            pending, last_unit, found = None, UNITS[tok], True
        elif tok in DUALS:
            total += (pending if pending is not None else Decimal(2)) * DUALS[tok]
            pending, last_unit, found = None, DUALS[tok], True
        elif tok in FRACTIONS:
            frac = FRACTIONS[tok]
            if pending is not None:
                pending += frac
            elif last_unit is not None:
                total += frac * last_unit
            else:
                pending = frac
            found = True
    if pending is not None:
        total += pending  # a bare number means dinars
    if not found or total <= 0:
        return None
    return int((total * 1000).quantize(Decimal(1)))
