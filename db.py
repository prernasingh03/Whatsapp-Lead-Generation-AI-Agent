"""SQLite lead database: schema, normalisation and duplicate detection."""
import json
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlparse

from .config import Config

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    category        TEXT,
    address         TEXT,
    city            TEXT,
    phone           TEXT,
    email           TEXT,
    website         TEXT,
    rating          REAL,
    source          TEXT,
    notes           TEXT,
    norm_name       TEXT,
    norm_phone      TEXT,
    domain          TEXT,
    ai_score        INTEGER,
    ai_summary      TEXT,
    ai_reasons      TEXT,
    ai_fit          TEXT,
    status          TEXT NOT NULL DEFAULT 'new',
    opted_in        INTEGER NOT NULL DEFAULT 0,
    duplicate_hits  INTEGER NOT NULL DEFAULT 0,
    last_inbound_at TEXT,
    last_outbound_at TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_leads_phone  ON leads(norm_phone);
CREATE INDEX IF NOT EXISTS ix_leads_domain ON leads(domain);
CREATE INDEX IF NOT EXISTS ix_leads_name   ON leads(norm_name, city);

CREATE TABLE IF NOT EXISTS messages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id       INTEGER NOT NULL REFERENCES leads(id),
    direction     TEXT NOT NULL CHECK (direction IN ('in','out')),
    body          TEXT NOT NULL,
    wa_message_id TEXT,
    intent        TEXT,
    created_at    TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_messages_wa ON messages(wa_message_id) WHERE wa_message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS drafts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id     INTEGER NOT NULL REFERENCES leads(id),
    kind        TEXT NOT NULL CHECK (kind IN ('outreach','reply','followup')),
    body        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','approved','rejected','sent','blocked','failed')),
    reason      TEXT,
    created_at  TEXT NOT NULL,
    decided_at  TEXT,
    sent_at     TEXT
);

