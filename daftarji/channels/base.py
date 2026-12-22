"""Messaging channel interface. The local simulator and the WhatsApp Cloud API adapter
both implement it, so the agent code is the same for both."""
from __future__ import annotations

from itertools import count
from threading import Lock
from time import time

from daftarji.config import local_now

MAX_BUTTONS = 3  # WhatsApp interactive reply buttons allow at most 3
_ids = count(int(time() * 1000))


class Channel:
    def send_text(self, shop_id: str, text: str): ...

    def send_card(self, shop_id: str, text: str, buttons: list[tuple[str, str]]):
        """buttons: (payload, label). Max 3, like WhatsApp."""

    def send_to_customer(self, shop_id: str, customer: dict, text: str, template_params: list | None = None): ...

    def send_document(self, shop_id: str, path, caption: str): ...


class TeeChannel(Channel):
    """Send everything to several channels (e.g. the simulator *and* real WhatsApp)."""

    def __init__(self, *channels: Channel):
        self.channels = channels

    def send_text(self, shop_id, text):
        for c in self.channels:
            c.send_text(shop_id, text)

    def send_card(self, shop_id, text, buttons):
        for c in self.channels:
            c.send_card(shop_id, text, buttons)

    def send_to_customer(self, shop_id, customer, text, template_params=None):
        for c in self.channels:
            c.send_to_customer(shop_id, customer, text, template_params)

    def send_document(self, shop_id, path, caption):
        for c in self.channels:
            c.send_document(shop_id, path, caption)

    def __getattr__(self, name):  # owner_said, since, mark_answered … come from the memory channel
        for c in self.channels:
            if hasattr(c, name):
                return getattr(c, name)
        raise AttributeError(name)


class MemoryChannel(Channel):
    """Keeps every message in memory. Used by the browser simulator and by tests."""

    def __init__(self):
        self.messages: dict[str, list[dict]] = {}
        self._lock = Lock()

    def _add(self, shop_id: str, msg: dict):
        with self._lock:
            msg.update(id=next(_ids), ts=local_now().strftime("%H:%M"))
            self.messages.setdefault(shop_id, []).append(msg)

    def owner_said(self, shop_id: str, text: str):
        self._add(shop_id, {"who": "owner", "text": text})

    def send_text(self, shop_id, text):
        self._add(shop_id, {"who": "agent", "text": text})

    def send_card(self, shop_id, text, buttons):
        if len(buttons) > MAX_BUTTONS:
            raise ValueError("WhatsApp allows at most 3 buttons")
        self._add(shop_id, {"who": "agent", "text": text, "buttons": [{"id": p, "label": l} for p, l in buttons]})

    def send_to_customer(self, shop_id, customer, text, template_params=None):
        self._add(shop_id, {"who": "customer", "to": customer["ledger_name"], "phone": customer["phone"], "text": text})

    def send_document(self, shop_id, path, caption):
        self._add(shop_id, {"who": "agent", "text": caption, "file": f"/reports/{shop_id}/{path.name}"})

    def since(self, shop_id: str, after_id: int = 0) -> list[dict]:
        return [m for m in self.messages.get(shop_id, []) if m["id"] > after_id]

    def mark_answered(self, shop_id: str, payload_prefix: str, answer: str):
        """Disable a card's buttons once the owner has answered it."""
        for m in self.messages.get(shop_id, []):
            if any(b["id"].startswith(payload_prefix) for b in m.get("buttons", [])):
                m["answered"] = answer
