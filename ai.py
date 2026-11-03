"""Everything the local AI does: score leads, draft outreach, read replies, draft follow-ups.

Each function tries Ollama first. If Ollama is not running, a simple rule-based
fallback is used so the app keeps working; those results are marked "fallback".
"""
import re

from . import ollama_client
from .config import Config

INTENTS = ("interested", "question", "not_interested", "opt_out", "other")


def _business_context():
    return (
        f"You work for {Config.BUSINESS_NAME}. Offer: {Config.BUSINESS_OFFER} "
        f"Ideal customer: {Config.TARGET_CUSTOMER}"
    )


def _lead_text(lead):
    keys = ("name", "category", "address", "city", "phone", "email", "website", "rating", "notes")
    return "\n".join(f"{k}: {lead[k]}" for k in keys if lead[k] not in (None, ""))


def _clean_message(text, limit=700):
    text = (text or "").strip()
    text = re.sub(r"^(here'?s (the|a|your) )?(whatsapp )?(message|draft|reply)\s*:\s*", "", text, flags=re.I)
    return text.strip().strip('"“”').strip()[:limit]


# ---------------- scoring ----------------

def score_lead(lead):
    """Return dict(score 0-100, fit, summary, reasons[list], engine)."""
    system = (
        _business_context()
        + "\nYou analyse a local business and decide how likely it is to buy our offer. "
        "Reply ONLY with JSON: {\"score\": 0-100 integer, \"fit\": \"high\"|\"medium\"|\"low\", "
        "\"summary\": one sentence about the business, \"reasons\": [up to 3 short reasons]}"
    )
    try:
        out = ollama_client.chat(system, "Business details:\n" + _lead_text(lead), json_mode=True, temperature=0.1)
        score = max(0, min(100, int(float(out.get("score", 0)))))
        fit = str(out.get("fit", "")).lower()
        if fit not in ("high", "medium", "low"):
            fit = "high" if score >= 70 else "medium" if score >= 40 else "low"
        reasons = out.get("reasons") or []
        if isinstance(reasons, str):
            reasons = [reasons]
        return {
            "score": score,
            "fit": fit,
            "summary": str(out.get("summary", ""))[:300],
            "reasons": [str(r)[:120] for r in reasons][:3],
            "engine": Config.OLLAMA_MODEL,
        }
    except (ollama_client.OllamaError, ValueError, TypeError):
        return _fallback_score(lead)


def _fallback_score(lead):
    score, reasons = 30, []
    if lead["phone"]:
        score += 20
        reasons.append("has a phone number (reachable on WhatsApp)")
    if not lead["website"]:
        score += 25
        reasons.append("no website — clear need")
    else:
        reasons.append("already has a website")
    if lead["rating"] and float(lead["rating"]) >= 4:
        score += 10
        reasons.append("good customer rating")
    score = min(score, 100)
    return {
        "score": score,
        "fit": "high" if score >= 70 else "medium" if score >= 40 else "low",
        "summary": f"{lead['name']} — {lead['category'] or 'business'} in {lead['city'] or 'unknown city'}.",
        "reasons": reasons[:3],
        "engine": "fallback",
    }


# ---------------- outreach ----------------

def draft_outreach(lead):
    system = (
        _business_context()
        + "\nWrite ONE short, friendly WhatsApp message to this business owner. "
        "Rules: under 60 words, mention something specific about their business, "
        "one clear question at the end, no emojis spam, no fake claims, no links. "
        "Output only the message text."
    )
    user = "Business:\n" + _lead_text(lead)
    if lead["ai_summary"]:
        user += f"\nAnalysis: {lead['ai_summary']}"
    try:
        return _clean_message(ollama_client.chat(system, user, temperature=0.6)), Config.OLLAMA_MODEL
    except ollama_client.OllamaError:
        cat = (lead["category"] or "business").lower()
        return (
            f"Hi {lead['name']} team! I came across your {cat} in {lead['city'] or 'your area'}. "
            f"{Config.BUSINESS_OFFER} Would you be open to a quick 10-minute call this week?",
            "fallback",
        )


# ---------------- incoming messages ----------------

_OPT_OUT = re.compile(
    r"^\s*(stop|unsubscribe|opt out)\s*[.!]*\s*$"
    r"|\b(unsubscribe|don'?t (message|text|contact) me|do not (message|text|contact) me|remove (me|my number)|stop messaging)\b",
    re.I,
)


def analyse_incoming(lead, history, text):
    """Classify an incoming message and draft a reply. Returns dict(intent, reply, engine)."""
    if _OPT_OUT.search(text):  # never leave opt-outs to the model
        return {"intent": "opt_out", "reply": "", "engine": "rule"}
    convo = "\n".join(f"{'Them' if m['direction'] == 'in' else 'Us'}: {m['body']}" for m in history[-8:])
    system = (
        _business_context()
        + "\nYou help reply to WhatsApp messages from potential customers. "
        f"Classify the latest message intent as one of {list(INTENTS)} and draft a short, "
        "helpful reply (under 70 words, no made-up prices or facts — offer a call if unsure). "
        "If intent is not_interested, the reply politely thanks them and closes. "
        "Reply ONLY with JSON: {\"intent\": ..., \"reply\": ...}"
    )
    user = f"Business we are talking to:\n{_lead_text(lead)}\n\nConversation so far:\n{convo}\n\nLatest message from them: {text}"
    try:
        out = ollama_client.chat(system, user, json_mode=True, temperature=0.3)
        intent = str(out.get("intent", "other")).lower().strip()
        if intent not in INTENTS:
            intent = "other"
        return {"intent": intent, "reply": _clean_message(out.get("reply", "")), "engine": Config.OLLAMA_MODEL}
    except (ollama_client.OllamaError, ValueError, TypeError):
        return _fallback_incoming(text)


def _fallback_incoming(text):
    t = text.lower()
    if re.search(r"\b(not interested|no thanks|no thank you|not now)\b", t):
        return {"intent": "not_interested", "reply": "No problem at all — thanks for letting us know. Have a great day!", "engine": "fallback"}
    if re.search(r"\b(interested|yes|sure|call|price|cost|details|more info)\b", t):
        return {
            "intent": "interested" if "interested" in t or "yes" in t else "question",
            "reply": "Thanks for getting back to us! What time works for a quick 10-minute call so we can understand your needs?",
            "engine": "fallback",
        }
    return {"intent": "other", "reply": "Thanks for your message! Could you tell us a bit more about what you're looking for?", "engine": "fallback"}


# ---------------- follow-ups ----------------

def draft_followup(lead, history, attempt):
    convo = "\n".join(f"{'Them' if m['direction'] == 'in' else 'Us'}: {m['body']}" for m in history[-6:])
    system = (
        _business_context()
        + f"\nWrite follow-up #{attempt} to a business that has not replied. Under 40 words, polite, "
        "no pressure, give them an easy way to say no. Output only the message text."
    )
    try:
        return _clean_message(ollama_client.chat(system, f"Business:\n{_lead_text(lead)}\n\nConversation:\n{convo}")), Config.OLLAMA_MODEL
    except ollama_client.OllamaError:
        return (
            f"Hi {lead['name']} team, just following up on my earlier message. "
            "Would a short call be useful? If not, just reply 'no' and I won't message again.",
            "fallback",
        )
