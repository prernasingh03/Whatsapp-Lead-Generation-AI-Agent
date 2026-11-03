"""The agent workflow: score -> draft -> human approval -> send -> track replies -> follow up."""
import logging
import queue
import threading
import time
from datetime import datetime, timedelta, timezone

from . import ai, db, limits, whatsapp
from .config import Config

log = logging.getLogger("agent")
_last_send = 0.0
_send_lock = threading.Lock()


# ---------------- scoring & outreach ----------------

def score(conn, lead_id):
    lead = db.get_lead(conn, lead_id)
    result = ai.score_lead(lead)
    fields = dict(
        ai_score=result["score"], ai_fit=result["fit"], ai_summary=result["summary"],
        ai_reasons=db.to_json(result["reasons"]),
    )
    if lead["status"] == "new":
        fields["status"] = "scored"
    db.set_lead(conn, lead_id, **fields)
    return result


def create_outreach(conn, lead_id):
    """Draft a first message. Nothing is sent until someone approves it."""
    lead = db.get_lead(conn, lead_id)
    if lead["status"] in ("opted_out", "not_interested"):
        return None
    pending = conn.execute(
        "SELECT id FROM drafts WHERE lead_id = ? AND status = 'pending'", (lead_id,)
    ).fetchone()
    if pending:
        return pending["id"]
    if lead["ai_score"] is None:
        score(conn, lead_id)
        lead = db.get_lead(conn, lead_id)
    body, _engine = ai.draft_outreach(lead)
    return db.add_draft(conn, lead_id, "outreach", body)


# ---------------- approval & sending ----------------

def _template_params(lead, body):
    values = {"name": lead["name"], "city": lead["city"] or "", "category": lead["category"] or "", "draft": body.replace("\n", " ")}
    return [values.get(p, "") for p in Config.WA_TEMPLATE_PARAMS]


def approve_and_send(conn, draft_id, edited_body=None):
    """Approve a draft and send it, if WhatsApp's rules allow. Returns (ok, message)."""
    global _last_send
    d = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if not d or d["status"] != "pending":
        return False, "Draft is not pending."
    body = (edited_body or d["body"]).strip()
    if not body:
        return False, "Message is empty."
    lead = db.get_lead(conn, d["lead_id"])
    allowed, mode, reason = limits.check_send(conn, lead)
    ts = db.now()
    if not allowed:
        conn.execute("UPDATE drafts SET status='blocked', body=?, reason=?, decided_at=? WHERE id=?", (body, reason, ts, draft_id))
        conn.commit()
        return False, reason

    with _send_lock:  # gentle pacing between sends
        wait = Config.MIN_SECONDS_BETWEEN_SENDS - (time.time() - _last_send)
        if wait > 0:
            time.sleep(wait)
        p = whatsapp.provider()
        try:
            if mode == "text":
                wa_id = p.send_text(lead["norm_phone"], body)
            else:
                wa_id = p.send_template(lead["norm_phone"], Config.WA_OUTREACH_TEMPLATE or "mock_template",
                                        Config.WA_TEMPLATE_LANG, _template_params(lead, body))
        except whatsapp.SendError as e:
            conn.execute("UPDATE drafts SET status='failed', body=?, reason=?, decided_at=? WHERE id=?", (body, str(e), ts, draft_id))
            conn.commit()
            return False, str(e)
        _last_send = time.time()

    conn.execute("UPDATE drafts SET status='sent', body=?, reason=?, decided_at=?, sent_at=? WHERE id=?",
                 (body, reason, ts, ts, draft_id))
    conn.execute("INSERT INTO send_log (lead_id, norm_phone, in_window, sent_at) VALUES (?,?,?,?)",
                 (lead["id"], lead["norm_phone"], int(mode == "text"), ts))
    db.add_message(conn, lead["id"], "out", body, wa_message_id=wa_id)
    if lead["status"] in ("new", "scored"):
        db.set_lead(conn, lead["id"], status="contacted")
    if d["kind"] in ("outreach", "followup"):
        _schedule_followup(conn, lead["id"])
    return True, reason


def reject(conn, draft_id):
    conn.execute("UPDATE drafts SET status='rejected', decided_at=? WHERE id=? AND status='pending'", (db.now(), draft_id))
    conn.commit()


# ---------------- incoming messages ----------------

