# Multilingual WhatsApp Business Assistant

**Run your shop by speaking.**

A voice-first business assistant that helps small businesses manage **sales, purchases, inventory, expenses, customer credit, and day-to-day records** using familiar WhatsApp conversations.

Instead of navigating spreadsheets or a complicated business app, a shop owner can describe a transaction in natural language. The assistant extracts the details, asks for anything missing, and requests confirmation before it changes financial or stock records.

**[See the workflow](#how-it-works) · [Explore features](#capabilities) · [View architecture](#system-architecture) · [Get started](#quick-start)**

---

## Built for businesses that work on the move

Small shop owners often handle sales, stock, suppliers, and customer balances at the counter. Recording every transaction manually is easy to delay or forget—especially when the day is busy.

**Multilingual WhatsApp Business Assistant** aims to make business recordkeeping as straightforward as sending a message: **speak, clarify, confirm, record**.

### A typical conversation

> **Shop owner (Urdu voice note):** “Aaj maine 10 kilo cheeni 180 rupay kilo ke hisaab se bechi hai.”
>
> **Assistant:** “10 kg sugar at PKR 180/kg — total PKR 1,800. Was the sale cash or credit?”
>
> **Shop owner:** “Cash.”
>
> **Assistant:** “Please confirm a cash sale of PKR 1,800 for 10 kg of sugar.”
>
> **Shop owner:** “Confirm.”
>
> **Assistant:** “Sale recorded. Remaining sugar stock: 90 kg.”

This example demonstrates the intended user experience. The equivalent business workflow has been validated locally with synthetic data; a complete production-eligible live WhatsApp exchange is still pending acceptance testing.

## How it works

![Six-step workflow showing a WhatsApp voice note being understood, clarified, confirmed, recorded, and acknowledged](assets/product-workflow.png)

The assistant separates **language understanding** from **business authorization**. An AI-generated interpretation is never sufficient on its own to post a financial transaction.

## Capabilities

| Capability | What it enables |
| --- | --- |
| **Voice-first operations** | Describe business events in WhatsApp voice notes or text. |
| **Multilingual input** | Urdu/Hindi-oriented transcription workflows, Roman Urdu aliases, and extensible language adapters; additional regional languages need further evaluation. |
| **Sales and purchases** | Capture items, quantities, prices, payment methods, and totals. |
| **Inventory** | Track product stock, stock movements, and low-stock conditions. |
| **Customer and supplier accounts** | Organize customer credit, supplier balances, and payments. |
| **Expenses and financial records** | Maintain structured, confirmed transactions and balanced entries. |
| **Conversational clarification** | Ask follow-up questions rather than guessing missing or ambiguous facts. |
| **Voice responses** | Generate spoken replies through configurable text-to-speech integrations when enabled. |
| **Multi-business isolation** | Keep each business's channels, users, and records logically separated. |
| **Reliable message handling** | Deduplicate inbound events and handle retries, recovery, and uncertain deliveries conservatively. |

### Confirmation is a feature, not an obstacle

The assistant can recognize “10 kilos of sugar sold at 180 rupees per kilo,” but it **will not infer cash versus credit**. It also relies on the authenticated business's configured currency, not the language or script of a transcription. Stock and financial records are updated only after the correct owner authorization and confirmation steps.

## System architecture

![System architecture diagram covering WhatsApp Cloud API, signed webhooks, FastAPI, PostgreSQL, Redis, Celery, AI, owner confirmation, business records, and replies](assets/system-architecture.png)

The system is organized into distinct responsibilities:

1. **Messaging:** Meta WhatsApp Cloud API supplies authorized messages and media through signed webhook callbacks.
2. **Secure ingestion:** A webhook-only gateway restricts public access to callback routes; FastAPI validates raw-body HMAC signatures and performs tenant and channel routing.
3. **Durable processing:** PostgreSQL records incoming events, while Redis and Celery execute background work and recovery tasks.
4. **Language intelligence:** OpenAI and ElevenLabs adapters support speech processing, followed by structured extraction and domain validation.
5. **Business execution:** Clarification and explicit owner confirmation precede atomic changes to inventory and financial records.
6. **Responses:** A durable outbox and reply adapters support text and optionally synthesized voice responses, subject to provider availability and authorization.

### Technology stack

| Area | Technology |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic v2 |
| Database | PostgreSQL 17, SQLAlchemy 2, Alembic |
| Background jobs | Redis, Celery, Celery Beat |
| Voice and AI | OpenAI, ElevenLabs, FFmpeg / FFprobe |
| Messaging | Meta WhatsApp Cloud API |
| Development and quality | Docker Compose, uv, Pytest, Ruff |

## Quick start

The application can be explored in **local mock mode**, without a live WhatsApp Business Account or paid AI credentials.

### Requirements

- Python **3.12**, Git, and [uv](https://docs.astral.sh/uv/)
- Docker Desktop or Docker Engine with Compose
- FFmpeg and FFprobe on `PATH` for host-side audio tests (included in the Docker image)

### 1. Clone and configure

From PowerShell:

```powershell
git clone https://github.com/kachoayoubkhan/multilingual-whatsapp-business-assistant.git
cd multilingual-whatsapp-business-assistant
uv sync --locked
.\.venv\Scripts\python.exe scripts\configure_local.py
```

The setup helper prepares an ignored local `.env`, isolated development credentials, and Compose settings. Review the generated configuration before starting services; an existing `.env` is preserved.

### 2. Start the local services

```powershell
docker compose up -d --wait postgres redis
.\.venv\Scripts\python.exe -m alembic upgrade head

docker compose --profile runtime build api
docker compose --profile runtime up -d --no-deps --wait api worker beat
```

### 3. Verify the API

```powershell
Invoke-RestMethod http://127.0.0.1:58038/health
```

The example port is the default local Compose API port. Use the value of `APP_COMPOSE_PORT` if you changed it. Local API documentation is available at `/docs`. The externally exposed webhook gateway must remain separate from administrative and development routes.

On Linux and macOS, use `.venv/bin/python` instead of `.\.venv\Scripts\python.exe`.

## Try a business workflow

With local services and migrations running, try the deterministic cash and credit demonstrations:

```powershell
.\.venv\Scripts\python.exe scripts\demo_voice_sale.py --payment cash
.\.venv\Scripts\python.exe scripts\demo_voice_sale.py --payment credit
.\.venv\Scripts\python.exe scripts\smoke_runtime.py
```

The cash-sale scenario uses a synthetic store with **100 kg of sugar**. A confirmed **10 kg sale at PKR 180/kg** produces a **PKR 1,800** transaction and leaves **90 kg of stock**. Duplicate processing does not record the same sale twice. The demo uses disposable test records, not real customer data.

## Connecting WhatsApp and AI providers

External integrations are optional for local development. For an authorized environment, start with [`.env.example`](.env.example) and configure your private `.env`. Keep the mock defaults until explicitly enabling live services.

```dotenv
WHATSAPP_BACKEND=mock
WHATSAPP_REAL_CALLS_ENABLED=false
STT_PROVIDER=mock
EXTRACTION_PROVIDER=mock
TTS_PROVIDER=mock
PAID_APIS_ENABLED=false
VOICE_REPLIES_ENABLED=false
```

Live WhatsApp integration also requires an eligible business account, authorized phone-number/WABA ownership mapping, webhook subscription, applicable Meta permissions, and explicit approval of real traffic.

| Endpoint | Purpose |
| --- | --- |
| `POST /api/v1/businesses` | Create a development business and owner |
| `POST /api/v1/auth/login` | Authenticate an owner |
| `PUT /api/v1/whatsapp/channels` | Register an authorized WhatsApp channel |
| `PUT /api/v1/whatsapp/identities` | Map an authorized WhatsApp identity |
| `GET /api/v1/whatsapp/webhook` | Verify webhook challenges |
| `POST /api/v1/whatsapp/webhook` | Receive signed inbound events |

Unknown WhatsApp channels are acknowledged without being attached automatically to a business. Incoming webhook fields cannot be used to register an owner or tenant implicitly.

## Security and reliability

- **Confirmation-first posting:** No stock or ledger mutation solely from an unconfirmed AI interpretation.
- **Tenant-scoped data:** Authenticated businesses have separate records and channel mappings.
- **Idempotent processing:** Message deduplication and transaction constraints protect against repeat delivery.
- **Webhook verification:** Raw-body HMAC validation and a restricted gateway protect callback handling.
- **Recoverable background work:** Durable inbox/outbox records, bounded retries, worker leases, and reconciliation controls.
- **Conservative outbound behavior:** Uncertain sends are quarantined rather than retried blindly.
- **Private credentials:** API keys, app secrets, environment files, voice recordings, and customer data must not be committed.

For additional details, see [SECURITY.md](SECURITY.md).

## Testing

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

For optional database and queue integration tests, use only your own isolated local services:

```powershell
$env:RUN_INTEGRATION='1'
.\.venv\Scripts\python.exe -m pytest --cov=whatsapp_assistant --cov-report=term
Remove-Item Env:\RUN_INTEGRATION
.\.venv\Scripts\python.exe -m alembic check
```

Test coverage includes business rules, tenant isolation, confirmation logic, webhook security, retry behavior, and duplicate-event protection. See [verification details](docs/VERIFICATION.md) for recorded validation results.

## Product status and roadmap

**Current stage: actively developed product prototype.** Core business workflows, secure webhook receipt, local mock conversations, and initial real Urdu speech experiments have been tested. A full live WhatsApp voice note → clarification → confirmed record → voice reply loop has **not** yet been validated on an unrestricted, production-eligible WhatsApp Business Account.

Next milestones:

- [ ] Controlled pilot with an authorized WhatsApp Business Account
- [ ] Native-speaker audio evaluation across Urdu, Pashto, Punjabi, Sindhi, Saraiki, and Balochi
- [ ] Better noisy-audio and mixed-language handling
- [ ] Business self-onboarding and operational monitoring
- [ ] Returns, reversals, settlement allocation, and broader accounting functions
- [ ] Production deployment, observability, and independent security assessment

## Contributing

Issues, reproducible bug reports, and constructive product feedback are welcome. Use [GitHub Issues](https://github.com/kachoayoubkhan/multilingual-whatsapp-business-assistant/issues) and **never include tokens, personal phone numbers, audio recordings, or customer information** in public reports.

---

**Business management should feel like a conversation—not paperwork.**
