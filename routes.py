import json

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import agent, db, finder, limits, ollama_client, whatsapp
from .agent import worker
from .config import Config

bp = Blueprint("main", __name__)

STATUSES = ("new", "scored", "contacted", "replied", "interested", "not_interested", "opted_out")


@bp.app_context_processor
def _globals():
    return {"jobs_pending": worker.pending, "provider": Config.WHATSAPP_PROVIDER, "model": Config.OLLAMA_MODEL,
            "last_error": worker.last_error}


@bp.app_template_filter("reasons")
def _reasons(v):
    try:
        return json.loads(v or "[]")
    except ValueError:
        return []


@bp.app_template_filter("short")
def _short(ts):
    return (ts or "")[:16].replace("T", " ")


# ---------------- dashboard ----------------

@bp.get("/")
def dashboard():
    c = g.db
    stats = {s: c.execute("SELECT COUNT(*) FROM leads WHERE status=?", (s,)).fetchone()[0] for s in STATUSES}
    stats["total"] = sum(stats[s] for s in STATUSES)
    stats["dupes"] = c.execute("SELECT COALESCE(SUM(duplicate_hits),0) FROM leads").fetchone()[0]
    stats["pending"] = c.execute("SELECT COUNT(*) FROM drafts WHERE status='pending'").fetchone()[0]
    stats["sent"] = c.execute("SELECT COUNT(*) FROM drafts WHERE status='sent'").fetchone()[0]
    stats["replies"] = c.execute("SELECT COUNT(*) FROM messages WHERE direction='in'").fetchone()[0]
    stats["followups"] = c.execute("SELECT COUNT(*) FROM followups WHERE status='scheduled'").fetchone()[0]
    stats["fit"] = {f: c.execute("SELECT COUNT(*) FROM leads WHERE ai_fit=?", (f,)).fetchone()[0] for f in ("high", "medium", "low")}
    top = c.execute("SELECT * FROM leads WHERE ai_score IS NOT NULL AND status NOT IN ('opted_out','not_interested') "
                    "ORDER BY ai_score DESC LIMIT 6").fetchall()
    recent = c.execute("SELECT m.*, l.name FROM messages m JOIN leads l ON l.id=m.lead_id "
                       "WHERE m.direction='in' ORDER BY m.id DESC LIMIT 6").fetchall()
    ai_up = ollama_client.is_up()
    have = ollama_client.models() if ai_up else []
    model_ok = any(m == Config.OLLAMA_MODEL or m.startswith(Config.OLLAMA_MODEL + ":") for m in have)
    return render_template("dashboard.html", s=stats, top=top, recent=recent, ai_up=ai_up, model_ok=model_ok,
                           lim=limits.status(c))


# ---------------- leads ----------------

@bp.get("/leads")
def leads():
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    sql, params = "SELECT * FROM leads WHERE 1=1", []
    if status:
        sql += " AND status=?"
        params.append(status)
    if q:
        sql += " AND (name LIKE ? OR city LIKE ? OR category LIKE ? OR phone LIKE ?)"
        params += [f"%{q}%"] * 4
    sql += " ORDER BY ai_score IS NULL, ai_score DESC, id DESC LIMIT 500"
    rows = g.db.execute(sql, params).fetchall()
    return render_template("leads.html", leads=rows, status=status, q=q, statuses=STATUSES,
                           categories=list(finder.CATEGORIES))


@bp.post("/leads/import")
def import_csv():
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a CSV file first.", "error")
        return redirect(url_for("main.leads"))
    rows = finder.parse_csv(f.read().decode("utf-8-sig", errors="replace"))
    s = finder.import_leads(g.db, rows, source="csv: " + f.filename)
    _queue_unscored() if request.form.get("autoscore") else None
    flash(f"Imported {s['added']} new leads, merged {s['duplicates']} duplicates, skipped {s['skipped']} rows without a name.")
    for d in s["duplicate_details"][:10]:
        flash(f"Duplicate: “{d['name']}” matched lead #{d['matched_lead']} ({d['reason']})", "dupe")
    return redirect(url_for("main.leads"))


