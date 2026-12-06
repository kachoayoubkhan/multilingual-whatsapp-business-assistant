<div align="center">

# Multilingual WhatsApp Business Assistant

### Run your shop by speaking.

**A voice-first business assistant that turns everyday WhatsApp conversations into organized inventory, sales, purchases, and financial records.**

Built for small businesses that want a simpler way to manage day-to-day operations—without learning spreadsheets or navigating a complex app.

[Explore the workflow](#see-it-in-action) · [Architecture](#architecture) · [Get started](#quick-start) · [Capabilities](#what-it-can-do)

</div>

---

## Business management should be as easy as sending a voice note

Shop owners often make sales, restock products, track credit, and manage payments while serving customers. Writing down every transaction takes time, and important details can be missed.

**Multilingual WhatsApp Business Assistant** brings these activities into a familiar interface: **WhatsApp**. The owner describes what happened, the assistant identifies the relevant business details, asks questions when information is missing, and requests confirmation before updating records.

**One conversation. Clearer records. More time to run the shop.**

## See it in action

Imagine a store owner sends this Urdu voice note:

> 🎙️ **Owner:** “Aaj maine 10 kilo cheeni 180 rupay kilo ke hisaab se bechi hai.”
>
> **Assistant:** “10 kg sugar at PKR 180 per kg. Total: PKR 1,800. Was this a cash sale or credit?”
>
> **Owner:** “Cash.”
>
> **Assistant:** “Please confirm: record a cash sale of PKR 1,800 for 10 kg of sugar?”
>
> **Owner:** “Confirm.”
>
> **Assistant:** “Sale recorded. Remaining sugar stock: 90 kg.”

**What happens behind the conversation:**

- The voice message is transcribed and interpreted as a sale.
- The product, quantity, unit price, and currency are validated against the shop's records.
- Missing payment information is requested instead of guessed.
- Stock and financial records are updated **only after explicit owner confirmation**.
- The system prevents the same message from posting the sale twice.

*This is an illustrative product conversation, validated through local mock workflows. Full live WhatsApp send/receive has not yet completed end-to-end acceptance testing.*

## What it can do

| Capability | How it helps |
| --- | --- |
| **Voice-first interaction** | Owners communicate in WhatsApp using voice notes or text instead of filling out forms. |
| **Multilingual understanding** | Speech and language adapters support Urdu/Hindi-oriented workflows, Roman Urdu and product aliases; additional regional languages are being evaluated. |
| **Sales and purchases** | Capture quantities, prices, totals, and payment context as structured business transactions. |
| **Inventory management** | Maintain stock balances, record adjustments, and identify low-stock products. |
| **Customer and supplier records** | Organize business contacts, customer credit, supplier balances, and related payments. |
| **Expenses and accounting** | Track expenses, payments, and balanced financial entries using confirmed transactions. |
| **Conversational clarification** | Ask follow-up questions when a price, unit, customer, or cash/credit status is unclear. |
| **Spoken responses** | Generate Urdu voice replies through configurable text-to-speech providers. |
| **Multiple businesses** | Isolate each shop's data with authenticated tenant and WhatsApp-channel ownership. |

### Designed around trust, not guesswork

Financial records should not depend on an AI model's assumptions. The assistant validates extracted values, relies on the authenticated shop's configured currency, requires explicit clarification for conflicting currencies, and confirms operations before posting. Duplicate events, retries, and uncertain deliveries are handled conservatively.

## Architecture

```mermaid
flowchart TD
    OWNER["Shop owner<br/>WhatsApp voice or text"]
    META["WhatsApp Cloud API"]
    GATEWAY["Webhook-only gateway<br/>Verification + HMAC signatures"]
    API["FastAPI<br/>Authentication + tenant routing"]
    INBOX[("PostgreSQL<br/>Inbox, business records, outbox")]
    QUEUE["Redis + Celery<br/>Background jobs and retries"]
    STT["Speech-to-text<br/>OpenAI / ElevenLabs"]
    AI["Structured intent extraction<br/>OpenAI + validation"]
    CHECK{"Details complete<br/>and owner confirmed?"}
    CORE["Inventory + accounting<br/>Atomic posting"]
    REPLY["Clarification / confirmation<br/>Text or speech generation"]

    OWNER --> META --> GATEWAY --> API
    API --> INBOX
    API --> QUEUE --> STT --> AI --> CHECK
    CHECK -->|"Missing details"| REPLY
    CHECK -->|"Confirmed"| CORE --> INBOX
    CORE --> REPLY
    REPLY --> META
    META --> OWNER
```

The architecture separates WhatsApp transport, speech processing, business validation, and financial posting. A durable inbox/outbox and background workers help the system recover from failures without creating duplicate business transactions.

### Technology stack

| Layer | Technologies |
| --- | --- |
| Messaging | Meta WhatsApp Cloud API; signed webhooks and authenticated media retrieval |
| Backend | Python 3.12, FastAPI, Pydantic v2 |
| AI | OpenAI transcription and structured extraction; ElevenLabs transcription; configurable TTS |
| Background processing | Redis, Celery, Celery Beat |
| Data | PostgreSQL 17, SQLAlchemy 2, Alembic |
| Audio | FFmpeg and FFprobe |
| Tooling | Docker Compose, uv, Pytest, Ruff |

## Quick start

Run the application locally in **mock mode**—no WhatsApp account, cloud deployment, or paid API key is required to explore the core business workflows.

### Prerequisites

- Python **3.12**, Git, and [uv](https://docs.astral.sh/uv/)
- Docker Desktop / Docker Engine with Compose
- FFmpeg and FFprobe on `PATH` for host-side audio tests (already included in the Docker image)

### 1. Clone and configure

```powershell
git clone https://github.com/kachoayoubkhan/multilingual-whatsapp-business-assistant.git
cd multilingual-whatsapp-business-assistant
uv sync --locked
.\.venv\Scripts\python.exe scripts\configure_local.py
```

The setup helper creates a local ignored `.env` with isolated development credentials and Compose settings. It does not overwrite an existing `.env`.

### 2. Start local services

```powershell
docker compose up -d --wait postgres redis
.\.venv\Scripts\python.exe -m alembic upgrade head

docker compose --profile runtime build api
docker compose --profile runtime up -d --no-deps --wait api worker beat
```

### 3. Check the API

```powershell
Invoke-RestMethod http://127.0.0.1:58038/health
```

The port above is the default local Compose API port; use your configured `APP_COMPOSE_PORT` if changed. Local interactive API documentation is available at `/docs`. The public-facing webhook gateway is deliberately separate from the full API.

> On Linux or macOS, replace `.\.venv\Scripts\python.exe` with `.venv/bin/python`.

## Try a business workflow

Run the isolated demonstrations after starting the local services:

```powershell
.\.venv\Scripts\python.exe scripts\demo_voice_sale.py --payment cash
.\.venv\Scripts\python.exe scripts\demo_voice_sale.py --payment credit
.\.venv\Scripts\python.exe scripts\smoke_runtime.py
```

The cash-sale demo starts with **100 kg of sugar**, processes a **10 kg sale at PKR 180/kg**, confirms **PKR 1,800**, and verifies that stock becomes **90 kg**. It also checks that duplicate delivery cannot record the sale twice. The demo runs against disposable synthetic data and does not touch real business accounts.

*Mock audio is not real speech synthesis. Real speech providers and messaging require separate configuration and authorized testing.*

## Connecting AI and WhatsApp services

External integrations are optional for local development. To enable them for an authorized environment, configure the existing private `.env` using [`.env.example`](.env.example) and the project's configuration documentation.

| Integration | Purpose | Default |
| --- | --- | --- |
| OpenAI | Speech transcription, structured business extraction, optional TTS | Mocked |
| ElevenLabs | Speech transcription and optional TTS | Mocked |
| Meta WhatsApp Cloud API | Inbound webhooks, media access, and outbound replies | Mocked |

For example, the main provider switches are:

```dotenv
WHATSAPP_BACKEND=mock
WHATSAPP_REAL_CALLS_ENABLED=false
STT_PROVIDER=mock
EXTRACTION_PROVIDER=mock
TTS_PROVIDER=mock
PAID_APIS_ENABLED=false
VOICE_REPLIES_ENABLED=false
```

**Do not commit actual API keys, app secrets, verification tokens, phone numbers, or recordings.** Live sends and paid provider calls have independent opt-in gates. An authorized WhatsApp business account, correctly registered channel/owner identities, and Meta messaging eligibility are required for live operation.

### Core integration endpoints

| Endpoint | Purpose |
| --- | --- |
| `POST /api/v1/businesses` | Create a development business and owner |
| `POST /api/v1/auth/login` | Authenticate an owner |
| `PUT /api/v1/whatsapp/channels` | Register an authorized phone-number / WABA mapping |
| `PUT /api/v1/whatsapp/identities` | Associate the channel with an authorized owner |
| `GET /api/v1/whatsapp/webhook` | Verify Meta's webhook challenge |
| `POST /api/v1/whatsapp/webhook` | Receive signed WhatsApp event callbacks |

Unknown channels are safely acknowledged without triggering unauthorized processing. The webhook gateway only exposes permitted callback routes, not administrative endpoints.

## Reliability and security

The application is designed to protect business records and recover from messaging failures:

- **Confirmation-first financial posting:** no business transaction is committed from an unconfirmed interpretation.
- **Tenant isolation:** records and channel mappings are scoped to authenticated businesses.
- **Idempotency and ordered processing:** duplicate webhooks cannot silently produce duplicate transactions.
- **Durable processing:** database-backed inbox/outbox, retry limits, leases, and recovery jobs.
- **Webhook security:** challenge verification, raw-body signature validation, and a restricted public gateway.
- **Conservative delivery handling:** uncertain outbound sends are quarantined rather than blindly resent.
- **Privacy-conscious configuration:** provider credentials stay in local environment settings; application logs redact sensitive fields.

See [SECURITY.md](SECURITY.md) for more details.

## Testing and quality

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

To run the optional PostgreSQL/Redis integration suite against **your own isolated local services**:

```powershell
$env:RUN_INTEGRATION='1'
.\.venv\Scripts\python.exe -m pytest --cov=whatsapp_assistant --cov-report=term
Remove-Item Env:\RUN_INTEGRATION
.\.venv\Scripts\python.exe -m alembic check
```

The test suite covers business rules, authorization, tenant isolation, confirmation workflows, retries, deduplication, and webhook behavior. Consult the [verification report](docs/VERIFICATION.md) for the repository's recorded test evidence.

## Product maturity

**This repository is an actively developed product prototype, not a production service.** The core inventory/accounting workflows, background processing, mock WhatsApp conversations, webhook security, and initial real Urdu speech experiments have been tested. The Meta webhook callback has also been verified independently.

A complete live WhatsApp voice-note → clarification → confirmed financial posting → spoken WhatsApp reply flow **has not yet been validated with an unrestricted production-eligible WhatsApp Business Account**. Regional-language accuracy, provider reliability, business onboarding, and operational controls require additional evaluation before commercial use.

### Roadmap

- [ ] Authorized live WhatsApp pilot with a real, eligible business
- [ ] Native-speaker evaluation for Urdu, Pashto, Punjabi, Sindhi, Saraiki, and Balochi
- [ ] Stronger noisy-audio and code-switching benchmarks
- [ ] Streamlined business onboarding and operational monitoring
- [ ] Returns, reversals, invoice allocation, and advanced accounting workflows
- [ ] Production deployment, retention controls, and security review

## Contributing

Contributions, bug reports, and product feedback are welcome. Please open an [issue](https://github.com/kachoayoubkhan/multilingual-whatsapp-business-assistant/issues) with a reproducible description. Do not include API keys, customer details, recordings, or other private information in public issues.

---

<div align="center">

**A more accessible way to run a business—one conversation at a time.**

</div>
