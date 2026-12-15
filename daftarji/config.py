"""Paths and settings. Secrets come only from the environment / a local .env file."""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("DAFTARJI_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.getenv("DAFTARJI_DB", DATA_DIR / "daftarji.db"))

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
# On a public demo, cap model calls per hour (0 = no cap); past it the offline planner answers.
LLM_PER_HOUR = int(os.getenv("DAFTARJI_LLM_PER_HOUR", "0"))
MAX_MESSAGE_CHARS = 500

# The synthetic data ends on 30 Nov 2026, so the demo "today" is 1 Dec 2026.
TODAY = date.fromisoformat(os.getenv("DAFTARJI_TODAY", "2026-12-01"))

# Clock shown to the owner and written to the sheet: Jordan time, whatever the server's timezone is.
try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo(os.getenv("DAFTARJI_TZ", "Asia/Amman"))
except Exception:  # noqa: BLE001 — no tz database: fall back to the server clock
    LOCAL_TZ = None


def local_now() -> datetime:
    return datetime.now(LOCAL_TZ).replace(tzinfo=None) if LOCAL_TZ else datetime.now()


# Confidence bands (see proposal, step 5)
HIGH, MEDIUM = 85, 60
OVERDUE_DAYS = 30
REMINDER_COOLDOWN_DAYS = 7
