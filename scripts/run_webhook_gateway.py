"""Start a local webhook-only origin; never launches a public tunnel."""

import argparse
import logging
import socket

import uvicorn

from whatsapp_assistant.webhook_gateway import create_gateway


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=58039)
    parser.add_argument("--upstream-port", type=int, default=58038)
    args = parser.parse_args()
    # Verification query strings contain a secret; HTTP client debug logs are unsuitable.
    for logger in ("httpx", "httpcore"):
        logging.getLogger(logger).disabled = True
    if not 1024 <= args.port <= 65535 or args.port == args.upstream_port:
        parser.error("Select a distinct unprivileged gateway port")
    # Check availability without killing or displacing any existing listener.
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", args.port))
        except OSError:
            parser.error("Gateway port unavailable; choose another unused local port")
    uvicorn.run(
        create_gateway(upstream_port=args.upstream_port),
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        proxy_headers=False,
        server_header=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
