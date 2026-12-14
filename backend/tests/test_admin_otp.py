"""Admin login by email code (OTP). Email sending is always mocked."""
import pytest

from services import admin_auth_service
from tests.conftest import TEST_ADMIN_EMAIL, TEST_SETUP_KEY

REQUEST_CODE = "/api/admin/auth/request-code"
VERIFY_CODE = "/api/admin/auth/verify-code"
SMTP_TEST = "/api/admin/auth/smtp-test"


def request_code(client, email=TEST_ADMIN_EMAIL):
    return client.post(REQUEST_CODE, json={"email": email})


def verify(client, code, email=TEST_ADMIN_EMAIL):
    return client.post(VERIFY_CODE, json={"email": email, "code": code})


def wrong_code_for(code):
    return "100000" if code != "100000" else "100001"


# ---------- request a code ----------


def test_request_code_sends_a_six_digit_code(client, sent_emails):
    response = request_code(client)

    assert response.status_code == 200
    assert response.json() == {"message": "Verification code sent.", "expires_in_seconds": 300}
    assert len(sent_emails) == 1
    recipient, code = sent_emails[0]
    assert recipient == TEST_ADMIN_EMAIL
    assert code.isdigit() and len(code) == 6


@pytest.mark.parametrize("email", ["attacker@example.com", "admin@example.org", "xadmin@example.com"])
def test_request_code_for_other_email_is_forbidden(client, sent_emails, email):
    response = request_code(client, email=email)

    assert response.status_code == 403
    assert response.json()["detail"] == "Email is not authorized for admin access."
    assert sent_emails == []


@pytest.mark.parametrize("email", ["Admin@Example.com", "  admin@example.com  ", "ADMIN@EXAMPLE.COM"])
def test_request_code_ignores_case_and_spaces_in_email(client, sent_emails, email):
    assert request_code(client, email=email).status_code == 200
    assert sent_emails[0][0] == TEST_ADMIN_EMAIL


@pytest.mark.parametrize("payload", [{}, {"email": "a@b"}, {"email": None}], ids=["missing", "too-short", "null"])
def test_request_code_rejects_invalid_body(client, sent_emails, payload):
    assert client.post(REQUEST_CODE, json=payload).status_code == 422
    assert sent_emails == []


def test_request_code_fails_cleanly_when_no_email_provider_is_set(client):
    # Not mocked on purpose: with no SMTP or Resend settings the code never opens a connection.
    response = request_code(client)

    assert response.status_code == 500
    assert "Email provider is not configured" in response.json()["detail"]


# ---------- verify a code ----------


def test_correct_code_returns_a_working_token(client, sent_emails):
    request_code(client)

    response = verify(client, sent_emails[0][1])

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in_seconds"] == 3600

    listed = client.get("/api/admin/questions", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert listed.status_code == 200


def test_wrong_code_is_rejected(client, sent_emails):
    request_code(client)

    response = verify(client, wrong_code_for(sent_emails[0][1]))

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid code."


def test_verify_without_requesting_a_code_is_rejected(client):
    response = verify(client, "123456")

    assert response.status_code == 401
    assert response.json()["detail"] == "No active code found."


def test_code_can_be_used_only_once(client, sent_emails):
    request_code(client)
    code = sent_emails[0][1]

    assert verify(client, code).status_code == 200
    assert verify(client, code).status_code == 401


def test_code_for_one_email_does_not_work_for_another(client, sent_emails):
    request_code(client)

    response = verify(client, sent_emails[0][1], email="other@example.com")

    assert response.status_code == 401


def test_new_code_replaces_the_old_one(client, sent_emails, monkeypatch):
    codes = iter([11111, 22222])  # randbelow results: the codes become 111111 and 122222
    monkeypatch.setattr(admin_auth_service.secrets, "randbelow", lambda _: next(codes))
    request_code(client)
    request_code(client)

    assert [code for _, code in sent_emails] == ["111111", "122222"]
    assert verify(client, "111111").status_code == 401
    assert verify(client, "122222").status_code == 200


def test_code_with_spaces_around_it_is_accepted(client, sent_emails):
    request_code(client)

    assert verify(client, f" {sent_emails[0][1]} ").status_code == 200


@pytest.mark.parametrize(
    "seconds_after_request, expected_status",
    [(299, 200), (300, 200), (301, 401)],
    ids=["before-expiry", "at-expiry", "after-expiry"],
)
def test_code_expires_after_five_minutes(client, sent_emails, monkeypatch, seconds_after_request, expected_status):
    monkeypatch.setattr(admin_auth_service.time, "time", lambda: 1_000_000)
    request_code(client)

    monkeypatch.setattr(admin_auth_service.time, "time", lambda: 1_000_000 + seconds_after_request)
    response = verify(client, sent_emails[0][1])

    assert response.status_code == expected_status
    if expected_status == 401:
        assert response.json()["detail"] == "Code expired."


def test_correct_code_on_fifth_attempt_still_works(client, sent_emails):
    request_code(client)
    code = sent_emails[0][1]

    for _ in range(4):
        assert verify(client, wrong_code_for(code)).json()["detail"] == "Invalid code."

    assert verify(client, code).status_code == 200


def test_code_is_locked_after_five_wrong_attempts(client, sent_emails):
    request_code(client)
    code = sent_emails[0][1]

    for _ in range(5):
        assert verify(client, wrong_code_for(code)).json()["detail"] == "Invalid code."

    sixth = verify(client, code)
    assert sixth.status_code == 401
    assert sixth.json()["detail"] == "Too many attempts."
    # The code is gone now, so even the right code needs a new request.
    assert verify(client, code).json()["detail"] == "No active code found."


@pytest.mark.parametrize(
    "payload",
    [
        {"email": TEST_ADMIN_EMAIL},
        {"code": "123456"},
        {"email": TEST_ADMIN_EMAIL, "code": "123"},
        {"email": TEST_ADMIN_EMAIL, "code": "12345678901"},
    ],
    ids=["no-code", "no-email", "code-3-chars", "code-11-chars"],
)
def test_verify_rejects_invalid_body(client, payload):
    assert client.post(VERIFY_CODE, json=payload).status_code == 422


# ---------- SMTP test endpoint (protected by the setup key) ----------


@pytest.mark.parametrize("headers", [{}, {"x-admin-key": "wrong"}], ids=["no-key", "wrong-key"])
def test_smtp_test_needs_the_setup_key(client, sent_emails, headers):
    response = client.post(SMTP_TEST, json={"email": TEST_ADMIN_EMAIL}, headers=headers)

    assert response.status_code == 401
    assert sent_emails == []


def test_smtp_test_does_not_accept_a_bearer_token(client, sent_emails, admin_headers):
    response = client.post(SMTP_TEST, json={"email": TEST_ADMIN_EMAIL}, headers=admin_headers)

    assert response.status_code == 401


def test_smtp_test_sends_a_test_email(client, sent_emails):
    response = client.post(SMTP_TEST, json={"email": TEST_ADMIN_EMAIL}, headers={"x-admin-key": TEST_SETUP_KEY})

    assert response.status_code == 200
    assert response.json() == {"ok": True, "message": f"SMTP is configured. Test email sent to {TEST_ADMIN_EMAIL}."}
    assert sent_emails == [(TEST_ADMIN_EMAIL, "123456")]


def test_smtp_test_refuses_other_emails(client, sent_emails):
    response = client.post(SMTP_TEST, json={"email": "other@example.com"}, headers={"x-admin-key": TEST_SETUP_KEY})

    assert response.status_code == 403
    assert sent_emails == []
