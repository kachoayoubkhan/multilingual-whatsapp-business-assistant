# AI-Powered Multilingual WhatsApp Business Assistant

A local-first FastAPI backend for turning multilingual WhatsApp text and voice instructions
into reviewed business transactions. Built as Assignment 3 for Advanced Web Technologies.

**Development reference implementation — not production-ready. Real WhatsApp production
messaging has not been fully verified.** Mock operation is the default. No customer dashboard,
cloud deployment, real account identifiers, private recordings or credentials are included.

## Problem statement

Small businesses often record sales, purchases and customer credit informally across
languages and voice notes. This project explores an auditable workflow that extracts
business facts, asks for missing details and requires explicit owner confirmation before
changing stock or financial records.

## Features

- Tenant-bound owner/staff authentication; products, customers and suppliers.
- Decimal inventory, append-only stock movements and low-stock reporting.
- Immutable drafts for sales, purchases, expenses and payments; balanced journals,
  customer credit and supplier balances; atomic confirmed posting and no negative stock.
- Meta Cloud API adapters, challenge verification, raw-body HMAC validation, authenticated
  media retrieval, durable deduplication and tenant/owner routing.
- Redis/Celery dispatch, PostgreSQL inbox/jobs/outbox, bounded retries, crash recovery,
  per-business ordering and uncertain-delivery quarantine.
- OpenAI and ElevenLabs STT/TTS adapters with offline mocks, strict structured extraction,
  Urdu/Hindi/Roman Urdu product aliases, follow-up questions and Urdu response templates.
- Tenant currency authority independent of transcript script; explicit foreign currency
  requires clarification. Original transcription metadata is preserved locally.
- Independent live/paid gates, bounded inputs/timeouts and conservative usage reservations.
- A loopback webhook-only gateway and allowlisted diagnostic logging.

## High-level architecture

```mermaid
flowchart LR
    WA[WhatsApp Cloud API] -->|Signed webhook| GW[Webhook-only gateway]
    GW --> API[FastAPI]
    API --> PG[(PostgreSQL inbox and jobs)]
    API --> REDIS[(Redis dispatch)]
    REDIS --> WORKER[Celery worker]
    BEAT[Celery Beat recovery] --> PG
    BEAT --> REDIS
    WORKER --> PG
    WORKER --> STT[Mock or approved STT provider]
    STT --> INTENT[Strict intent validation and tenant lookup]
    INTENT --> REVIEW[Clarification and owner confirmation]
    REVIEW --> DOMAIN[Atomic inventory and finance services]
    DOMAIN --> PG
    WORKER --> OUTBOX[Durable reply outbox]
    OUTBOX --> TTS[Mock or approved TTS provider]
    TTS --> META[Mock or approved Meta adapter]
```

Only the webhook gateway may be exposed for a deliberately authorized callback test.
Developer/admin endpoints, PostgreSQL and Redis remain local. No tunnel is started by setup.

## Technology stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, PostgreSQL 17, Redis 7,
Celery, HTTPX, FFmpeg/FFprobe, Pytest, Ruff, Docker Compose and uv with a committed lockfile.
External provider SDKs are not required: adapters use bounded HTTP behind shared protocols.

## Prerequisites

- Python 3.12, Git and uv; Docker Desktop/Engine with Compose.
- FFmpeg and FFprobe on PATH for host audio tests/demos; the Docker image includes them.
- Available loopback ports. Do not stop another project to resolve a conflict.
- No external API account or key is needed for mock development.

## Installation and isolated Docker setup

PowerShell examples, from this repository root:

```powershell
git clone https://github.com/kachoayoubkhan/multilingual-whatsapp-business-assistant.git
cd multilingual-whatsapp-business-assistant
uv sync --locked
.\.venv\Scripts\python.exe scripts\configure_local.py
```

The configuration helper creates an ignored `.env`, random local database/Redis passwords,
a unique Compose project name and free API/database/Redis ports. It preserves an existing
`.env`. Review `APP_COMPOSE_PORT` (default 58038) and gateway port 58039 independently before
starting the optional runtime profile. Never reuse another project's Compose name/volumes.

```powershell
docker compose up -d --wait postgres redis
.\.venv\Scripts\python.exe -m alembic upgrade head
docker compose --profile runtime build api
docker compose --profile runtime up -d --no-deps --wait api worker beat
Invoke-RestMethod http://127.0.0.1:58038/health
```

PostgreSQL/Redis bind to loopback only. Application startup does not create tables or run
migrations. Use only this checkout's Compose project; never prune Docker, flush Redis,
downgrade the public schema or delete shared resources. Linux/macOS use `.venv/bin/python`.

## Host development

```powershell
.\.venv\Scripts\python.exe scripts\run_local.py
```

The supplied launcher binds the host API to loopback, using the configured `APP_PORT`.
Swagger documentation is available locally at `/docs`; it is never forwarded by the gateway.
Settings changes require a normal host process restart. For Docker, recreate affected
runtime containers with `docker compose --profile runtime up -d --no-deps --wait api worker beat`;
a restart alone does not refresh container environment values.

## API configuration — placeholders only

Edit your ignored `.env` privately. Leave live/paid gates disabled for normal development:

