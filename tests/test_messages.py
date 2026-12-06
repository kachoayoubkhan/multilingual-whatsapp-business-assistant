import pytest
from sqlalchemy import func, select

from whatsapp_assistant.db.models import Message


@pytest.mark.parametrize("language", ["en", "ur", "ar"])
def test_mock_message_persisted_in_requested_language(client, session, language):
    response = client.post(
        "/api/v1/messages",
        json={
            "recipient": "+12025550100",
            "text": "Local test",
            "language": language,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["language"] == language
    assert body["delivery_status"] == "mock_sent"
    assert body["provider_message_id"].startswith("mock-")
    stored = session.scalar(select(Message))
    assert str(stored.id) == body["id"]
    assert stored.reply_text == body["reply_text"]
    assert stored.incoming_text == "Local test"
    if language == "ur":
        assert "شکریہ" in body["reply_text"]
    if language == "ar":
        assert "شكراً" in body["reply_text"]


@pytest.mark.parametrize(
    "change",
    [
        {"text": "   "},
        {"text": "x" * 4097},
        {"recipient": "invalid"},
        {"language": "unknown"},
        {"unexpected": "field"},
    ],
)
def test_invalid_message_has_no_side_effects(client, session, change):
    payload = {"recipient": "+12025550100", "text": "Hello", **change}
    assert client.post("/api/v1/messages", json=payload).status_code == 422
    assert session.scalar(select(func.count()).select_from(Message)) == 0
