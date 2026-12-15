"""WhatsApp Cloud API channel (Meta Graph API).

Owner messages:   plain text, interactive reply buttons (max 3, title ≤ 20 chars, id ≤ 256), documents.
Owner uploads:    a document message (bank statement) is downloaded through the Graph media API.
Customer messages: only an approved *template* (business-initiated messages must use one).

Safety: the synthetic customers have made-up phone numbers that could belong to real people,
so customer messages go ONLY to WHATSAPP_TEST_CUSTOMER_PHONE. If it is not set, nothing is
sent to customers over WhatsApp (they still appear in the simulator)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx

log = logging.getLogger("daftarji.whatsapp")
BODY_LIMIT = 1024       # interactive message body
TEXT_LIMIT = 4096       # plain text body
TITLE_LIMIT = 20        # reply button title
ID_LIMIT = 256          # reply button id
META_MEDIA_HOSTS = (".fbsbx.com", ".facebook.com", ".whatsapp.net", ".fbcdn.net")


def _parse_owner_phones(value: str) -> dict[str, str]:
    """'yasmine=962790000000,qalam=962791111111' -> {'yasmine': '962790000000', ...}"""
    out = {}
    for part in value.split(","):
        if "=" in part:
            shop, phone = part.split("=", 1)
            out[shop.strip()] = "".join(ch for ch in phone if ch.isdigit())
    return out


class WhatsAppConfig:
    def __init__(self, env=os.environ):
        self.token = env.get("WHATSAPP_TOKEN", "")
        self.phone_number_id = env.get("WHATSAPP_PHONE_NUMBER_ID", "")
        self.verify_token = env.get("WHATSAPP_VERIFY_TOKEN", "")
        self.app_secret = env.get("WHATSAPP_APP_SECRET", "")
        self.api_version = env.get("WHATSAPP_API_VERSION", "v23.0")
        self.owner_phones = _parse_owner_phones(env.get("WHATSAPP_OWNER_PHONES", ""))
        self.test_customer_phone = "".join(ch for ch in env.get("WHATSAPP_TEST_CUSTOMER_PHONE", "") if ch.isdigit())
        self.template = env.get("WHATSAPP_REMINDER_TEMPLATE", "daftarji_reminder")
        self.template_lang = env.get("WHATSAPP_TEMPLATE_LANG", "ar")

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.phone_number_id and self.owner_phones)

    def shop_for_phone(self, phone: str) -> str | None:
        digits = "".join(ch for ch in phone if ch.isdigit())
        return next((shop for shop, p in self.owner_phones.items() if p == digits), None)


def verify_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    """Meta signs every webhook POST with X-Hub-Signature-256 = 'sha256=' + HMAC(app_secret, body)."""
    if not app_secret:
        return True  # signature checking needs the app secret; set it before going beyond local testing
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def parse_webhook(payload: dict) -> list[dict]:
    """Turn a webhook body into [{'from': phone, 'kind': 'text'|'button', 'value': ..., 'label': ...}]."""
    events = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []) or []:
                if msg.get("type") == "text":
                    events.append({"from": msg["from"], "kind": "text", "value": msg["text"]["body"], "id": msg.get("id")})
                elif msg.get("type") == "interactive":
                    reply = msg["interactive"].get("button_reply") or msg["interactive"].get("list_reply") or {}
                    if reply.get("id"):
                        events.append({"from": msg["from"], "kind": "button", "value": reply["id"],
                                       "label": reply.get("title", ""), "id": msg.get("id")})
                elif msg.get("type") == "document":  # the owner forwarded a bank statement file
                    doc = msg.get("document", {})
                    if doc.get("id"):
                        events.append({"from": msg["from"], "kind": "document", "value": doc["id"],
                                       "filename": doc.get("filename", ""), "mime": doc.get("mime_type", ""),
                                       "id": msg.get("id")})
                elif msg.get("type") == "image":
                    events.append({"from": msg["from"], "kind": "image", "value": "", "id": msg.get("id")})
                elif msg.get("type") == "button":  # quick-reply button on a template
                    events.append({"from": msg["from"], "kind": "text", "value": msg["button"].get("text", ""),
                                   "id": msg.get("id")})
    return events


class WhatsAppChannel:
    def __init__(self, cfg: WhatsAppConfig, client: httpx.Client | None = None):
        self.cfg = cfg
        self.http = client or httpx.Client(timeout=30)
        self.base = f"https://graph.facebook.com/{cfg.api_version}/{cfg.phone_number_id}"

    # ------------------------------------------------------------ low level
    def _post(self, path: str, **kw) -> dict:
        r = self.http.post(f"{self.base}/{path}", headers={"Authorization": f"Bearer {self.cfg.token}"}, **kw)
        if r.status_code >= 400:
            log.error("WhatsApp API %s: %s", r.status_code, r.text[:500])
            r.raise_for_status()
        return r.json()

    def download_media(self, media_id: str, max_bytes: int = 10 * 1024 * 1024) -> tuple[bytes, str]:
        """Two steps (Graph API): ask for the media's short-lived URL, then fetch it with the same token."""
        auth = {"Authorization": f"Bearer {self.cfg.token}"}
        meta = self.http.get(f"https://graph.facebook.com/{self.cfg.api_version}/{media_id}", headers=auth)
        meta.raise_for_status()
        info = meta.json()
        if int(info.get("file_size") or 0) > max_bytes:
            raise ValueError("file too large")
        host = (urlparse(info.get("url", "")).hostname or "").lower()
        if urlparse(info.get("url", "")).scheme != "https" or not host.endswith(META_MEDIA_HOSTS):
            raise ValueError("media URL is not on a Meta host")  # never send the token anywhere else
        r = self.http.get(info["url"], headers=auth)
        r.raise_for_status()
        return r.content[:max_bytes + 1], info.get("mime_type", "")

    def _send(self, to: str, body: dict) -> dict:
        return self._post("messages", json={"messaging_product": "whatsapp", "recipient_type": "individual",
                                            "to": to, **body})

    def _owner(self, shop_id: str) -> str | None:
        return self.cfg.owner_phones.get(shop_id)

    # ------------------------------------------------------------ Channel interface
    def send_text(self, shop_id: str, text: str):
        to = self._owner(shop_id)
        if not to:
            return
        for i in range(0, len(text), TEXT_LIMIT):
            self._send(to, {"type": "text", "text": {"preview_url": False, "body": text[i:i + TEXT_LIMIT]}})

    def send_card(self, shop_id: str, text: str, buttons: list[tuple[str, str]]):
        to = self._owner(shop_id)
        if not to:
            return
        if len(buttons) > 3:
            raise ValueError("WhatsApp allows at most 3 reply buttons")
        if len(text) > BODY_LIMIT:  # long lists go as a text message, then a short card with the buttons
            self.send_text(shop_id, text)
            text = "اختار من الأزرار 👇"
        self._send(to, {"type": "interactive", "interactive": {
            "type": "button",
            "body": {"text": text},
            "action": {"buttons": [{"type": "reply", "reply": {"id": pid[:ID_LIMIT], "title": label[:TITLE_LIMIT]}}
                                   for pid, label in buttons]},
        }})

    def send_to_customer(self, shop_id: str, customer: dict, text: str, template_params: list | None = None):
        to = self.cfg.test_customer_phone
        if not to:
            log.info("customer message not sent over WhatsApp (WHATSAPP_TEST_CUSTOMER_PHONE not set)")
            return
        if not template_params:
            raise ValueError("customer messages need template parameters")
        self._send(to, {"type": "template", "template": {
            "name": self.cfg.template,
            "language": {"code": self.cfg.template_lang},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": str(p)} for p in template_params]}],
        }})

    def send_document(self, shop_id: str, path: Path, caption: str):
        to = self._owner(shop_id)
        if not to:
            return
        with open(path, "rb") as f:
            media = self._post("media", data={"messaging_product": "whatsapp", "type": "application/pdf"},
                               files={"file": (path.name, f, "application/pdf")})
        self._send(to, {"type": "document", "document": {"id": media["id"], "filename": path.name,
                                                         "caption": caption[:1024]}})
