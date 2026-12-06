import pytest
from sqlalchemy import func, select
from test_jobs import business_id, incoming
from test_whatsapp import payload, signed_post

from whatsapp_assistant.db.jobs import ProcessingJob
from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppIdentity, WhatsAppInbound


def pytest_generate_tests(metafunc):
    if "client" in metafunc.fixturenames:
        metafunc.parametrize(
            "client",
            ["sqlite", pytest.param("postgres", marks=pytest.mark.integration)],
            indirect=True,
        )


def test_owner_registration_is_idempotent_and_never_reassigns(client, tenant, tenant_factory):
    headers = tenant[1]
    values = {"phone_number_id": "123456789", "waba_id": "987654321"}
    assert client.put("/api/v1/whatsapp/channels", json=values).status_code == 401
    first = client.put("/api/v1/whatsapp/channels", headers=headers, json=values)
    assert first.status_code == 200 and first.json()["integration_mode"] == "mock"
    staff_payload = {"name": "Staff", "email": "staff@example.test", "password": "staff-password!"}
    assert client.post("/api/v1/users", headers=headers, json=staff_payload).status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={
            "business_id": tenant[0]["business"]["id"],
            "email": staff_payload["email"],
            "password": staff_payload["password"],
        },
    ).json()
    staff_headers = {"Authorization": "Bearer " + login["access_token"]}
    assert (
        client.put("/api/v1/whatsapp/channels", headers=staff_headers, json=values).status_code
        == 403
    )
    assert (
        client.put("/api/v1/whatsapp/channels", headers=headers, json=values).json() == first.json()
    )
    _, other_headers = tenant_factory()
    assert (
        client.put("/api/v1/whatsapp/channels", headers=other_headers, json=values).status_code
        == 409
    )
    assert (
        client.put(
            "/api/v1/whatsapp/channels", headers=headers, json={**values, "waba_id": "111111111"}
        ).status_code
        == 409
    )
    identity = {"channel_id": first.json()["id"], "wa_id": "12025550123"}
    linked = client.put("/api/v1/whatsapp/identities", headers=headers, json=identity)
    assert linked.status_code == 200
    assert (
        client.put("/api/v1/whatsapp/identities", headers=headers, json=identity).json()
        == linked.json()
    )
    assert (
        client.put("/api/v1/whatsapp/identities", headers=other_headers, json=identity).status_code
        == 404
    )
    assert (
        client.put(
            "/api/v1/whatsapp/identities",
            headers=headers,
            json={**identity, "wa_id": "12025550199"},
        ).status_code
        == 409
    )
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(WhatsAppChannel)) == 1
        assert session.scalar(select(func.count()).select_from(WhatsAppIdentity)) == 1
    client.app.state.settings.whatsapp_backend = "real"
    assert client.put("/api/v1/whatsapp/channels", headers=headers, json=values).status_code == 409


def test_registered_pair_routes_only_to_authenticated_owner_tenant(
    client, tenant, tenant_factory, wa_channel
):
    other, _ = tenant_factory()
    incoming(client, "wamid.registered")
    incoming(client, "wamid.registered")
    unknown = payload("wamid.unknown")
    unknown["entry"][0]["id"] = "111111111"
    assert signed_post(client, unknown).json()["messages"] == 0
    with client.app.state.session_factory() as session:
        inbox = session.scalar(select(WhatsAppInbound))
        assert inbox.business_id == business_id(tenant)
        assert str(inbox.business_id) != other["business"]["id"]
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1
        assert session.scalar(select(func.count()).select_from(WhatsAppChannel)) == 1
