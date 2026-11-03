"""WhatsApp rules, checked before every send.

Meta's rules (Cloud API):
- You may only message people who opted in to hear from you.
- 24-hour customer-service window: after a person messages you, you can send
  free-form replies for 24 hours. Outside that window, only approved templates.
- Messaging limit: the number of unique people you can message OUTSIDE a window
  in a rolling 24 hours. New business portfolios start at 250
  (then 2,000 / 10,000 / 100,000 / unlimited).
"""
from datetime import datetime, timedelta, timezone

from .config import Config


def _parse(ts):
    return datetime.fromisoformat(ts) if ts else None


def in_service_window(lead, at=None):
    at = at or datetime.now(timezone.utc)
    last_in = _parse(lead["last_inbound_at"])
    return bool(last_in and at - last_in < timedelta(hours=24))


def window_closes_at(lead):
    last_in = _parse(lead["last_inbound_at"])
    return (last_in + timedelta(hours=24)) if last_in else None


def effective_limit():
    return int(Config.DAILY_NEW_CONTACT_LIMIT * Config.SAFETY_MARGIN)


def contacts_used_24h(conn):
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    return conn.execute(
        "SELECT COUNT(DISTINCT norm_phone) FROM send_log WHERE in_window = 0 AND sent_at > ?", (since,)
    ).fetchone()[0]


def check_send(conn, lead):
    """Return (allowed, mode, reason). mode is 'text' (in window) or 'template'."""
    if lead["status"] == "opted_out":
        return False, None, "Lead opted out — never message again."
    if not lead["norm_phone"]:
        return False, None, "No valid phone number."
    if in_service_window(lead):
        return True, "text", "Inside 24h window — free-form reply allowed."

    if Config.REQUIRE_OPT_IN and not lead["opted_in"]:
        return False, None, "No opt-in recorded. WhatsApp only allows messaging people who agreed to hear from you."
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    already = conn.execute(
        "SELECT 1 FROM send_log WHERE norm_phone = ? AND in_window = 0 AND sent_at > ? LIMIT 1",
        (lead["norm_phone"], since),
    ).fetchone()
    used = contacts_used_24h(conn)
    if not already and used >= effective_limit():
        return False, None, f"Daily limit reached ({used}/{effective_limit()} unique contacts in 24h)."
    if Config.WHATSAPP_PROVIDER == "cloud" and not Config.WA_OUTREACH_TEMPLATE:
        return False, None, "Outside 24h window: Meta requires an approved template. Set WA_OUTREACH_TEMPLATE."
    return True, "template", "Outside 24h window — sent as template message."


def status(conn):
    used = contacts_used_24h(conn)
    lim = effective_limit()
    return {
        "provider": Config.WHATSAPP_PROVIDER,
        "tier_limit": Config.DAILY_NEW_CONTACT_LIMIT,
        "effective_limit": lim,
        "used_24h": used,
        "remaining": max(0, lim - used),
        "require_opt_in": Config.REQUIRE_OPT_IN,
        "template": Config.WA_OUTREACH_TEMPLATE or None,
    }
