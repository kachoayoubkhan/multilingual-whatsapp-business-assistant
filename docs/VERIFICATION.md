# Public release verification

Verified on 6 December 2026 in the fresh sanitized release checkout with Python 3.12.

| Check | Result |
| --- | --- |
| Locked virtual environment (`uv sync --locked`) | Passed; no global dependency install |
| Default offline suite | 247 passed, 80 opt-in infrastructure tests skipped |
| Full suite against local PostgreSQL/Redis | **327 passed, zero skipped** |
| Application statement coverage, full suite | **94.62%** |
| Ruff lint and formatting | Passed |
| External provider HTTP during tests | Mocked/blocked; no paid requests |
| Production WhatsApp messaging | **Not fully verified** |

Two dependency deprecation warnings remain (OpenTelemetry and Starlette's HTTPX test
client). They do not establish application failure and were not suppressed.

The full suite used local infrastructure connection values only in process memory and
isolated disposable PostgreSQL schemas. No `.env`, database content, original virtual
environment, recording, runtime output or volume was copied. No Docker resource was
created, recreated, stopped or removed for public-release preparation.

Security review used official checksum-verified Gitleaks 8.30.1 with full redaction,
source-private-value matching and manual path/identifier review. The original repository
had zero reachable commits but 257 stored blobs, all scanned; the old `.git` was excluded.
Findings in original private runtime/config/dependency locations were excluded. The exact
staged public tree and fresh release history passed scanning with zero unresolved findings.
Private scanner reports and staged-file manifests remain ignored under `.local/release-audit`.
Empty template assignments were quoted/commented to avoid multiline detector ambiguity;
no security rule was disabled or blanket-allowlisted.

Automated secret detection is not a guarantee that every possible sensitive value can be
recognized. This project remains a development reference requiring independent security,
provider, language and accounting review before any production use.
