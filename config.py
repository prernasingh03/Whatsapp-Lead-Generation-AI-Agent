"""All settings come from environment variables (see .env.example)."""
import os


def _load_dotenv(path=os.path.join(os.path.dirname(__file__), "..", ".env")):
    """Minimal .env reader so `python run.py` picks up .env without extra packages."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_dotenv()


def _bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


class Config:
    # Flask session key (flash messages). Random per start if not set.
    SECRET_KEY = os.getenv("SECRET_KEY", "")

    # Storage
    DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(__file__), "..", "data", "leads.db"))

    # Local AI (Ollama). On a Mac, Ollama runs natively; from inside Docker it is
    # reached through host.docker.internal.
    OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
    OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "180"))

    # What you sell — the AI scores leads and writes messages against this.
    BUSINESS_NAME = os.getenv("BUSINESS_NAME", "My Agency")
    BUSINESS_OFFER = os.getenv(
        "BUSINESS_OFFER",
        "We help local businesses get more customers with a website, Google listing and WhatsApp booking.",
    )
    TARGET_CUSTOMER = os.getenv(
        "TARGET_CUSTOMER",
        "Small local businesses with a phone number but a weak or missing website.",
    )
    DEFAULT_COUNTRY_CODE = os.getenv("DEFAULT_COUNTRY_CODE", "91")

    # WhatsApp
    WHATSAPP_PROVIDER = os.getenv("WHATSAPP_PROVIDER", "mock")  # mock | cloud
    WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "")
    WA_ACCESS_TOKEN = os.getenv("WA_ACCESS_TOKEN", "")
    WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "change-me")
    WA_API_VERSION = os.getenv("WA_API_VERSION", "v21.0")
    WA_APP_SECRET = os.getenv("WA_APP_SECRET", "")  # if set, webhook signatures are checked
    # Outside the 24h customer-service window Meta only allows approved templates.
    WA_OUTREACH_TEMPLATE = os.getenv("WA_OUTREACH_TEMPLATE", "")
    WA_TEMPLATE_LANG = os.getenv("WA_TEMPLATE_LANG", "en")
    # Which values fill the template's {{1}}, {{2}}... in order. Choices: name, city, category, draft
    WA_TEMPLATE_PARAMS = [p.strip() for p in os.getenv("WA_TEMPLATE_PARAMS", "name").split(",") if p.strip()]

    # Limits (Meta: new business portfolios start at 250 unique users / rolling 24h)
    DAILY_NEW_CONTACT_LIMIT = int(os.getenv("DAILY_NEW_CONTACT_LIMIT", "250"))
    SAFETY_MARGIN = float(os.getenv("SAFETY_MARGIN", "0.8"))  # use only 80% of the tier
    MIN_SECONDS_BETWEEN_SENDS = float(os.getenv("MIN_SECONDS_BETWEEN_SENDS", "2"))
    REQUIRE_OPT_IN = _bool("REQUIRE_OPT_IN", True)

    # Follow-ups
    FOLLOWUP_AFTER_HOURS = float(os.getenv("FOLLOWUP_AFTER_HOURS", "24"))
    MAX_FOLLOWUPS = int(os.getenv("MAX_FOLLOWUPS", "2"))
    SCHEDULER_INTERVAL_SECONDS = int(os.getenv("SCHEDULER_INTERVAL_SECONDS", "60"))
    RUN_SCHEDULER = _bool("RUN_SCHEDULER", True)

    # Lead finder (OpenStreetMap — free, no key)
    OSM_USER_AGENT = os.getenv("OSM_USER_AGENT", "wa-lead-agent/1.0 (contact: you@example.com)")
