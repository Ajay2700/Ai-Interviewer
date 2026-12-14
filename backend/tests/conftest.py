"""Shared test setup.

The environment is set BEFORE the app is imported, because core/config.py reads
it at import time. Tests use a throwaway SQLite file and never reach OpenAI,
Whisper, SMTP or Resend: those calls are replaced by fakes in the fixtures below.
"""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

_TMP_DIR = Path(tempfile.mkdtemp(prefix="ai_interviewer_tests_"))

TEST_ADMIN_EMAIL = "admin@example.com"
TEST_SETUP_KEY = "test-setup-key"

# Dummy values only. None of these is a real key or password.
os.environ.update(
    {
        "DATABASE_URL": f"sqlite:///{_TMP_DIR / 'test.db'}",
        "OPENAI_API_KEY": "",
        "ADMIN_API_KEY": TEST_SETUP_KEY,
        "ADMIN_AUTH_SECRET": "test-only-signing-secret",
        "ADMIN_ALLOWED_EMAIL": TEST_ADMIN_EMAIL,
        "ALLOW_ADMIN_KEY_FALLBACK": "false",
        "ADMIN_OTP_TTL_SECONDS": "300",
        "SMTP_HOST": "",
        "SMTP_FROM_EMAIL": "",
        "RESEND_API_KEY": "",
        "RESEND_FROM_EMAIL": "",
        "DAILY_TOKENS_FREE": "1500",
        "DAILY_QUESTIONS_FREE": "10",
        "MAX_QUESTIONS_PER_INTERVIEW": "10",
        "MAX_AI_QUESTIONS_PER_INTERVIEW": "5",
        "NEXT_QUESTION_COOLDOWN_SECONDS": "5",
        "REQUEST_LIMIT_PER_MINUTE": "10",
        "MAX_AUDIO_UPLOAD_BYTES": str(5 * 1024 * 1024),
        "WINDOWS_BROWSER_ONLY": "false",
        "SEED_DEFAULT_QUESTIONS": "false",
        "LOG_LEVEL": "WARNING",
    }
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import core.database as db_module  # noqa: E402
from core.database import Base, Question, User, get_db, utc_now  # noqa: E402
from main import app  # noqa: E402
from services import admin_auth_service, ai_provider, openai_service, speech_service  # noqa: E402
from services.usage_service import _today_utc  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _create_tables():
    db_module.init_db()
    yield


@pytest.fixture(autouse=True)
def _clean_state():
    """Every test starts with empty tables and empty in-memory caches."""
    with get_db() as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())
        db.commit()
    admin_auth_service._otp_store.clear()
    openai_service._QUESTION_CACHE.clear()
    ai_provider.last_ai_error = None
    yield


@pytest.fixture(autouse=True)
def _no_real_ai_clients(monkeypatch):
    """Safety net: a test that forgets to mock the AI fails instead of calling out."""

    def _blocked():
        raise AssertionError("Test tried to build a real OpenAI client. Mock it.")

    monkeypatch.setattr(openai_service, "get_client", _blocked)
    monkeypatch.setattr(speech_service, "get_client", _blocked)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


# ---------- database helpers ----------


@pytest.fixture
def add_question():
    def _add(role="backend developer", difficulty="easy", question="What is an index?", company="General"):
        with get_db() as db:
            row = Question(
                company=company,
                role=role,
                difficulty=difficulty,
                question=question,
                created_at=utc_now(),
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return row.id

    return _add


@pytest.fixture
def set_user_usage():
    """Create a user row with given usage, to reach quota limits without many requests."""

    def _set(user_id, daily_questions_used=0, daily_tokens_used=0, plan="free"):
        with get_db() as db:
            db.add(
                User(
                    id=user_id,
                    created_at=utc_now(),
                    plan=plan,
                    total_tokens_used=daily_tokens_used,
                    daily_tokens_used=daily_tokens_used,
                    daily_questions_used=daily_questions_used,
                    questions_attempted=daily_questions_used,
                    last_usage_day=_today_utc(),
                )
            )
            db.commit()

    return _set


# ---------- admin auth helpers ----------


@pytest.fixture
def admin_headers():
    token = admin_auth_service.create_admin_token(TEST_ADMIN_EMAIL)["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def sent_emails(monkeypatch):
    """Replace the email sender. Returns the list of (recipient, code) it was asked to send."""
    outbox = []
    monkeypatch.setattr(
        admin_auth_service,
        "_send_email_otp",
        lambda recipient, code: outbox.append((recipient, code)),
    )
    return outbox


# ---------- fake OpenAI / Whisper ----------

GOOD_EVALUATION = {
    "score": 8,
    "confidence": 90,
    "strengths": ["Clear"],
    "weaknesses": ["Short"],
    "improvements": ["Add an example"],
    "verdict": "pass",
    "feedback": "Good answer.",
}


class FakeOpenAI:
    """Stands in for the OpenAI client: fixed transcript, fixed chat reply, call counters."""

    def __init__(self, transcript="  I would add an index.  ", chat_content=None, total_tokens=120):
        self.transcript = transcript
        self.chat_content = json.dumps(GOOD_EVALUATION) if chat_content is None else chat_content
        self.total_tokens = total_tokens
        self.transcribe_calls = 0
        self.chat_calls = 0
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._transcribe))
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._chat))

    def _transcribe(self, **kwargs):
        self.transcribe_calls += 1
        return self.transcript

    def _chat(self, **kwargs):
        self.chat_calls += 1
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.chat_content))],
            usage=SimpleNamespace(total_tokens=self.total_tokens),
        )


@pytest.fixture
def fake_openai(monkeypatch):
    fake = FakeOpenAI()
    monkeypatch.setattr(openai_service, "get_client", lambda: fake)
    monkeypatch.setattr(speech_service, "get_client", lambda: fake)
    return fake