@bp.post("/leads/find")
def find():
    category, city = request.form.get("category", ""), request.form.get("city", "").strip()
    try:
        found = finder.find_businesses(category, city, int(request.form.get("limit", 40)))
    except Exception as e:  # network / bad input
        flash(f"Search failed: {e}", "error")
        return redirect(url_for("main.leads"))
    s = finder.import_leads(g.db, found)
    with_phone = sum(1 for x in found if x.get("phone"))
    _queue_unscored() if request.form.get("autoscore") else None
    flash(f"Found {len(found)} {category} businesses in {city} ({with_phone} with a phone). "
          f"Added {s['added']}, merged {s['duplicates']} duplicates.")
    return redirect(url_for("main.leads"))


@bp.post("/leads/add")
def add_lead():
    data = {k: request.form.get(k, "").strip() for k in db.FIELDS if k != "rating"}
    data["opted_in"] = bool(request.form.get("opted_in"))
    data["source"] = data.get("source") or "manual"
    if not data.get("name"):
        flash("Name is required.", "error")
        return redirect(url_for("main.leads"))
    lead_id, created, why = db.upsert_lead(g.db, data)
    flash("Lead added." if created else f"Duplicate of lead #{lead_id} ({why}) — merged new details into it.",
          None if created else "dupe")
    return redirect(url_for("main.lead", lead_id=lead_id))


def _queue_unscored():
    ids = [r[0] for r in g.db.execute("SELECT id FROM leads WHERE ai_score IS NULL").fetchall()]
    for i in ids:
        worker.submit(agent.score, i)
    return len(ids)


@bp.post("/leads/score-all")
def score_all():
    n = _queue_unscored()
    flash(f"Scoring {n} leads with {Config.OLLAMA_MODEL} in the background." if n else "All leads are already scored.")
    return redirect(request.referrer or url_for("main.leads"))


@bp.get("/leads/<int:lead_id>")
def lead(lead_id):
    row = db.get_lead(g.db, lead_id) or abort(404)
    msgs = g.db.execute("SELECT * FROM messages WHERE lead_id=? ORDER BY id", (lead_id,)).fetchall()
    drafts = g.db.execute("SELECT * FROM drafts WHERE lead_id=? ORDER BY id DESC", (lead_id,)).fetchall()
    fups = g.db.execute("SELECT * FROM followups WHERE lead_id=? ORDER BY id DESC", (lead_id,)).fetchall()
    allowed, mode, reason = limits.check_send(g.db, row)
    return render_template("lead.html", l=row, msgs=msgs, drafts=drafts, fups=fups,
                           window=limits.in_service_window(row), closes=limits.window_closes_at(row),
                           can_send=allowed, send_reason=reason)


@bp.post("/leads/<int:lead_id>/<action>")
def lead_action(lead_id, action):
    db.get_lead(g.db, lead_id) or abort(404)
    if action == "score":
        worker.submit(agent.score, lead_id)
        flash("Scoring in the background…")
    elif action == "draft":
        worker.submit(agent.create_outreach, lead_id)
        flash("Writing an outreach draft in the background… it will appear in Review.")
    elif action == "optin":
        db.set_lead(g.db, lead_id, opted_in=1)
        flash("Marked as opted in.")
    elif action == "optout":
        db.set_lead(g.db, lead_id, status="opted_out")
        g.db.execute("UPDATE followups SET status='cancelled' WHERE lead_id=? AND status='scheduled'", (lead_id,))
        g.db.commit()
        flash("Marked as opted out. No more messages will be sent.")
    elif action == "simulate":
        text = request.form.get("text", "").strip()
        if text:
            phone = db.get_lead(g.db, lead_id)["norm_phone"]
            if not phone:
                flash("Lead has no valid phone number.", "error")
            else:
                worker.submit(agent.handle_incoming, phone, text)
                flash("Simulated incoming message — AI is reading it…")
    else:
        abort(404)
    return redirect(url_for("main.lead", lead_id=lead_id))


# ---------------- review & approval ----------------

