"""POST /api/interview/next and POST /api/interview/proctor-log."""
import json
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from api.candidate import routes as candidate_routes
from core.config import settings
from core.database import InterviewSession, get_db, utc_now

START = "/api/interview/start"
NEXT = "/api/interview/next"
PROCTOR_LOG = "/api/interview/proctor-log"
PARAMS = {"user_id": "user-1", "role": "backend developer", "difficulty": "easy"}


@pytest.fixture
def no_cooldown(monkeypatch):
    monkeypatch.setattr(settings, "next_question_cooldown_seconds", 0)


@pytest.fixture
def followup(monkeypatch):
    mock = AsyncMock(return_value="Can you give an example?")
    monkeypatch.setattr(candidate_routes, "generate_followup_question", mock)
    return mock


@pytest.fixture
def started(client, add_question):
    """Start a hybrid interview that has two database questions."""
    add_question(question="Database question 1")
    add_question(question="Database question 2")
    return client.get(START, params=PARAMS).json()


def next_payload(session, **overrides):
    payload = {
        "user_id": "user-1",
        "session_id": session["session_id"],
        "mode": "hybrid",
        "role": "backend developer",
        "difficulty": "easy",
        "previous_question": session["question"],
        "user_answer": "My answer.",
        "question_index": 0,
    }
    return {**payload, **overrides}


# ---------- next question ----------


def test_next_returns_second_database_question(client, started, no_cooldown, followup):
    response = client.post(NEXT, json=next_payload(started))

    assert response.status_code == 200
    body = response.json()
    assert body["question"] == "Database question 2"
    assert body["source"] == "database"
    assert body["question_index"] == 1
    followup.assert_not_called()


def test_next_switches_to_ai_followup_when_database_runs_out(client, started, no_cooldown, followup):
    response = client.post(NEXT, json=next_payload(started, question_index=1))

    assert response.status_code == 200
    assert response.json()["question"] == "Can you give an example?"
    assert response.json()["source"] == "ai"
    followup.assert_awaited_once()


def test_next_right_after_start_is_blocked_by_cooldown(client, started):
    response = client.post(NEXT, json=next_payload(started))

    assert response.status_code == 429
    assert "before requesting the next question" in response.json()["detail"]


@pytest.mark.parametrize(
    "seconds_since_last_question, expected_status",
    [(1, 429), (4, 429), (6, 200), (60, 200)],
)
def test_next_cooldown_is_five_seconds(client, started, seconds_since_last_question, expected_status):
    with get_db() as db:
        session = db.query(InterviewSession).first()
        session.last_question_at = utc_now() - timedelta(seconds=seconds_since_last_question)
        db.commit()

    assert client.post(NEXT, json=next_payload(started)).status_code == expected_status


def test_blocked_next_does_not_move_the_interview_forward(client, started):
    client.post(NEXT, json=next_payload(started))

    with get_db() as db:
        assert db.query(InterviewSession).first().question_index == 0
    usage = client.get("/api/interview/usage", params={"user_id": "user-1"}).json()
    assert usage["daily_questions_used"] == 1


@pytest.mark.parametrize("answer", ["", "   ", "\n\t"], ids=["empty", "spaces", "whitespace"])
def test_next_needs_an_answer(client, started, no_cooldown, answer):
    response = client.post(NEXT, json=next_payload(started, user_answer=answer))

    assert response.status_code == 400
    assert response.json()["detail"] == "Answer required before requesting next question."


def test_next_with_unknown_session_returns_404(client, started, no_cooldown):
    response = client.post(NEXT, json=next_payload(started, session_id="no-such-session"))

    assert response.status_code == 404


def test_next_with_another_users_session_returns_404(client, started, no_cooldown):
    response = client.post(NEXT, json=next_payload(started, user_id="user-2"))

    assert response.status_code == 404


