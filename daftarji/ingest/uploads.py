"""Save a statement file the owner sent (simulator or WhatsApp) before reading it.

The file name comes from outside, so it is never used as a path: only a cleaned-up copy of
its last part is kept, under data/uploads/<shop>/, with a timestamp in front."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from daftarji.config import DATA_DIR

ALLOWED = {".csv", ".xlsx", ".xls", ".pdf"}
MAX_BYTES = 10 * 1024 * 1024  # a month of shop transfers is far below this
MIME_EXT = {
    "text/csv": ".csv",
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
}


class UploadError(ValueError):
    """The message is shown to the owner as is."""


def clean_name(name: str, mime: str = "") -> str:
    base = Path(name.replace("\\", "/")).name or "statement"
    stem, ext = Path(base).stem, Path(base).suffix.lower()
    if ext not in ALLOWED and mime in MIME_EXT:  # WhatsApp sometimes drops the extension
        ext = MIME_EXT[mime]
    stem = re.sub(r"[^\w\-]+", "_", stem, flags=re.UNICODE).strip("_")[:60] or "statement"
    return stem + ext


def save_upload(shop: str, name: str, data: bytes, mime: str = "", root: Path | None = None) -> Path:
    fname = clean_name(name, mime)
    if Path(fname).suffix not in ALLOWED:
        raise UploadError(f"«{name}» مش كشف بنك. ابعت ملف CSV أو Excel أو PDF.")
    if not data:
        raise UploadError("الملف فاضي.")
    if len(data) > MAX_BYTES:
        raise UploadError("الملف أكبر من 10 ميغا. ابعت كشف شهر واحد.")
    folder = (root or DATA_DIR) / "uploads" / shop
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{fname}"
    path.write_bytes(data)
    return path


def display_name(path: Path) -> str:
    """The stored name without the timestamp in front, for messages to the owner."""
    parts = path.name.split("-", 3)
    return parts[3] if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit() else path.name