@bp.get("/review")
def review():
    rows = g.db.execute(
        "SELECT d.*, l.name, l.city, l.category, l.ai_score, l.ai_fit, l.norm_phone, l.status AS lead_status, "
        "l.opted_in, l.last_inbound_at, l.id AS lid FROM drafts d JOIN leads l ON l.id=d.lead_id "
        "WHERE d.status='pending' ORDER BY d.kind='reply' DESC, l.ai_score DESC"
    ).fetchall()
    items = []
    for r in rows:
        allowed, mode, reason = limits.check_send(g.db, db.get_lead(g.db, r["lid"]))
        last_in = g.db.execute("SELECT body FROM messages WHERE lead_id=? AND direction='in' ORDER BY id DESC LIMIT 1",
                               (r["lid"],)).fetchone()
        items.append({"d": r, "allowed": allowed, "mode": mode, "reason": reason, "last_in": last_in["body"] if last_in else None})
    recent = g.db.execute("SELECT d.*, l.name FROM drafts d JOIN leads l ON l.id=d.lead_id "
                          "WHERE d.status!='pending' ORDER BY d.decided_at DESC LIMIT 15").fetchall()
    return render_template("review.html", items=items, recent=recent, lim=limits.status(g.db))


@bp.post("/review/draft-top")
def draft_top():
    min_score = int(request.form.get("min_score", 60))
    n_max = int(request.form.get("count", 10))
    ids = [r[0] for r in g.db.execute(
        "SELECT id FROM leads WHERE ai_score >= ? AND status IN ('new','scored') AND norm_phone IS NOT NULL "
        "AND id NOT IN (SELECT lead_id FROM drafts WHERE status IN ('pending','sent')) "
        "ORDER BY ai_score DESC LIMIT ?", (min_score, n_max)).fetchall()]
    for i in ids:
        worker.submit(agent.create_outreach, i)
    flash(f"Writing {len(ids)} personalised drafts (score ≥ {min_score}) in the background." if ids
          else "No scored leads with a phone number match. Score leads first or lower the minimum.")
    return redirect(url_for("main.review"))


@bp.post("/drafts/<int:draft_id>/approve")
def approve(draft_id):
    ok, msg = agent.approve_and_send(g.db, draft_id, request.form.get("body"))
    flash(("Sent ✓ " if ok else "Not sent: ") + msg, None if ok else "error")
    return redirect(request.referrer or url_for("main.review"))


@bp.post("/drafts/<int:draft_id>/reject")
def reject(draft_id):
    agent.reject(g.db, draft_id)
    flash("Draft rejected.")
    return redirect(request.referrer or url_for("main.review"))


# ---------------- follow-ups & limits ----------------

@bp.get("/followups")
def followups():
    rows = g.db.execute("SELECT f.*, l.name, l.status AS lead_status FROM followups f JOIN leads l ON l.id=f.lead_id "
                        "ORDER BY f.status='scheduled' DESC, f.due_at LIMIT 300").fetchall()
    return render_template("followups.html", rows=rows, after=Config.FOLLOWUP_AFTER_HOURS, max=Config.MAX_FOLLOWUPS)


@bp.post("/followups/run")
def followups_run():
    if request.form.get("force"):  # testing helper: make everything due now
        g.db.execute("UPDATE followups SET due_at=? WHERE status='scheduled'", (db.now(),))
        g.db.commit()
    worker.submit(agent.run_due_followups)
    flash("Checking due follow-ups… new drafts will appear in Review.")
    return redirect(url_for("main.followups"))


@bp.get("/limits")
def limits_page():
    return render_template("limits.html", lim=limits.status(g.db), cfg=Config)


# ---------------- WhatsApp webhook ----------------

@bp.get("/webhook")
def webhook_verify():
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == Config.WA_VERIFY_TOKEN:
        return request.args.get("hub.challenge", ""), 200
    return "forbidden", 403


@bp.post("/webhook")
def webhook():
    if not whatsapp.verify_signature(request.get_data(), request.headers.get("X-Hub-Signature-256")):
        return "bad signature", 401
    payload = request.get_json(silent=True) or {}
    n = 0
    for m in whatsapp.parse_webhook(payload):
        worker.submit(agent.handle_incoming, m["phone"], m["text"], m["wa_id"], m["profile_name"])
        n += 1
    return jsonify({"received": n}), 200  # answer Meta fast; AI work runs in the background


@bp.get("/api/status")
def api_status():
    return jsonify({"ollama_up": ollama_client.is_up(), "model": Config.OLLAMA_MODEL, "jobs_pending": worker.pending,
                    "limits": limits.status(g.db), "last_error": worker.last_error})