def handle_incoming(conn, phone, text, wa_id=None, profile_name=None):
    """Save an incoming WhatsApp message, classify it, and draft a reply for approval."""
    lead = db.lead_by_phone(conn, phone)
    if not lead:
        # A new person messaged us first — that is an opt-in by definition.
        lead_id, _, _ = db.upsert_lead(conn, {"name": profile_name or f"WhatsApp +{phone}", "phone": phone,
                                              "source": "inbound whatsapp", "opted_in": True})
        lead = db.get_lead(conn, lead_id)
    if not db.add_message(conn, lead["id"], "in", text, wa_message_id=wa_id):
        return None  # duplicate webhook delivery
    conn.execute("UPDATE followups SET status='cancelled' WHERE lead_id=? AND status='scheduled'", (lead["id"],))
    conn.commit()

    lead = db.get_lead(conn, lead["id"])
    if lead["ai_score"] is None:
        score(conn, lead["id"])
        lead = db.get_lead(conn, lead["id"])
    history = conn.execute("SELECT * FROM messages WHERE lead_id=? ORDER BY id", (lead["id"],)).fetchall()
    result = ai.analyse_incoming(lead, history[:-1], text)
    conn.execute("UPDATE messages SET intent=? WHERE lead_id=? AND id=(SELECT MAX(id) FROM messages WHERE lead_id=?)",
                 (result["intent"], lead["id"], lead["id"]))

    status_for = {"opt_out": "opted_out", "not_interested": "not_interested", "interested": "interested"}
    new_status = status_for.get(result["intent"], "replied")
    db.set_lead(conn, lead["id"], status=new_status, opted_in=1)

    if result["intent"] == "opt_out":
        conn.execute("UPDATE drafts SET status='rejected', reason='lead opted out', decided_at=? "
                     "WHERE lead_id=? AND status='pending'", (db.now(), lead["id"]))
        conn.commit()
        return {"lead_id": lead["id"], "intent": "opt_out", "draft_id": None}

    # Replace any older pending draft with the fresh reply.
    conn.execute("UPDATE drafts SET status='rejected', reason='superseded by new reply', decided_at=? "
                 "WHERE lead_id=? AND status='pending'", (db.now(), lead["id"]))
    conn.commit()
    draft_id = db.add_draft(conn, lead["id"], "reply", result["reply"]) if result["reply"] else None
    return {"lead_id": lead["id"], "intent": result["intent"], "draft_id": draft_id}


# ---------------- follow-ups ----------------

def _schedule_followup(conn, lead_id):
    sent = conn.execute("SELECT COUNT(*) FROM drafts WHERE lead_id=? AND kind='followup' AND status='sent'",
                        (lead_id,)).fetchone()[0]
    attempt = sent + 1
    conn.execute("UPDATE followups SET status='cancelled' WHERE lead_id=? AND status='scheduled'", (lead_id,))
    if attempt <= Config.MAX_FOLLOWUPS:
        due = (datetime.now(timezone.utc) + timedelta(hours=Config.FOLLOWUP_AFTER_HOURS)).isoformat(timespec="seconds")
        conn.execute("INSERT INTO followups (lead_id, attempt, due_at, created_at) VALUES (?,?,?,?)",
                     (lead_id, attempt, due, db.now()))
    conn.commit()


def run_due_followups(conn):
    """Draft follow-ups (for approval) for leads that have not replied. Returns count drafted."""
    due = conn.execute(
        "SELECT f.*, l.status AS lead_status FROM followups f JOIN leads l ON l.id = f.lead_id "
        "WHERE f.status='scheduled' AND f.due_at <= ?", (db.now(),)
    ).fetchall()
    n = 0
    for f in due:
        lead = db.get_lead(conn, f["lead_id"])
        replied = lead["last_inbound_at"] and lead["last_outbound_at"] and lead["last_inbound_at"] > lead["last_outbound_at"]
        if lead["status"] in ("opted_out", "not_interested", "interested", "replied") or replied:
            conn.execute("UPDATE followups SET status='cancelled' WHERE id=?", (f["id"],))
            continue
        history = conn.execute("SELECT * FROM messages WHERE lead_id=? ORDER BY id", (lead["id"],)).fetchall()
        body, _ = ai.draft_followup(lead, history, f["attempt"])
        db.add_draft(conn, lead["id"], "followup", body)
        conn.execute("UPDATE followups SET status='drafted' WHERE id=?", (f["id"],))
        n += 1
    conn.commit()
    return n


# ---------------- background worker ----------------
# Local AI on an Intel Mac takes several seconds per call, so slow work runs here
# instead of inside the web request.

class Worker:
    def __init__(self):
        self.q = queue.Queue()
        self.busy = 0
        self.last_error = None
        self._started = False

    def start(self, run_scheduler=True):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._loop, daemon=True).start()
        if run_scheduler:
            threading.Thread(target=self._scheduler, daemon=True).start()

    def submit(self, fn, *args):
        self.q.put((fn, args))

    @property
    def pending(self):
        return self.q.qsize() + self.busy

    def _loop(self):
        conn = db.connect()
        while True:
            fn, args = self.q.get()
            self.busy = 1
            try:
                fn(conn, *args)
            except Exception as e:  # keep the worker alive
                log.exception("job failed")
                self.last_error = f"{fn.__name__}: {e}"
            finally:
                self.busy = 0

    def _scheduler(self):
        while True:
            time.sleep(Config.SCHEDULER_INTERVAL_SECONDS)
            self.submit(run_due_followups)


worker = Worker()
