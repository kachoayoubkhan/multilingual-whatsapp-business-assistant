import httpx

from whatsapp_assistant.adapters.meta import ProviderError


class PaidHTTP:
    def __init__(self, settings, provider, *, client=None):
        self.settings, self.provider = settings, provider
        self.owned = client is None
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(settings.provider_timeout_seconds, connect=5),
            follow_redirects=False,
            trust_env=False,
        )

    def close(self):
        if self.owned:
            self.client.close()

    def request(self, endpoint, *, binary=False, **kwargs):
        if not self.settings.paid_apis_enabled:
            raise ProviderError("paid_apis_disabled")
        if self.settings.app_env == "test" and not isinstance(
            self.client._transport, httpx.MockTransport
        ):
            raise ProviderError("real_transport_forbidden_in_tests")
        key = (
            self.settings.elevenlabs_api_key
            if self.provider == "elevenlabs"
            else self.settings.openai_api_key
        ).get_secret_value()
        if not key:
            raise ProviderError("provider_key_missing")
        base = (
            "https://api.elevenlabs.io/v1"
            if self.provider == "elevenlabs"
            else "https://api.openai.com/v1"
        )
        headers = (
            {"xi-api-key": key}
            if self.provider == "elevenlabs"
            else {"Authorization": "Bearer " + key}
        )
        try:
            # Stream to enforce size bounds even when a provider declares no Content-Length.
            with self.client.stream("POST", base + endpoint, headers=headers, **kwargs) as response:
                if response.status_code != 200:
                    raise ProviderError("paid_provider_rejected")
                content = bytearray()
                limit = self.settings.media_max_bytes if binary else 256 * 1024
                for chunk in response.iter_bytes(65536):
                    content.extend(chunk)
                    if len(content) > limit:
                        raise ProviderError("paid_response_too_large")
            if binary:
                if not content:
                    raise ProviderError("empty_speech_response")
                return bytes(content)
            import json

            return json.loads(content)
        except (httpx.HTTPError, ValueError):
            raise ProviderError("paid_provider_unavailable") from None
