"""Arabic <-> Latin name handling. Bank statements show the sender's name in Latin
letters with many spellings (Mohammad / Mohammed / Muhammad); the shop's notebook
has it in Arabic, often as a kunya ("أبو أحمد"). We compare consonant skeletons."""
from __future__ import annotations

import re

from rapidfuzz import fuzz

# (arabic, [latin spellings]) — common Jordanian names; used by the generator and tests
MALE_FIRST = [
    ("محمد", ["MOHAMMAD", "MOHAMMED", "MOHAMAD", "MUHAMMAD"]), ("أحمد", ["AHMAD", "AHMED"]),
    ("خالد", ["KHALED", "KHALID"]), ("سامي", ["SAMI", "SAMY"]), ("يوسف", ["YOUSEF", "YUSUF", "YOUSSEF"]),
    ("عمر", ["OMAR", "UMAR"]), ("علي", ["ALI"]), ("حسن", ["HASAN", "HASSAN"]),
    ("محمود", ["MAHMOUD", "MAHMOOD"]), ("إبراهيم", ["IBRAHIM", "EBRAHIM"]), ("رامي", ["RAMI", "RAMY"]),
    ("طارق", ["TAREQ", "TARIQ", "TAREK"]), ("يزن", ["YAZAN"]), ("ليث", ["LAITH", "LAYTH"]),
    ("زيد", ["ZAID", "ZAYD"]), ("مالك", ["MALEK", "MALIK"]), ("فادي", ["FADI", "FADY"]),
    ("باسل", ["BASEL", "BASIL"]), ("عبدالله", ["ABDALLAH", "ABDULLAH"]), ("مصطفى", ["MUSTAFA", "MOSTAFA"]),
    ("إياد", ["EYAD", "IYAD"]), ("قيس", ["QAIS", "QAYS"]), ("حمزة", ["HAMZEH", "HAMZA"]),
    ("أنس", ["ANAS"]), ("سليمان", ["SULEIMAN", "SULAIMAN"]),
]
FEMALE_FIRST = [
    ("فاطمة", ["FATIMA", "FATIMAH"]), ("مريم", ["MARIAM", "MARYAM"]), ("رنا", ["RANA"]),
    ("هبة", ["HEBA", "HIBA"]), ("لينا", ["LINA", "LEENA"]), ("سارة", ["SARA", "SARAH"]),
    ("نور", ["NOOR", "NOUR"]), ("ديما", ["DIMA", "DEEMA"]), ("رشا", ["RASHA"]), ("آية", ["AYA", "AYAH"]),
    ("سناء", ["SANAA", "SANA"]), ("منى", ["MONA", "MUNA"]),
]
FAMILIES = [
    ("الزعبي", ["ALZOUBI", "AL-ZOUBI", "AL ZOUBI", "ZOUBI"]), ("العمري", ["ALOMARI", "AL-OMARI", "AL OMARI"]),
    ("الخطيب", ["ALKHATIB", "AL-KHATEEB", "ALKHATEEB"]), ("الشرع", ["ALSHARAA", "AL-SHARA"]),
    ("النعيمات", ["ALNUAIMAT", "AL-NUAIMAT"]), ("الحوراني", ["ALHOURANI", "AL-HOURANI", "HOURANI"]),
    ("البطاينة", ["ALBATAINEH", "AL-BATAINEH", "BATAINEH"]), ("الرواشدة", ["ALRAWASHDEH", "AL-RAWASHDEH"]),
    ("العزام", ["ALAZZAM", "AL-AZZAM", "AZZAM"]), ("المومني", ["ALMOMANI", "AL-MOMANI", "MOMANI"]),
    ("الطراونة", ["ALTARAWNEH", "AL-TARAWNEH", "TARAWNEH"]), ("الجراح", ["ALJARRAH", "AL-JARRAH"]),
    ("الشياب", ["ALSHIYAB", "AL-SHIYAB"]), ("عبيدات", ["OBEIDAT", "UBEIDAT"]),
    ("القضاة", ["ALQUDAH", "AL-QUDAH", "QUDAH"]), ("الربابعة", ["ALRABABAH", "AL-RABABA"]),
    ("الخوالدة", ["ALKHAWALDEH", "AL-KHAWALDEH"]), ("بني هاني", ["BANI HANI", "BANIHANI"]),
    ("الحياري", ["ALHAYARI", "AL-HAYARI"]), ("الصمادي", ["ALSMADI", "AL-SMADI", "SMADI"]),
    ("الكايد", ["ALKAYED", "AL-KAYED"]), ("الدويري", ["ALDWEIRI", "AL-DWEIRI"]),
    ("العتوم", ["ALOTOUM", "AL-OTOUM", "OTOUM"]), ("الصالح", ["ALSALEH", "AL-SALEH"]),
]

