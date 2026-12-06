# Security

This is a local development reference, not production software. Do not submit real keys,
recordings, phone/account IDs or private logs through public issues. Revoke/rotate any
credential exposed outside its intended boundary. Follow GitHub private vulnerability
reporting if enabled; otherwise contact the repository owner privately before disclosure.

Run all examples with mock providers and live gates false. Treat tenant mapping, raw-body
HMAC, idempotency, explicit owner confirmation, usage reservations and uncertain-send
handling as security boundaries. Never weaken them to make an integration test pass.

Before sharing changes, scan staged files and history with Gitleaks using full redaction.
`.gitignore` does not remove committed secrets. Private outputs and recordings are excluded
from this repository and must remain local. Review unexpected high-entropy/identifier
findings; do not blanket-ignore them.