```dotenv
WHATSAPP_BACKEND=mock
WHATSAPP_REAL_CALLS_ENABLED=false
STT_PROVIDER=mock
EXTRACTION_PROVIDER=mock
TTS_PROVIDER=mock
PAID_APIS_ENABLED=false
VOICE_REPLIES_ENABLED=false
OPENAI_API_KEY="" # Intentionally empty placeholder
ELEVENLABS_API_KEY="" # Intentionally empty placeholder
WHATSAPP_ACCESS_TOKEN="" # Intentionally empty placeholder
WHATSAPP_VERIFY_TOKEN="" # Intentionally empty placeholder
META_APP_SECRET="" # Intentionally empty placeholder
```

See [`.env.example`](.env.example) for model names and bounds. Empty provider keys are
intentional placeholders. Never put keys in source, shell history, commits, screenshots
or issue reports. Credentials/provider names alone do not authorize real traffic.
Published model defaults are configurable and may become deprecated; check provider
support and account access before separately approving any paid test.

| Local API | Purpose |
| --- | --- |
| `POST /api/v1/businesses` | Create a development tenant and owner |
| `POST /api/v1/auth/login` | Obtain a private bearer session |
| `PUT /api/v1/whatsapp/channels` | Owner registers an authorized phone/WABA pair idempotently |
| `PUT /api/v1/whatsapp/identities` | Link that channel to the authenticated owner's WhatsApp identity |
| `GET/POST /api/v1/whatsapp/webhook` | Meta challenge / signed message and status callbacks |

Owner/tenant IDs come from bearer authentication, not message claims. No incoming webhook
automatically registers a channel or owner. An unknown channel is acknowledged without
creating work and emits `channel_unmapped`. Do not register fictional Dashboard sample
identifiers as real business assets or bypass provider restrictions.

## Mock demonstrations

After local services and migrations are ready:

```powershell
.\.venv\Scripts\python.exe scripts\demo_voice_sale.py --payment cash
.\.venv\Scripts\python.exe scripts\demo_voice_sale.py --payment credit
.\.venv\Scripts\python.exe scripts\smoke_runtime.py
```

The isolated demos create a uniquely owned disposable PostgreSQL schema, seed a synthetic
PKR shop with 100 kg Sugar and Urdu/Hindi/Roman Urdu aliases, ask cash/credit, create a
PKR1800 draft for 10 kg at PKR180/kg and require an explicit owner WhatsApp confirmation.
Only synthetic fixture confirmation posts; stock becomes 90 kg and duplicates cannot
post again. Credit requires a customer. The schema is removed afterward; actual public
business data is preserved. Mock TTS generates synthetic transport audio, not intelligible
speech. Provider/language accuracy cannot be established from these fixtures.

## Testing

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```

Default tests use isolated in-memory resources and mock external HTTP. Real FFmpeg tests
need local codecs. To run all infrastructure/concurrency tests against only your own
configured local PostgreSQL and Redis:

```powershell
$env:RUN_INTEGRATION='1'
.\.venv\Scripts\python.exe -m pytest --cov=whatsapp_assistant --cov-report=term
Remove-Item Env:\RUN_INTEGRATION
.\.venv\Scripts\python.exe -m alembic check
```

PostgreSQL mutation tests migrate and remove only their own unique `test_milestones_*`
schema. They never reset the public schema. Do not point tests at another project's DB.
Release-specific validation is recorded in [the verification report](docs/VERIFICATION.md).

## Security design

- Password hashing and expiring hashed bearer tokens; tenant-scoped records/composite FKs.
- Business row locks, server-side Decimal totals, immutable drafts and explicit confirmations.
- Constant-time raw-body webhook HMAC, exact channel mapping and owner nonce checks.
- Durable unique message/idempotency constraints, lease fencing, bounded retries and ordering.
- Uncertain real delivery is quarantined; provider timeouts never justify blind resending.
- Media URL/protocol allowlists, bounded FFmpeg processing, redacted diagnostics and no
  tokens/phone numbers/message content in supplied request logs.
- Independent paid/live opt-in, bounded duration/text/tokens and pre-call usage reservations.
  Reservation estimates are not guaranteed provider billing ceilings.
- `.env`, audio, runtime output, database files, logs and virtual environments are ignored.
  Local private artifacts are not encrypted: protect filesystem access and retention.

See [security guidance](SECURITY.md) and [public release scope](docs/PUBLIC_RELEASE.md).

## Current limitations

- Real WhatsApp production send/receive has **not** been fully verified; this application
  is **not production-ready**. Callback transport tests are not production acceptance.
- Account eligibility, recipient consent, provider access and webhook reachability require
  separate authorized checks. No restriction-bypass workflow is supported.
- Urdu/Hindi provider contracts and deterministic mock extraction are implemented, but
  accuracy/intelligibility require independent human evaluation. Regional-language
  fixtures are illustrative, not acoustic benchmarks. Missing confidence asks clarification.
- Broader tax, returns/reversals, invoice allocation, valuation/COGS and retention policies
  remain incomplete. No customer-facing dashboard is provided.
- A temporary HTTPS tunnel is optional and must target the webhook-only gateway, never
  the full API. It is not created by installation and does not provide production hosting.

## Future improvements

Native-speaker clean/noisy/code-switching evaluations; broader intent and entity benchmarks;
reviewed retention and human handoff; finer staff roles and rate limits; returns/reversals,
invoice settlement allocation and accounting extensions; renewed provider compatibility
checks and controlled real WhatsApp acceptance after account authorization.