AR2LAT = {
    "ا": "a", "أ": "a", "إ": "i", "آ": "a", "ء": "", "ؤ": "", "ئ": "", "ب": "b", "ت": "t", "ث": "th",
    "ج": "j", "ح": "h", "خ": "kh", "د": "d", "ذ": "th", "ر": "r", "ز": "z", "س": "s", "ش": "sh",
    "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "ع": "", "غ": "gh", "ف": "f", "ق": "q", "ك": "k",
    "ل": "l", "م": "m", "ن": "n", "ه": "h", "ة": "a", "و": "w", "ي": "y", "ى": "a",
}
KUNYA_RE = re.compile(r"^(أبو|ابو|أم|ام)\s+(\S+)\s*(.*)$")


def arabic_to_latin(text: str) -> str:
    return "".join(AR2LAT.get(ch, ch if ch == " " else "") for ch in text)


def _strip_al(token: str) -> str:
    if token.startswith("al") and len(token) > 4:
        return token[2:]
    return token


def skeleton(token: str) -> str:
    """Consonant skeleton: 'MOHAMMED' -> 'mhmd', 'محمد' -> 'mhmd'."""
    t = token.lower()
    if re.search(r"[؀-ۿ]", t):
        if t.startswith("ال") and len(t) > 3:
            t = t[2:]
        t = arabic_to_latin(t)
    else:
        t = _strip_al(re.sub(r"[^a-z]", "", t))
        t = re.sub(r"(eh|ah)$", "a", t)  # ة is written -eh / -ah in Latin
    t = t.replace("ou", "w").replace("ee", "y").replace("oo", "w")
    t = t.replace("q", "k").replace("th", "t").replace("dh", "d")
    out = re.sub(r"[aeiouwy]", "", t)
    out = re.sub(r"(.)\1+", r"\1", out)
    return out or t


def latin_tokens(name: str) -> list[str]:
    name = name.upper().replace("-", " ")
    toks = [t for t in name.split() if t]
    merged: list[str] = []
    for t in toks:
        if merged and merged[-1] in ("AL", "EL"):
            merged[-1] = "AL" + t
        elif merged and merged[-1] == "BANI":
            merged[-1] = "BANI" + t
        else:
            merged.append(t)
    return merged


def parse_ledger_name(name_ar: str) -> dict:
    """'أبو أحمد الزعبي' -> {'kunya': 'أبو', 'child': 'أحمد', 'first': None, 'family': 'الزعبي'}."""
    name_ar = name_ar.strip()
    m = KUNYA_RE.match(name_ar)
    if m:
        return {"kunya": m.group(1), "child": m.group(2), "first": None, "family": m.group(3) or None}
    parts = name_ar.split()
    if len(parts) >= 3 and parts[-2] == "بني":
        return {"kunya": None, "child": None, "first": parts[0], "family": "بني " + parts[-1]}
    return {"kunya": None, "child": None, "first": parts[0] if parts else None,
            "family": parts[-1] if len(parts) > 1 else None}


def _sim(a: str, b: str) -> float:
    sa, sb = skeleton(a), skeleton(b)
    if not sa or not sb:
        return 0.0
    return fuzz.ratio(sa, sb) / 100.0


def name_similarity(sender_latin: str, ledger_name_ar: str) -> tuple[float, str]:
    """How well a bank sender name matches a notebook name. Returns (0..1, explanation).
    A kunya's child name counts as a first-name match (the son often pays for his father)."""
    toks = latin_tokens(sender_latin)
    if not toks:
        return 0.0, "لا يوجد اسم مرسل"
    info = parse_ledger_name(ledger_name_ar)
    s_first, s_family = toks[0], toks[-1] if len(toks) > 1 else None
    fam = _sim(s_family, info["family"]) if (s_family and info["family"]) else None
    first_target = info["first"] or info["child"]
    first = _sim(s_first, first_target) if first_target else None
    if fam is None and first is None:
        return 0.0, "لا يمكن المقارنة"
    if fam is None:
        score = 0.55 * first  # only a first name (e.g. 'أم خالد'): weak evidence
    elif first is None:
        score = 0.8 * fam
    else:
        score = 0.55 * fam + 0.45 * first
    if info["child"] and first and first > 0.8 and not info["first"]:
        why = f"اسم العائلة يطابق، والمرسل باسم الابن «{info['child']}»"
    else:
        why = f"الاسم يطابق «{ledger_name_ar}» بنسبة {round(score * 100)}%"
    return round(score, 3), why
