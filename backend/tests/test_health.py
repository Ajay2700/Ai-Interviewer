"""/health, Swagger docs and the documented route list."""
import pytest

import core.database as db_module
from services import ai_provider

DOCUMENTED_ROUTES = [
    ("get", "/api/interview/start"),
    ("post", "/api/interview/next"),
    ("post", "/api/interview/answer"),
    ("get", "/api/interview/usage"),
    ("post", "/api/interview/proctor-log"),
    ("post", "/api/admin/auth/request-code"),
    ("post", "/api/admin/auth/verify-code"),
    ("post", "/api/admin/auth/smtp-test"),
    ("get", "/api/admin/questions"),
    ("post", "/api/admin/question"),
    ("put", "/api/admin/question/{question_id}"),
    ("delete", "/api/admin/question/{question_id}"),
]


def test_health_reports_ok_on_sqlite(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok", "db_type": "sqlite"}


def test_health_shows_last_ai_error(client):
    ai_provider.provider_failure("answer evaluation", RuntimeError("boom"))

    assert client.get("/health").json()["ai_last_error"] == "RuntimeError"


def test_health_clears_ai_error_after_success(client):
    ai_provider.provider_failure("answer evaluation", RuntimeError("boom"))
    ai_provider.provider_ok()

    assert "ai_last_error" not in client.get("/health").json()


def test_health_shows_db_fallback_reason(client, monkeypatch):
    monkeypatch.setattr(db_module, "primary_db_error", "unreachable")

    assert client.get("/health").json()["db_fallback_reason"] == "unreachable"


def test_swagger_docs_are_served(client):
    assert client.get("/docs").status_code == 200


@pytest.mark.parametrize("method, path", DOCUMENTED_ROUTES)
def test_documented_route_exists_in_openapi(client, method, path):
    paths = client.get("/openapi.json").json()["paths"]

    assert method in paths[path]


def test_openapi_has_exactly_the_documented_api_routes(client):
    paths = client.get("/openapi.json").json()["paths"]
    api_routes = {
        (method, path)
        for path, methods in paths.items()
        if path.startswith("/api/")
        for method in methods
    }

    assert api_routes == set(DOCUMENTED_ROUTES)


def test_unknown_route_returns_404(client):
    assert client.get("/api/does-not-exist").status_code == 404
