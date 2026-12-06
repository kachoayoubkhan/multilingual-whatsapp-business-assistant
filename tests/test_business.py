from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from whatsapp_assistant.db.business import AccessToken, User


def test_registration_authentication_and_logout(client, tenant, session):
    data, headers = tenant
    assert client.get("/api/v1/business", headers=headers).json()["id"] == data["business"]["id"]
    assert "password" not in str(data["user"])
    user = session.scalar(select(User))
    assert "test-password-123!" not in user.password_hash
    token = session.scalar(select(AccessToken))
    assert token.token_hash != data["access_token"]
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer bad"}).status_code == 401
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_login_failure_expiration_and_business_scope(client, tenant, session):
    data, headers = tenant
    body = {
        "business_id": data["business"]["id"],
        "email": "OWNER@example.test",
        "password": "test-password-123!",
    }
    assert client.post("/api/v1/auth/login", json=body).status_code == 200
    assert (
        client.post("/api/v1/auth/login", json={**body, "password": "wrong-password!"}).status_code
        == 401
    )
    assert (
        client.post("/api/v1/auth/login", json={**body, "business_id": str(uuid4())}).status_code
        == 401
    )
    for token in session.scalars(select(AccessToken)):
        token.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_duplicate_business_code(client, tenant):
    data, _ = tenant
    response = client.post(
        "/api/v1/businesses",
        json={
            "code": data["business"]["code"],
            "name": "Duplicate",
            "owner_name": "Owner",
            "email": "owner@example.test",
            "password": "test-password-123!",
        },
    )
    assert response.status_code == 409


@pytest.mark.parametrize(
    "resource,payload",
    [
        ("products", {"sku": "abc", "name": "Rice", "sale_price": "12.34"}),
        ("customers", {"code": "abc", "name": "Customer"}),
        ("suppliers", {"code": "abc", "name": "Supplier"}),
    ],
)
def test_master_crud_and_tenant_isolation(client, tenant_factory, resource, payload):
    a, ha = tenant_factory()
    _, hb = tenant_factory()
    path = f"/api/v1/{resource}"
    record = client.post(path, json=payload, headers=ha)
    assert record.status_code == 201, record.text
    record_id = record.json()["id"]
    assert record.json()["business_id"] == a["business"]["id"]
    assert client.post(path, json=payload, headers=ha).status_code == 409
    assert client.post(path, json=payload, headers=hb).status_code == 201
    assert len(client.get(path, headers=ha).json()) == 1
    for method in ["get", "put", "delete"]:
        kwargs = {"json": payload} if method == "put" else {}
        assert (
            getattr(client, method)(f"{path}/{record_id}", headers=hb, **kwargs).status_code == 404
        )
    assert (
        client.put(
            f"{path}/{record_id}", json={**payload, "name": "Updated"}, headers=ha
        ).status_code
        == 200
    )
    assert client.delete(f"{path}/{record_id}", headers=ha).json()["active"] is False
    assert client.get(path, headers=ha).json() == []
    assert len(client.get(path + "?include_inactive=true", headers=ha).json()) == 1
    assert (
        client.post(
            path, headers=ha, json={**payload, "business_id": a["business"]["id"]}
        ).status_code
        == 422
    )


def test_staff_read_only_and_deactivation(client, tenant):
    data, headers = tenant
    user_payload = {"name": "Staff", "email": "staff@example.test", "password": "staff-password!"}
    staff = client.post("/api/v1/users", headers=headers, json=user_payload)
    assert staff.status_code == 201
    assert client.post("/api/v1/users", headers=headers, json=user_payload).status_code == 409
    login = client.post(
        "/api/v1/auth/login",
        json={
            "business_id": data["business"]["id"],
            "email": user_payload["email"],
            "password": user_payload["password"],
        },
    ).json()
    staff_headers = {"Authorization": f"Bearer {login['access_token']}"}
    assert client.get("/api/v1/products", headers=staff_headers).status_code == 200
    assert (
        client.post(
            "/api/v1/customers", headers=staff_headers, json={"code": "X", "name": "X"}
        ).status_code
        == 403
    )
    assert client.get("/api/v1/users", headers=staff_headers).status_code == 403
    assert (
        client.put(
            f"/api/v1/users/{staff.json()['id']}",
            headers=headers,
            json={"name": "Disabled", "active": False},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/auth/me", headers=staff_headers).status_code == 401
    assert (
        client.put(
            f"/api/v1/users/{data['user']['id']}",
            headers=headers,
            json={"name": "Owner", "active": False},
        ).status_code
        == 409
    )


@pytest.mark.parametrize("price", ["-1", "1.001", "NaN", "Infinity", 1.25, True])
def test_money_validation(client, tenant, price):
    _, headers = tenant
    assert (
        client.post(
            "/api/v1/products",
            headers=headers,
            json={
                "sku": "A",
                "name": "A",
                "sale_price": price,
            },
        ).status_code
        == 422
    )
