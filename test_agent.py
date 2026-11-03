"""End-to-end tests. Uses a fake Ollama server so no model download is needed.

Run:  python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import agent, create_app, db, finder, limits  # noqa: E402
from app.config import Config  # noqa: E402

CALLS = []


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"models": [{"name": "llama3.2:latest"}]})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        CALLS.append(req)
        system = req["messages"][0]["content"]
        user = req["messages"][1]["content"]
        if "decide how likely" in system:
            no_site = "website:" not in user
            content = json.dumps({"score": 82 if no_site else 45, "fit": "high" if no_site else "medium",
                                  "summary": "Local business that relies on phone bookings.",
                                  "reasons": ["no website", "good rating"] if no_site else ["already online"]})
        elif "Classify" in system:
            latest = user.rsplit("Latest message from them:", 1)[1].lower()
            intent = "not_interested" if "not interested" in latest else "interested"
            content = "Here you go: " + json.dumps({"intent": intent, "reply": "Great! When can we call you?"})
        elif "follow-up" in system:
            content = "Just checking in — would a quick call help?"
        else:
            content = 'Message: "Hi Sharma Dental team! Saw your clinic in Okhla — want online booking?"'
        self._send({"message": {"role": "assistant", "content": content}})


def start_fake_ollama():
    srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class AgentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = start_fake_ollama()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        Config.DB_PATH = os.path.join(self.tmp, "t.db")
        Config.OLLAMA_URL = f"http://127.0.0.1:{self.srv.server_port}"
        Config.OLLAMA_MODEL = "llama3.2"
        Config.WHATSAPP_PROVIDER = "mock"
        Config.MIN_SECONDS_BETWEEN_SENDS = 0
        Config.DAILY_NEW_CONTACT_LIMIT = 250
        Config.SAFETY_MARGIN = 0.8
        Config.REQUIRE_OPT_IN = True
        Config.WA_APP_SECRET = ""
        self.app = create_app(start_worker=False)
        self.client = self.app.test_client()
        self.conn = db.connect()
        # run background jobs inline so tests are deterministic
        self._orig_submit = agent.worker.submit
        def inline(fn, *args):
            c = db.connect()
            try:
                return fn(c, *args)
            finally:
                c.close()
        agent.worker.submit = inline

    def tearDown(self):
        agent.worker.submit = self._orig_submit
        self.conn.close()

    def _import_sample(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_data", "leads.csv")) as f:
            return finder.import_leads(self.conn, finder.parse_csv(f.read()), source="csv")

    def _lead(self, name):
        return self.conn.execute("SELECT * FROM leads WHERE name=?", (name,)).fetchone()

    # ---- lead database & duplicates ----
    def test_phone_normalisation(self):
        for raw in ("+91 98111 22233", "09811122233", "9811122233", "0091-98111-22233", "+91-981-112-2233"):
            self.assertEqual(db.norm_phone(raw), "919811122233", raw)
        self.assertIsNone(db.norm_phone("123"))
        self.assertEqual(db.domain_of("http://www.Kumar-Electronics.example.com/shop"), "kumar-electronics.example.com")

    def test_import_and_duplicates(self):
        s = self._import_sample()
        self.assertEqual(s["added"], 8)
        self.assertEqual(s["duplicates"], 2)
        reasons = {d["reason"] for d in s["duplicate_details"]}
        self.assertEqual(reasons, {"same phone", "same name and city"})
        sharma = self._lead("Sharma Dental Care")
        self.assertEqual(sharma["email"], "sharmadental@example.com")  # gap filled from duplicate
        self.assertEqual(sharma["duplicate_hits"], 1)
        # re-importing the whole file adds nothing new
        s2 = self._import_sample()
        self.assertEqual(s2["added"], 0)
        self.assertEqual(s2["duplicates"], 10)

    # ---- AI scoring & drafting ----
    def test_scoring_with_ollama_and_fallback(self):
        self._import_sample()
        lid = self._lead("Sharma Dental Care")["id"]
        r = agent.score(self.conn, lid)
        self.assertEqual((r["score"], r["fit"], r["engine"]), (82, "high", "llama3.2"))
        self.assertEqual(self._lead("Sharma Dental Care")["status"], "scored")
        Config.OLLAMA_URL = "http://127.0.0.1:9"  # nothing listening
        r2 = agent.score(self.conn, self._lead("Urban Fit Gym")["id"])
        self.assertEqual(r2["engine"], "fallback")
        self.assertTrue(0 <= r2["score"] <= 100)

    def test_outreach_approval_and_limits(self):
        self._import_sample()
        sharma = self._lead("Sharma Dental Care")
        did = agent.create_outreach(self.conn, sharma["id"])
        d = self.conn.execute("SELECT * FROM drafts WHERE id=?", (did,)).fetchone()
        self.assertEqual(d["status"], "pending")
        self.assertTrue(d["body"].startswith("Hi Sharma Dental team"))  # "Message:" prefix and quotes stripped
        self.assertEqual(agent.create_outreach(self.conn, sharma["id"]), did)  # no double drafts

        ok, msg = agent.approve_and_send(self.conn, did, "Hi! Edited by me.")
        self.assertTrue(ok, msg)
        self.assertEqual(self._lead("Sharma Dental Care")["status"], "contacted")
        out = self.conn.execute("SELECT * FROM messages WHERE lead_id=?", (sharma["id"],)).fetchall()
        self.assertEqual(out[-1]["body"], "Hi! Edited by me.")
        self.assertEqual(limits.contacts_used_24h(self.conn), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM followups WHERE lead_id=? AND status='scheduled'",
                                           (sharma["id"],)).fetchone()[0], 1)

        # not opted in -> blocked
        gym = self._lead("Urban Fit Gym")
        ok, msg = agent.approve_and_send(self.conn, agent.create_outreach(self.conn, gym["id"]))
        self.assertFalse(ok)
        self.assertIn("opt-in", msg)

        # daily limit reached -> blocked
        Config.DAILY_NEW_CONTACT_LIMIT, Config.SAFETY_MARGIN = 1, 1.0
        cafe = self._lead("Green Leaf Cafe")
        ok, msg = agent.approve_and_send(self.conn, agent.create_outreach(self.conn, cafe["id"]))
        self.assertFalse(ok)
        self.assertIn("Daily limit", msg)

    def test_cloud_requires_template_outside_window(self):
        self._import_sample()
        Config.WHATSAPP_PROVIDER = "cloud"
        Config.WA_OUTREACH_TEMPLATE = ""
        allowed, _, reason = limits.check_send(self.conn, self._lead("Glow Beauty Salon"))
        self.assertFalse(allowed)
        self.assertIn("template", reason)

    # ---- incoming messages via the real webhook ----
    def _webhook(self, phone, text, wid):
        payload = {"entry": [{"changes": [{"value": {
            "contacts": [{"wa_id": phone, "profile": {"name": "Dr Sharma"}}],
            "messages": [{"from": phone, "id": wid, "type": "text", "text": {"body": text}}]}}]}]}
        return self.client.post("/webhook", json=payload)

    def test_incoming_reply_flow(self):
        self._import_sample()
        sharma = self._lead("Sharma Dental Care")
        agent.approve_and_send(self.conn, agent.create_outreach(self.conn, sharma["id"]))
        self.assertEqual(limits.contacts_used_24h(self.conn), 1)

        r = self._webhook("919811122233", "Yes interested, what is the price?", "wamid.1")
        self.assertEqual(r.get_json(), {"received": 1})
        self._webhook("919811122233", "Yes interested, what is the price?", "wamid.1")  # duplicate delivery ignored
        lead = self._lead("Sharma Dental Care")
        self.assertEqual(lead["status"], "interested")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM messages WHERE direction='in'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM followups WHERE status='scheduled'").fetchone()[0], 0)
        reply = self.conn.execute("SELECT * FROM drafts WHERE kind='reply' AND status='pending'").fetchone()
        self.assertEqual(reply["body"], "Great! When can we call you?")
        allowed, mode, _ = limits.check_send(self.conn, lead)
        self.assertEqual((allowed, mode), (True, "text"))  # inside 24h window
        ok, _ = agent.approve_and_send(self.conn, reply["id"])
        self.assertTrue(ok)
        self.assertEqual(limits.contacts_used_24h(self.conn), 1)  # window replies don't use the limit

    def test_unknown_sender_becomes_lead(self):
        self._webhook("919000011111", "Hi, I'm interested in your services", "wamid.new")
        lead = db.lead_by_phone(self.conn, "919000011111")
        self.assertEqual(lead["name"], "Dr Sharma")
        self.assertEqual(lead["opted_in"], 1)
        self.assertIsNotNone(lead["ai_score"])

    def test_opt_out(self):
        self._import_sample()
        glow = self._lead("Glow Beauty Salon")
        agent.create_outreach(self.conn, glow["id"])
        self._webhook(glow["norm_phone"], "STOP", "wamid.stop")
        glow = self._lead("Glow Beauty Salon")
        self.assertEqual(glow["status"], "opted_out")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM drafts WHERE lead_id=? AND status='pending'",
                                           (glow["id"],)).fetchone()[0], 0)
        self.assertFalse(limits.check_send(self.conn, glow)[0])
        self.assertIsNone(agent.create_outreach(self.conn, glow["id"]))
        # a normal sentence containing "stop" is not an opt-out
        from app import ai
        self.assertNotEqual(ai.analyse_incoming(glow, [], "Do you have a bus stop nearby?")["intent"], "opt_out")

    # ---- follow-ups ----
    def test_followups(self):
        self._import_sample()
        royal = self._lead("Royal Realty Pvt Ltd")
        agent.approve_and_send(self.conn, agent.create_outreach(self.conn, royal["id"]))
        self.client.post("/followups/run", data={"force": "1"})
        f = self.conn.execute("SELECT * FROM drafts WHERE lead_id=? AND kind='followup'", (royal["id"],)).fetchone()
        self.assertEqual(f["body"], "Just checking in — would a quick call help?")
        agent.approve_and_send(self.conn, f["id"])
        nxt = self.conn.execute("SELECT attempt FROM followups WHERE lead_id=? AND status='scheduled'", (royal["id"],)).fetchone()
        self.assertEqual(nxt["attempt"], 2)

    # ---- webhook security & pages ----
    def test_webhook_verify_and_signature(self):
        Config.WA_VERIFY_TOKEN = "abc"
        r = self.client.get("/webhook?hub.mode=subscribe&hub.verify_token=abc&hub.challenge=42")
        self.assertEqual((r.status_code, r.data), (200, b"42"))
        self.assertEqual(self.client.get("/webhook?hub.mode=subscribe&hub.verify_token=no&hub.challenge=1").status_code, 403)
        Config.WA_APP_SECRET = "s3cret"
        self.assertEqual(self._webhook("919000011111", "hi", "wamid.x").status_code, 401)

    def test_cloud_mode_rejects_unsigned_webhook_without_secret(self):
        Config.WHATSAPP_PROVIDER = "cloud"
        Config.WA_APP_SECRET = ""
        self.assertEqual(self._webhook("919000011111", "hi", "wamid.y").status_code, 401)

    def test_pages_render(self):
        self._import_sample()
        lid = self._lead("Sharma Dental Care")["id"]
        agent.score(self.conn, lid)
        agent.create_outreach(self.conn, lid)
        for url in ("/", "/leads", f"/leads/{lid}", "/review", "/followups", "/limits", "/api/status"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        with open(os.path.join(os.path.dirname(__file__), "..", "sample_data", "leads.csv"), "rb") as f:
            r = self.client.post("/leads/import", data={"file": (f, "leads.csv")}, follow_redirects=True)
        self.assertIn(b"merged 10 duplicates", r.data)


if __name__ == "__main__":
    unittest.main()
