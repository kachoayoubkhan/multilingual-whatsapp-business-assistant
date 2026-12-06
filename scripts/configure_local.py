"""Create a private local environment without overwriting existing configuration."""

import secrets
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def available_port(preferred: int) -> int:
    for port in range(preferred, preferred + 100):
        try:
            with socket.socket() as sock:
                # Exclusive bind catches occupied Windows ports without reusing them.
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
    raise RuntimeError(f"No available port near {preferred}")


def main() -> None:
    destination = ROOT / ".env"
    if destination.exists():
        print("Existing .env preserved; review ports manually if services conflict.")
        return
    replacements = {
        "wa-assignment3-local-change-me": f"wa-assignment3-local-{secrets.token_hex(4)}",
        "replace-with-random-local-password": secrets.token_hex(24),
        "replace-with-another-random-local-password": secrets.token_hex(24),
        "APP_PORT=58037": f"APP_PORT={available_port(58037)}",
        "POSTGRES_PORT=55437": f"POSTGRES_PORT={available_port(55437)}",
        "REDIS_PORT=56387": f"REDIS_PORT={available_port(56387)}",
    }
    content = (ROOT / ".env.example").read_text(encoding="utf-8")
    for old, new in replacements.items():
        content = content.replace(old, new)
    with destination.open("x", encoding="utf-8") as file:
        file.write(content)
    print("Created private .env with random local passwords and available ports.")


if __name__ == "__main__":
    main()
