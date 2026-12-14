"""Startup fallback from PostgreSQL to SQLite, and database helpers."""
import pytest
from sqlalchemy import inspect

import core.database as db_module
from core.config import _normalize_database_url
from core.database import Question, _classify_db_error, get_db

# Port 1 on localhost: nothing listens there, so the connection is refused at once.
UNREACHABLE_POSTGRES = "postgresql://user:password@127.0.0.1:1/interviewer"


@pytest.fixture
def broken_primary_db(tmp_path, monkeypatch):
    """Point the app at an unreachable PostgreSQL. Everything is restored after the test."""
    fallback_file = tmp_path / "fallback.db"
    monkeypatch.setattr(db_module, "_SQLITE_FALLBACK_URL", f"sqlite:///{fallback_file}")
    monkeypatch.setattr(db_module, "engine", db_module._build_engine(UNREACHABLE_POSTGRES))
    monkeypatch.setattr(db_module, "SessionLocal", db_module.SessionLocal)
    monkeypatch.setattr(db_module, "primary_db_error", None)
    yield fallback_file
    db_module.engine.dispose()


def test_init_db_falls_back_to_sqlite_when_postgres_is_down(broken_primary_db):
    db_module.init_db()

    assert str(db_module.engine.url).startswith("sqlite")
    assert broken_primary_db.exists()
    assert db_module.primary_db_error == "unreachable"


def test_fallback_database_has_all_tables(broken_primary_db):
    db_module.init_db()

    tables = set(inspect(db_module.engine).get_table_names())

    assert tables == {"users", "questions", "usage_logs", "interview_sessions", "request_logs"}


def test_app_still_serves_requests_after_fallback(broken_primary_db, client):
    # TestClient startup runs init_db(), which has to recover by itself.
    health = client.get("/health").json()
    usage = client.get("/api/interview/usage", params={"user_id": "user-1"})

    assert health == {"status": "ok", "db": "ok", "db_type": "sqlite", "db_fallback_reason": "unreachable"}
    assert usage.status_code == 200


def test_default_questions_are_seeded_into_an_empty_bank(monkeypatch):
    monkeypatch.setattr(db_module.settings, "seed_default_questions", True)

    db_module.init_db()

    with get_db() as db:
        assert db.query(Question).count() > 0


def test_seeding_does_not_add_to_an_existing_bank(monkeypatch, add_question):
    monkeypatch.setattr(db_module.settings, "seed_default_questions", True)
    add_question()

    db_module.init_db()

    with get_db() as db:
        assert db.query(Question).count() == 1


@pytest.mark.parametrize(
    "message, expected",
    [
        ("FATAL: Tenant or user not found", "auth_failed"),
        ("password authentication failed for user x", "auth_failed"),
        ("could not translate host name db.example to address", "host_not_found"),
        ("connection timed out", "unreachable"),
        ("Connection refused", "unreachable"),
        ("something else", "RuntimeError"),
    ],
)
def test_database_errors_are_reported_as_a_short_category(message, expected):
    assert _classify_db_error(RuntimeError(message)) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("", "sqlite:///./interviewer.db"),
        ("   ", "sqlite:///./interviewer.db"),
        ("postgres://u:p@host/db", "postgresql://u:p@host/db"),
        ("postgresql://u:p@host/db", "postgresql://u:p@host/db"),
        ("sqlite:///./x.db", "sqlite:///./x.db"),
    ],
)
def test_database_url_is_normalized(raw, expected):
    assert _normalize_database_url(raw) == expected