def test_next_is_blocked_by_daily_question_quota(client, started, no_cooldown, monkeypatch):
    monkeypatch.setattr(settings, "daily_questions_free", 1)  # the start already used 1

    response = client.post(NEXT, json=next_payload(started))

    assert response.status_code == 429
    assert response.json()["detail"] == "Question limit reached. Please try again tomorrow."


def test_next_stops_at_max_questions_per_interview(client, started, no_cooldown, followup):
    response = client.post(NEXT, json=next_payload(started, question_index=9))

    assert response.status_code == 400
    assert response.json()["detail"] == "Question limit reached. Please try again tomorrow."


def test_next_stops_after_five_ai_questions(client, no_cooldown, followup, monkeypatch):
    monkeypatch.setattr(candidate_routes, "generate_ai_question", AsyncMock(return_value="AI question"))
    session = client.get(START, params={**PARAMS, "mode": "ai"}).json()

    statuses = [
        client.post(NEXT, json=next_payload(session, mode="ai", question_index=index)).status_code
        for index in range(6)
    ]

    assert statuses == [200, 200, 200, 200, 200, 400]


@pytest.mark.parametrize(
    "overrides",
    [{"question_index": -1}, {"mode": "random"}, {"difficulty": "extreme"}, {"session_id": "x"}],
    ids=["negative-index", "bad-mode", "bad-difficulty", "short-session-id"],
)
def test_next_rejects_invalid_body(client, started, no_cooldown, overrides):
    assert client.post(NEXT, json=next_payload(started, **overrides)).status_code == 422


# ---------- proctoring log ----------


@pytest.fixture
def logs_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(candidate_routes, "LOGS_DIR", tmp_path / "proctoring")
    return tmp_path / "proctoring"


def proctor_payload(**overrides):
    payload = {
        "candidate_id": "cand-1",
        "session_id": "session-1",
        "role": "backend developer",
        "difficulty": "easy",
        "mode": "hybrid",
        "status": "completed",
        "violations": 1,
        "terminated": False,
        "events": [{"timestamp": "2026-01-01T00:00:00Z", "type": "tab_switch", "message": "Left the tab"}],
    }
    return {**payload, **overrides}


def test_proctor_log_is_written_as_one_json_line(client, logs_dir):
    response = client.post(PROCTOR_LOG, json=proctor_payload())

    assert response.status_code == 200
    assert response.json()["events_stored"] == 1
    lines = (logs_dir / "cand-1.jsonl").read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["candidate_id"] == "cand-1"
    assert record["violations"] == 1
    assert record["events"][0]["type"] == "tab_switch"


def test_proctor_log_appends_for_the_same_candidate(client, logs_dir):
    client.post(PROCTOR_LOG, json=proctor_payload())
    client.post(PROCTOR_LOG, json=proctor_payload(violations=2))

    assert len((logs_dir / "cand-1.jsonl").read_text().splitlines()) == 2


@pytest.mark.parametrize(
    "candidate_id, expected_file",
    [("../../etc/passwd", "etcpasswd.jsonl"), ("a/b\\c", "abc.jsonl"), ("..", "unknown_candidate.jsonl")],
)
def test_proctor_log_file_name_cannot_leave_the_logs_folder(client, logs_dir, candidate_id, expected_file):
    response = client.post(PROCTOR_LOG, json=proctor_payload(candidate_id=candidate_id))

    assert response.status_code == 200
    assert [path.name for path in logs_dir.iterdir()] == [expected_file]


@pytest.mark.parametrize(
    "overrides",
    [{"violations": -1}, {"candidate_id": "c"}, {"difficulty": "extreme"}, {"mode": "random"}],
    ids=["negative-violations", "short-candidate", "bad-difficulty", "bad-mode"],
)
def test_proctor_log_rejects_invalid_body(client, logs_dir, overrides):
    assert client.post(PROCTOR_LOG, json=proctor_payload(**overrides)).status_code == 422
    assert not logs_dir.exists()
