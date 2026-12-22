"""A separate demo copy for each visitor of the public site: two people trying it at once never
change each other's numbers, and «إعادة ضبط العرض» resets only your own.

The copies are disposable. They are dropped when idle (or when there are too many), and the next
request from that browser gets a fresh one."""
from __future__ import annotations

import re
import secrets
import shutil
import time
from pathlib import Path
from threading import Lock
from typing import Callable

VALID_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")  # the id names a folder, so nothing else is accepted
MAX_COPIES = 40
IDLE_SECONDS = 6 * 3600


class Workspace:
    """One copy of the demo: its ledger, chat, agent, and a lock (one agent step at a time)."""

    def __init__(self, ledger, memory, channel, agent, folder: Path | None = None):
        self.ledger, self.memory, self.channel, self.agent, self.folder = ledger, memory, channel, agent, folder
        self.lock = Lock()
        self.used = time.time()
        self.new_epoch()

    def new_epoch(self):
        """Changes when the copy starts over, so an open page knows to clear what it shows."""
        self.epoch = secrets.token_hex(4)


class Visitors:
    def __init__(self, folder: Path, create: Callable[[Path], Workspace], max_copies: int = MAX_COPIES,
                 idle_seconds: int = IDLE_SECONDS):
        self.folder, self.create, self.max_copies, self.idle_seconds = folder, create, max_copies, idle_seconds
        self._open: dict[str, Workspace] = {}
        self._lock = Lock()
        for old in folder.glob("*"):  # left over from an earlier run of the server
            if old.is_dir() and time.time() - old.stat().st_mtime > idle_seconds:
                shutil.rmtree(old, ignore_errors=True)

    def get(self, visitor_id: str) -> Workspace:
        if not VALID_ID.fullmatch(visitor_id):
            raise ValueError("bad visitor id")
        with self._lock:
            ws = self._open.get(visitor_id)
            if not ws:
                self._make_room()
                folder = self.folder / visitor_id
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(parents=True)
                ws = self._open[visitor_id] = self.create(folder)
            ws.used = time.time()
            return ws

    def active(self) -> list[Workspace]:
        with self._lock:
            return list(self._open.values())

    def _make_room(self):
        """Drop idle copies, and the least recently used ones when the limit is reached."""
        for vid, ws in sorted(self._open.items(), key=lambda kv: kv[1].used):
            if len(self._open) < self.max_copies and time.time() - ws.used < self.idle_seconds:
                break
            if not ws.lock.acquire(blocking=False):  # in the middle of a step
                continue
            try:
                ws.ledger.db.close()
                shutil.rmtree(ws.folder, ignore_errors=True)
                del self._open[vid]
            finally:
                ws.lock.release()