CREATE TABLE IF NOT EXISTS followups (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id    INTEGER NOT NULL REFERENCES leads(id),
    attempt    INTEGER NOT NULL,
    due_at     TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','drafted','cancelled')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS send_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id     INTEGER NOT NULL,
    norm_phone  TEXT NOT NULL,
    in_window   INTEGER NOT NULL,
    sent_at     TEXT NOT NULL
);
"""

_lock = threading.Lock()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path=None):
    conn = sqlite3.connect(path or Config.DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    conn.commit()


# ---------- normalisation (used for duplicate detection) ----------

_SUFFIXES = r"\b(pvt|private|ltd|limited|llp|inc|co|company|the|and|&)\b"


def norm_name(name):
    # "Green Leaf Café" and "Green Leaf Cafe" should match
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^\w\s&]", " ", s)
    s = re.sub(_SUFFIXES, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_phone(phone, cc=None):
    """Return digits with country code, e.g. '919811122233', or None."""
    cc = cc or Config.DEFAULT_COUNTRY_CODE
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return None
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):  # local trunk prefix, e.g. 09811122233
        digits = digits[1:]
    if len(digits) == 10:
        digits = cc + digits
    return digits if 10 <= len(digits) <= 15 else None


def domain_of(url):
    if not url:
        return None
    if "://" not in url:
        url = "http://" + url
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else (host or None)


def find_duplicate(conn, lead):
    """A lead is a duplicate if phone, website domain, email, or name+city match."""
    p = norm_phone(lead.get("phone"))
    d = domain_of(lead.get("website"))
    e = (lead.get("email") or "").strip().lower() or None
    n = norm_name(lead.get("name"))
    c = (lead.get("city") or "").strip().lower()
    checks = []
    if p:
        checks.append(("norm_phone = ?", p, "same phone"))
    if d:
        checks.append(("domain = ?", d, "same website"))
    if e:
        checks.append(("lower(email) = ?", e, "same email"))
    for clause, val, why in checks:
        row = conn.execute(f"SELECT * FROM leads WHERE {clause} LIMIT 1", (val,)).fetchone()
        if row:
            return row, why
    if n and c:
        row = conn.execute(
            "SELECT * FROM leads WHERE norm_name = ? AND lower(city) = ? LIMIT 1", (n, c)
        ).fetchone()
        if row:
            return row, "same name and city"
    return None, None


FIELDS = ("name", "category", "address", "city", "phone", "email", "website", "rating", "source", "notes")


def upsert_lead(conn, lead):
    """Insert a lead, or merge it into an existing duplicate.

    Returns (lead_id, created: bool, duplicate_reason or None).
    """
    lead = {k: (lead.get(k) if lead.get(k) not in ("",) else None) for k in FIELDS} | {
        "opted_in": int(bool(lead.get("opted_in")))
    }
    if not lead.get("name"):
        raise ValueError("lead needs a name")
    with _lock:
        existing, why = find_duplicate(conn, lead)
        ts = now()
        if existing:
            # Fill gaps only — never overwrite data we already have.
            updates = {k: v for k, v in lead.items() if k in FIELDS and v is not None and existing[k] in (None, "")}
            if lead["opted_in"] and not existing["opted_in"]:
                updates["opted_in"] = 1
            sets = ", ".join(f"{k} = ?" for k in updates)
            params = list(updates.values())
            sql = "UPDATE leads SET duplicate_hits = duplicate_hits + 1, updated_at = ?"
            if sets:
                sql += ", " + sets
            conn.execute(sql + " WHERE id = ?", [ts, *params, existing["id"]])
            _refresh_norm(conn, existing["id"])
            conn.commit()
            return existing["id"], False, why
        cur = conn.execute(
            f"INSERT INTO leads ({', '.join(FIELDS)}, opted_in, norm_name, norm_phone, domain, created_at, updated_at)"
            f" VALUES ({', '.join('?' * (len(FIELDS) + 6))})",
            [lead[k] for k in FIELDS]
            + [lead["opted_in"], norm_name(lead["name"]), norm_phone(lead.get("phone")), domain_of(lead.get("website")), ts, ts],
        )
        conn.commit()
        return cur.lastrowid, True, None


def _refresh_norm(conn, lead_id):
    r = conn.execute("SELECT name, phone, website FROM leads WHERE id = ?", (lead_id,)).fetchone()
    conn.execute(
        "UPDATE leads SET norm_name = ?, norm_phone = ?, domain = ? WHERE id = ?",
        (norm_name(r["name"]), norm_phone(r["phone"]), domain_of(r["website"]), lead_id),
    )


def get_lead(conn, lead_id):
    return conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()


def lead_by_phone(conn, phone):
    return conn.execute("SELECT * FROM leads WHERE norm_phone = ?", (norm_phone(phone),)).fetchone()


def set_lead(conn, lead_id, **fields):
    fields["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE leads SET {sets} WHERE id = ?", [*fields.values(), lead_id])
    conn.commit()


def add_message(conn, lead_id, direction, body, wa_message_id=None, intent=None):
    try:
        conn.execute(
            "INSERT INTO messages (lead_id, direction, body, wa_message_id, intent, created_at) VALUES (?,?,?,?,?,?)",
            (lead_id, direction, body, wa_message_id, intent, now()),
        )
    except sqlite3.IntegrityError:
        conn.rollback()  # release the write lock
        return False  # webhook delivered the same message twice
    col = "last_inbound_at" if direction == "in" else "last_outbound_at"
    conn.execute(f"UPDATE leads SET {col} = ?, updated_at = ? WHERE id = ?", (now(), now(), lead_id))
    conn.commit()
    return True


def add_draft(conn, lead_id, kind, body):
    cur = conn.execute(
        "INSERT INTO drafts (lead_id, kind, body, created_at) VALUES (?,?,?,?)", (lead_id, kind, body, now())
    )
    conn.commit()
    return cur.lastrowid


def to_json(v):
    return json.dumps(v, ensure_ascii=False)
