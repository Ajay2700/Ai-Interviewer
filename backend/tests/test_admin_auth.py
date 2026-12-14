"""Admin endpoints: no token, bad token, valid token, static key fallback."""
import json
import time

import pytest

from core.config import settings
from services import admin_auth_service
from services.admin_auth_service import _b64, _sign_payload, create_admin_token, verify_admin_token
from tests.conftest import TEST_ADMIN_EMAIL, TEST_SETUP_KEY

QUESTION = {"company": "Acme", "role": "backend developer", "difficulty": "easy", "question": "What is an index?"}

PROTECTED = [
    ("get", "/api/admin/questions", None),
    ("post", "/api/admin/question", QUESTION),
    ("put", "/api/admin/question/1", QUESTION),
    ("delete", "/api/admin/question/1", None),
]
PROTECTED_IDS = ["list", "create", "update", "delete"]


def call(client, method, path, body, headers):
    return client.request(method, path, json=body, headers=headers)


def make_token(email=TEST_ADMIN_EMAIL, expires_in=3600):
    """Build a correctly signed token with a chosen email and expiry."""
    now = int(time.time())
    payload = json.dumps({"email": email, "iat": now, "exp": now + expires_in}, separators=(",", ":")).encode()
    return f"{_b64(payload)}.{_sign_payload(payload)}"


# ---------- no token ----------


@pytest.mark.parametrize("method, path, body", PROTECTED, ids=PROTECTED_IDS)
def test_protected_endpoint_without_token_returns_401(client, method, path, body):
    response = call(client, method, path, body, headers={})

    assert response.status_code == 401
    assert response.json()["detail"] == "Missing admin authentication."


@pytest.mark.parametrize(
    "authorization",
    ["", "Bearer", "Basic dXNlcjpwYXNz", "bearer lowercase-scheme", "Token abc"],
    ids=["empty", "scheme-only", "basic", "lowercase-bearer", "other-scheme"],
)
def test_wrong_authorization_scheme_returns_401(client, authorization):
    response = client.get("/api/admin/questions", headers={"Authorization": authorization})

    assert response.status_code == 401
    assert response.json()["detail"] == "Missing admin authentication."


# ---------- bad token ----------


@pytest.mark.parametrize("method, path, body", PROTECTED, ids=PROTECTED_IDS)
def test_protected_endpoint_with_garbage_token_returns_401(client, method, path, body):
    response = call(client, method, path, body, headers={"Authorization": "Bearer not-a-real-token"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired admin token."


def bad_tokens():
    good = make_token()
    payload_part, signature = good.split(".")
    other_payload = make_token(email="attacker@example.com").split(".")[0]
    return {
        "empty": "",
        "no-dot": "abcdef",
        "bad-base64": "%%%.abc",
        "wrong-signature": f"{payload_part}.{'0' * 64}",
        "signature-cut-short": f"{payload_part}.{signature[:-1]}",
        "payload-swapped": f"{other_payload}.{signature}",
        "expired": make_token(expires_in=-1),
        "email-not-allowed": make_token(email="attacker@example.com"),
        "email-empty": make_token(email=""),
    }


@pytest.mark.parametrize("name", list(bad_tokens()))
def test_bad_token_returns_401(client, name):
    response = client.get("/api/admin/questions", headers={"Authorization": f"Bearer {bad_tokens()[name]}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired admin token."


def test_token_signed_with_another_secret_is_rejected(client, monkeypatch):
    monkeypatch.setattr(settings, "admin_auth_secret", "some-other-secret")
    foreign_token = make_token()
    monkeypatch.undo()

    response = client.get("/api/admin/questions", headers={"Authorization": f"Bearer {foreign_token}"})

    assert response.status_code == 401


def test_bad_token_cannot_create_a_question(client, admin_headers):
    client.post("/api/admin/question", json=QUESTION, headers={"Authorization": "Bearer forged.token"})

    assert client.get("/api/admin/questions", headers=admin_headers).json() == []


# ---------- valid token ----------


def test_valid_token_can_list_questions(client, admin_headers):
    response = client.get("/api/admin/questions", headers=admin_headers)

    assert response.status_code == 200
    assert response.json() == []


def test_token_that_expires_in_the_future_is_accepted(client):
    response = client.get("/api/admin/questions", headers={"Authorization": f"Bearer {make_token(expires_in=60)}"})

    assert response.status_code == 200


def test_token_lifetime_is_one_hour():
    assert create_admin_token(TEST_ADMIN_EMAIL)["expires_in_seconds"] == 3600


def test_token_stops_working_after_one_hour(monkeypatch):
    token = create_admin_token(TEST_ADMIN_EMAIL)["access_token"]
    assert verify_admin_token(token) == TEST_ADMIN_EMAIL

    real_now = time.time()
    monkeypatch.setattr(admin_auth_service.time, "time", lambda: real_now + 3601)

    with pytest.raises(Exception) as error:
        verify_admin_token(token)
    assert error.value.status_code == 401


def test_token_email_is_stored_in_lower_case():
    token = create_admin_token("  Admin@Example.COM ")["access_token"]

    assert verify_admin_token(token) == TEST_ADMIN_EMAIL


# ---------- static admin key fallback ----------


def test_admin_key_is_ignored_when_fallback_is_off(client):
    response = client.get("/api/admin/questions", headers={"x-admin-key": TEST_SETUP_KEY})

    assert response.status_code == 401


def test_admin_key_works_when_fallback_is_on(client, monkeypatch):
    monkeypatch.setattr(settings, "allow_admin_key_fallback", True)

    response = client.get("/api/admin/questions", headers={"x-admin-key": TEST_SETUP_KEY})

    assert response.status_code == 200


@pytest.mark.parametrize("key", ["wrong-key", TEST_SETUP_KEY + "x", TEST_SETUP_KEY.upper()])
def test_wrong_admin_key_is_rejected_even_when_fallback_is_on(client, monkeypatch, key):
    monkeypatch.setattr(settings, "allow_admin_key_fallback", True)

    response = client.get("/api/admin/questions", headers={"x-admin-key": key})

    assert response.status_code == 401
