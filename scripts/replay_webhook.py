"""Sign and replay a synthetic webhook locally; never contacts Meta."""

import argparse
import hashlib
import hmac
import json
import urllib.request
from urllib.parse import urlsplit
from uuid import uuid4

from whatsapp_assistant.core.config import get_settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:58038")
    parser.add_argument("--phone-number-id", required=True)
    parser.add_argument("--waba-id", required=True)
    parser.add_argument("--sender", default="12025550123")
    parser.add_argument("--message-id", default=None)
    parser.add_argument("--text", default="Hello from the local replay fixture")
    parser.add_argument("--audio", action="store_true")
    args = parser.parse_args()
    if urlsplit(args.base_url).hostname not in {"127.0.0.1", "localhost"}:
        parser.error("Replay is restricted to localhost")
    secret = get_settings().meta_app_secret.get_secret_value()
    if not secret:
        parser.error("Configure META_APP_SECRET in the ignored local .env first")
    message = {
        "id": args.message_id or "wamid.local-" + uuid4().hex,
        "from": args.sender,
        "type": "audio" if args.audio else "text",
    }
    message["audio" if args.audio else "text"] = (
        {"id": "555555", "mime_type": "audio/ogg"} if args.audio else {"body": args.text}
    )
    raw = json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": args.waba_id,
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": args.phone_number_id},
                                "messages": [message],
                            },
                        }
                    ],
                }
            ],
        }
    ).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    request = urllib.request.Request(
        args.base_url.rstrip("/") + "/api/v1/whatsapp/webhook",
        data=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        print(response.read().decode())


if __name__ == "__main__":
    main()
