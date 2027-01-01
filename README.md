# WhatsApp Lead Generation AI Agent 🤖💬

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3-000000?logo=flask&logoColor=white)
![Ollama](https://img.shields.io/badge/AI-Ollama%20%2B%20Llama%203.2-black)
![SQLite](https://img.shields.io/badge/DB-SQLite-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

An AI agent that finds local businesses, scores how likely they are to become customers, writes personalised WhatsApp messages, and handles replies and follow-ups — with a human approving every message before it goes out.

I built this to automate the most repetitive part of sales outreach. The whole AI part runs **locally with Ollama**, so there are no API bills and no customer data leaves the machine.

---

## 💡 Why I built this?

Finding leads and messaging them one by one on WhatsApp takes hours: searching for businesses, copying numbers, writing a message for each one, remembering who to follow up with, and keeping track of who said "not interested".

I wanted an agent that does the boring parts automatically but **still keeps a person in control**, because sending the wrong message (or messaging people who never agreed to it) can get a WhatsApp Business number banned.

## ✨ Features

- 🔎 **Find leads** — search businesses by category and city using OpenStreetMap, or import a CSV
- 🧹 **Duplicate detection** — merges leads with the same phone number, website, email, or name + city (`+91 98111 22233`, `09811122233` and `9811122233` are treated as the same number)
- 🧠 **AI lead scoring** — a local LLM gives each lead a 0–100 score, fit level, summary and reasons
- ✍️ **Personalised messages** — the AI writes a short WhatsApp message for each business
- ✅ **Approve before sending** — every draft waits on a review page where I can edit, approve or reject it
- 📥 **Reply understanding** — incoming replies are classified as *interested / question / not interested / opt-out*, and a reply is drafted
- ⏰ **Automatic follow-ups** — if a lead doesn't reply in 24h, a follow-up draft is created (max 2)
- 🛡️ **WhatsApp policy guardrails** — opt-in check, 24-hour window, approved templates, daily messaging limit, and instant opt-out on "stop"
- 🔌 **Works even if the AI is down** — rule-based fallbacks keep the app running
- 🧪 **Test mode** — a mock WhatsApp provider, so the full flow can be tried without sending anything

## 🛠️ Tech stack

| Part | Technology |
|---|---|
| Backend | Python, Flask |
| AI | Ollama running Llama 3.2 (local LLM) |
| Database | SQLite |
| Messaging | Meta WhatsApp Cloud API (webhooks + templates) |
| Lead data | OpenStreetMap (Nominatim + Overpass API) |
| Frontend | Jinja templates + CSS |
| DevOps | Docker, Docker Compose, GitHub Actions |
| Testing | Python `unittest` with a fake Ollama server |

## 🏗️ How it works

```mermaid
flowchart LR
    A[Find / import leads] --> B[(SQLite<br/>duplicates merged)]
    B --> C[AI scores lead 0-100]
    C --> D[AI writes draft]
    D --> E{I review}
    E -- approve --> F[Rule checks:<br/>opt-in, 24h window,<br/>daily limit]
    E -- reject --> X[Discarded]
    F --> G[Send via WhatsApp]
    G --> H[Follow-up scheduled]
    I[Customer replies] --> J[Webhook]
    J --> K[AI classifies reply]
    K --> L[Status updated,<br/>follow-up cancelled,<br/>reply drafted]
    L --> E
```

1. Leads come in from OpenStreetMap or a CSV and are saved in SQLite after duplicate checks.
2. The local LLM scores each lead against the business offer set in `.env`.
3. The LLM writes a personalised first message.
4. I review it on the dashboard. Nothing is sent without approval.
5. Before sending, the agent checks WhatsApp's rules (opt-in, 24-hour window, daily limit).
6. When the lead replies, Meta calls the webhook. The agent saves the message, figures out the intent and drafts an answer.
7. A background scheduler creates follow-up drafts for leads who haven't replied.

### Design decisions

- **Background worker thread** — a local LLM takes a few seconds per call, so AI work runs in a queue. The webhook can answer Meta instantly and the dashboard never freezes.
- **Opt-outs are caught with a regex, not the AI** — "stop" must never be misclassified, so it doesn't depend on the model.
- **JSON mode + cleanup** — small models sometimes add extra text around JSON, so the client extracts the `{...}` block before parsing.
- **Webhook signature check** — every incoming webhook is verified with Meta's HMAC-SHA256 signature so nobody can fake messages.
- **Human-in-the-loop** — the AI only drafts; a person always decides what gets sent.

## 📁 Project structure

```
wa-lead-agent/
├── app/
│   ├── config.py          # settings loaded from .env
│   ├── db.py              # SQLite schema, phone/name normalisation, duplicate merge
│   ├── ollama_client.py   # talks to the local Ollama server
│   ├── ai.py              # scoring, drafts, reply classification, follow-ups (+ fallbacks)
│   ├── finder.py          # OpenStreetMap search and CSV import
│   ├── whatsapp.py        # mock + Meta Cloud API providers, webhook parsing & signature check
│   ├── limits.py          # opt-in, 24h window and daily limit checks
│   ├── agent.py           # main workflow, background worker, follow-up scheduler
│   ├── routes.py          # dashboard pages, webhook, /api/status
│   ├── templates/         # HTML pages
│   └── static/            # CSS
├── tests/test_agent.py    # end-to-end tests with a fake Ollama
├── scripts/simulate_webhook.py   # send a fake WhatsApp message to the webhook
├── sample_data/leads.csv  # 10 sample leads (2 are duplicates on purpose)
├── .github/workflows/     # CI: tests + Docker build on every push
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── run.py
```

## 🚀 Getting started

### Prerequisites
- [Python 3.10+](https://www.python.org/downloads/)
- [Ollama](https://ollama.com/download)
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (optional)

### 1. Clone and configure

```bash
git clone https://github.com/<your-username>/wa-lead-agent.git
cd wa-lead-agent
cp .env.example .env
```

Open `.env` and set `BUSINESS_NAME`, `BUSINESS_OFFER` and `TARGET_CUSTOMER`. The AI scores leads and writes messages based on these.

### 2. Download the AI model (one time, ~2 GB)

```bash
ollama pull llama3.2
```

> I used `llama3.2` (3B) because it runs fast on a laptop CPU. `llama3` (8B) writes slightly better but is about 3× slower — set `OLLAMA_MODEL=llama3` in `.env` to switch.

### 3. Run

**With Docker:**
```bash
docker compose up --build
```

**Without Docker:**
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

Open **http://localhost:8000**.

## 🧪 Try it out (test mode)

`WHATSAPP_PROVIDER=mock` is the default, so nothing is really sent.

1. **Leads → Import CSV** → choose `sample_data/leads.csv`. You'll see *8 new, 2 duplicates merged*.
2. **Leads → Find local businesses** → e.g. `dentist` in `Okhla, New Delhi`.
3. Open a lead to see its AI score, summary and reasons.
4. **Review & send → Draft for top leads** → edit, approve or reject the drafts. Leads without opt-in are blocked (that's WhatsApp's rule).
5. Open a contacted lead and use **Simulate reply** (e.g. `Yes interested, what's the price?`), or from the terminal:
   ```bash
   python scripts/simulate_webhook.py 919811122233 "Yes I'm interested"
   python scripts/simulate_webhook.py 919717733445 "stop"
   ```
6. **Follow-ups → Make all due now (test)** → a follow-up draft appears in Review.
7. **Limits** shows today's usage against the WhatsApp limit.

### Running the tests

```bash
python -m unittest discover -s tests -v
```

The tests start a fake Ollama server, so no model download is needed. They also run automatically on GitHub Actions for every push.

## 📲 Connecting real WhatsApp

1. Create a Meta developer app with the **WhatsApp** product at [developers.facebook.com](https://developers.facebook.com/).
2. Put your **Phone number ID**, **access token** and **App secret** in `.env`, and set `WHATSAPP_PROVIDER=cloud` and a random `WA_VERIFY_TOKEN`.
3. Get a **message template** approved in WhatsApp Manager for the first message (e.g. `Hi {{1}}, we help local businesses get more customers. Can I share how?`) and set `WA_OUTREACH_TEMPLATE`.
4. Expose the webhook with a tunnel, e.g. `cloudflared tunnel --url http://localhost:8000`, and set `https://<tunnel>/webhook` as the callback URL in Meta, subscribed to **messages**.

### WhatsApp rules the agent follows
- **Opt-in required** — only message people who agreed to hear from you. Businesses found on a map have *not* opted in.
- **24-hour window** — free-form replies only within 24h of the customer's last message; otherwise only approved templates.
- **Messaging limit** — new accounts can message 250 unique people per 24h. The agent uses only 80% of that.
- **Opt-outs** — "stop" or "don't message me" closes the lead permanently.

## 📚 What I learned

- Building an **AI agent with a human in the loop**, and deciding which steps should be AI and which should be fixed rules
- Running **local LLMs with Ollama** and getting reliable JSON out of small models
- How the **WhatsApp Cloud API** works: webhooks, signature verification, templates, the 24-hour window and messaging limits
- Handling slow work with a **background job queue** so the web app stays responsive
- **Data cleaning** — normalising Indian phone numbers and business names to catch duplicates
- Writing **end-to-end tests** with a fake external service, and setting up **CI with GitHub Actions**
- Packaging the app with **Docker** and connecting a container to a service running on the host

## 🔮 Future improvements

- Login for the dashboard
- Support for images and documents in WhatsApp messages
- Analytics: reply rate, conversion rate, best-performing messages
- More lead sources (Google Places, JustDial)
- PostgreSQL instead of SQLite for multiple users
- Multi-language messages (Hindi / Hinglish)

## 🔒 Security

- `.env` holds all tokens and is in `.gitignore`. Only `.env.example` is committed.
- Webhooks are verified with Meta's `X-Hub-Signature-256` signature; in cloud mode, unsigned requests are rejected.
- The dashboard has no login yet, so keep it on `localhost` and only expose `/webhook` publicly.

## 👨‍💻 Author

**Prerna Singh**
B.Tech Computer Science & Engineering (2023–2027)
G.B. Pant DSEU Okhla I Campus, New Delhi

## 📄 License

This project is licensed under the [MIT License](LICENSE).
