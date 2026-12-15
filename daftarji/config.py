"""Paths and settings. Secrets come only from the environment / a local .env file."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("DAFTARJI_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.getenv("DAFTARJI_DB", DATA_DIR / "daftarji.db"))

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")

# The synthetic data ends on 30 Nov 2026, so the demo "today" is 1 Dec 2026.
TODAY = date.fromisoformat(os.getenv("DAFTARJI_TODAY", "2026-12-01"))

# Confidence bands (see proposal, step 5)
HIGH, MEDIUM = 85, 60
OVERDUE_DAYS = 30
REMINDER_COOLDOWN_DAYS = 7
