"""Send a fake WhatsApp message to the agent's webhook, in Meta's exact format.

Usage:
  python scripts/simulate_webhook.py 919811122233 "Hi, I'm interested. What's the price?"
  python scripts/simulate_webhook.py 919811122233 "stop" --url http://localhost:8000/webhook
"""
import argparse
import json
import time
import urllib.request
import uuid

p = argparse.ArgumentParser()
p.add_argument("phone", help="sender phone with country code, digits only")
p.add_argument("text")
p.add_argument("--name", default="Test Customer")
p.add_argument("--url", default="http://localhost:8000/webhook")
a = p.parse_args()

payload = {
    "object": "whatsapp_business_account",
    "entry": [{
        "id": "TEST",
        "changes": [{
            "field": "messages",
            "value": {
                "messaging_product": "whatsapp",
                "metadata": {"display_phone_number": "910000000000", "phone_number_id": "TEST"},
                "contacts": [{"profile": {"name": a.name}, "wa_id": a.phone}],
                "messages": [{
                    "from": a.phone, "id": f"wamid.TEST{uuid.uuid4().hex}", "timestamp": str(int(time.time())),
                    "type": "text", "text": {"body": a.text},
                }],
            },
        }],
    }],
}
req = urllib.request.Request(a.url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=10) as r:  # standard library only — works on a fresh Mac
    print(r.status, r.read().decode())
