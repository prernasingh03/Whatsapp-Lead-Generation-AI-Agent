"""Sending and receiving WhatsApp messages.

- MockProvider: nothing leaves your Mac. Use it to test the whole agent.
- CloudProvider: Meta's official WhatsApp Cloud API (free to start; you need a
  Meta developer app and a WhatsApp Business phone number).
"""
import hashlib
import hmac
import uuid

import requests

from .config import Config


class SendError(RuntimeError):
    pass


class MockProvider:
    name = "mock"

    def send_text(self, to, body):
        return f"mock-{uuid.uuid4().hex[:12]}"

    def send_template(self, to, template, lang, params):
        return f"mock-tpl-{uuid.uuid4().hex[:12]}"


class CloudProvider:
    name = "cloud"

    def _post(self, payload):
        if not (Config.WA_PHONE_NUMBER_ID and Config.WA_ACCESS_TOKEN):
            raise SendError("WA_PHONE_NUMBER_ID and WA_ACCESS_TOKEN must be set for the cloud provider")
        url = f"https://graph.facebook.com/{Config.WA_API_VERSION}/{Config.WA_PHONE_NUMBER_ID}/messages"
        r = requests.post(
            url,
            json={"messaging_product": "whatsapp", "recipient_type": "individual", **payload},
            headers={"Authorization": f"Bearer {Config.WA_ACCESS_TOKEN}"},
            timeout=30,
        )
        data = r.json() if r.content else {}
        if not r.ok:
            err = data.get("error", {})
            raise SendError(f"WhatsApp API {r.status_code}: {err.get('message', r.text[:200])}")
        return data["messages"][0]["id"]

    def send_text(self, to, body):
        return self._post({"to": "+" + to, "type": "text", "text": {"preview_url": False, "body": body}})

    def send_template(self, to, template, lang, params):
        components = []
        if params:
            components = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]
        return self._post(
            {"to": "+" + to, "type": "template",
             "template": {"name": template, "language": {"code": lang}, "components": components}}
        )


def provider():
    return CloudProvider() if Config.WHATSAPP_PROVIDER == "cloud" else MockProvider()


def verify_signature(raw_body, header):
    """Check Meta's X-Hub-Signature-256 header.

    In mock mode with no WA_APP_SECRET the check is skipped so you can test locally.
    In cloud mode a secret is required: unsigned webhooks are rejected.
    """
    if not Config.WA_APP_SECRET:
        return Config.WHATSAPP_PROVIDER != "cloud"
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(Config.WA_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


def parse_webhook(payload):
    """Yield dicts(phone, text, wa_id, profile_name) for each incoming text message."""
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                if m.get("type") == "text":
                    text = m["text"]["body"]
                elif m.get("type") == "button":
                    text = m.get("button", {}).get("text", "")
                elif m.get("type") == "interactive":
                    i = m.get("interactive", {})
                    text = (i.get("button_reply") or i.get("list_reply") or {}).get("title", "")
                else:
                    text = f"[{m.get('type')} message]"
                yield {"phone": m.get("from"), "text": text, "wa_id": m.get("id"), "profile_name": names.get(m.get("from"))}
