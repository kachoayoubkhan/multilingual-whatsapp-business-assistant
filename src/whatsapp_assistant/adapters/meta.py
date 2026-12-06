"""Official Cloud API transport. No external request is made during construction."""

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from whatsapp_assistant.adapters.contracts import DeliveryReceipt


class ProviderError(Exception):
    def __init__(self, code="provider_failure", *, retryable=False, uncertain=False):
        super().__init__(code)  # Never retain request URLs, credentials, or provider bodies.
        self.code, self.retryable, self.uncertain = code, retryable, uncertain


@dataclass(frozen=True)
class AudioMedia:
    content: bytes
    mime_type: str


class MetaWhatsAppAdapter:
    def __init__(self, settings, phone_number_id, *, client=None):
        self.settings = settings
        self.phone_number_id = phone_number_id
        if not re.fullmatch(r"[0-9]{1,64}", phone_number_id):
            raise ProviderError("invalid_phone_mapping")
        self.base = f"https://graph.facebook.com/{settings.whatsapp_graph_api_version}"
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(15, connect=5), follow_redirects=False, trust_env=False
        )
        self.owns_client = client is None

    def close(self):
        if self.owns_client:
            self.client.close()

    def _authorize(self):
        if (
            self.settings.app_env == "test"
            or self.settings.whatsapp_backend != "real"
            or not self.settings.whatsapp_real_calls_enabled
            or not self.settings.whatsapp_access_token.get_secret_value()
        ):
            # Test transports are allowed only if explicitly injected; never a real socket in tests.
            if not (
                self.settings.app_env == "test"
                and isinstance(self.client._transport, httpx.MockTransport)
            ):
                raise ProviderError("real_operations_disabled")
        return {"Authorization": "Bearer " + self.settings.whatsapp_access_token.get_secret_value()}

    def _request(self, method, url, *, sending=False, **kwargs):
        try:
            response = self.client.request(method, url, headers=self._authorize(), **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise ProviderError("connection_failure", retryable=True) from None
        except httpx.HTTPError:
            raise ProviderError(
                "transport_failure", retryable=not sending, uncertain=sending
            ) from None
        if response.status_code == 429:
            raise ProviderError("rate_limited", retryable=True)
        if response.status_code >= 500:
            raise ProviderError("upstream_failure", retryable=not sending, uncertain=sending)
        if not 200 <= response.status_code < 300:
            try:
                if response.json().get("error", {}).get("code") == 131031:
                    raise ProviderError("meta_account_disabled")
            except (ValueError, AttributeError):
                pass
            raise ProviderError("provider_rejected")
        try:
            return response.json()
        except ValueError:
            raise ProviderError("invalid_provider_response", uncertain=sending) from None

    def _send(self, recipient, payload, callback_id=None):
        if not re.fullmatch(r"[1-9][0-9]{6,14}", recipient):
            raise ProviderError("invalid_recipient")
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient,
            **payload,
        }
        if callback_id:
            body["biz_opaque_callback_data"] = str(callback_id)
        data = self._request(
            "POST", f"{self.base}/{self.phone_number_id}/messages", sending=True, json=body
        )
        try:
            return DeliveryReceipt(data["messages"][0]["id"], "accepted")
        except (KeyError, IndexError, TypeError):
            raise ProviderError("invalid_send_receipt", uncertain=True) from None

    def send_text(self, recipient, text, callback_id=None):
        if not 1 <= len(text) <= 4096:
            raise ProviderError("invalid_text_length")
        return self._send(recipient, {"type": "text", "text": {"body": text}}, callback_id)

    def send_audio(self, recipient, media_id, callback_id=None):
        if not re.fullmatch(r"[0-9]{1,128}", media_id):
            raise ProviderError("invalid_media_id")
        return self._send(recipient, {"type": "audio", "audio": {"id": media_id}}, callback_id)

    def upload_audio(self, content, mime_type="audio/ogg"):
        if mime_type not in {"audio/ogg", "audio/mpeg", "audio/mp4", "audio/aac", "audio/amr"}:
            raise ProviderError("unsupported_audio_type")
        if not 0 < len(content) <= self.settings.media_max_bytes:
            raise ProviderError("media_size_limit")
        data = self._request(
            "POST",
            f"{self.base}/{self.phone_number_id}/media",
            data={"messaging_product": "whatsapp", "type": mime_type},
            files={"file": ("audio.ogg", content, mime_type)},
        )
        if not isinstance(data.get("id"), str) or not re.fullmatch(r"[0-9]{1,128}", data["id"]):
            raise ProviderError("invalid_media_response")
        return data["id"]

    def download_audio(self, media_id):
        if not re.fullmatch(r"[0-9]{1,128}", media_id):
            raise ProviderError("invalid_media_id")
        data = self._request(
            "GET", f"{self.base}/{media_id}", params={"phone_number_id": self.phone_number_id}
        )
        url = data.get("url", "")
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname
            not in {
                "lookaside.fbsbx.com",
                "graph.facebook.com",
                "attachment.fbsbx.com",
            }
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 443}
        ):
            raise ProviderError("unsafe_media_url")
        mime = data.get("mime_type", "").split(";")[0]
        if mime not in {"audio/ogg", "audio/mpeg", "audio/mp4", "audio/aac", "audio/amr"}:
            raise ProviderError("unsupported_audio_type")
        if (
            not isinstance(data.get("file_size"), int)
            or not 0 < data["file_size"] <= self.settings.media_max_bytes
        ):
            raise ProviderError("media_size_limit")
        try:
            with self.client.stream("GET", url, headers=self._authorize()) as response:
                if response.status_code != 200:
                    raise ProviderError(
                        "media_download_failed", retryable=response.status_code >= 500
                    )
                content = bytearray()
                for chunk in response.iter_bytes(65536):
                    content.extend(chunk)
                    if len(content) > self.settings.media_max_bytes:
                        raise ProviderError("media_size_limit")
        except httpx.HTTPError:
            raise ProviderError("media_download_failed", retryable=True) from None
        if len(content) != data["file_size"]:
            raise ProviderError("media_length_mismatch", retryable=True)
        if data.get("sha256") and hashlib.sha256(content).hexdigest() != data["sha256"]:
            raise ProviderError("media_digest_mismatch")
        return AudioMedia(bytes(content), mime)
