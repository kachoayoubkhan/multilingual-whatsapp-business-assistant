# Repository instructions

- Local development only. No cloud deployment or paid API calls without explicit approval.
- Keep AI and WhatsApp mocked by default; credentials alone never authorize traffic.
- Never publish credentials, recordings, runtime outputs, logs or personal identifiers.
- Use owner bearer authentication and tenant-scoped queries/composite foreign keys.
- Use Decimal, immutable financial drafts, explicit WhatsApp confirmation and atomic posting.
- Preserve durable inbox/jobs/outbox, HMAC validation, deduplication and lease fencing.
- Never alter unrelated Docker resources; use isolated Compose names, ports and volumes.
- Use uv sync --locked. Run pytest, ruff check and ruff format --check.
- Infrastructure tests are opt-in and use uniquely owned disposable test schemas only.
- Do not claim production readiness or verified production WhatsApp messaging.
