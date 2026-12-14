"""GET /api/interview/start: modes, question source, validation and AI failure."""
from unittest.mock import AsyncMock

import pytest

from api.candidate import routes as candidate_routes
from services.ai_provider import AIServiceUnavailable

START = "/api/interview/start"
PARAMS = {"user_id": "user-1", "role": "backend developer", "difficulty": "easy"}


@pytest.fixture
def ai_question(monkeypatch):
    mock = AsyncMock(return_value="Explain ACID.")
    monkeypatch.setattr(candidate_routes, "generate_ai_question", mock)
    return mock


@pytest.mark.parametrize("mode", ["company", "hybrid"])
def test_start_uses_database_question_when_one_matches(client, add_question, ai_question, mode):
    add_question(question="What is an index?")

    response = client.get(START, params={**PARAMS, "mode": mode})

    assert response.status_code == 200
    body = response.json()
    assert body["question"] == "What is an index?"
    assert body["source"] == "database"
    assert body["mode"] == mode
    assert body["question_index"] == 0
    assert body["db_questions_count"] == 1
    assert body["user_id"] == "user-1"
    assert len(body["session_id"]) == 36
    ai_question.assert_not_called()


@pytest.mark.parametrize("mode", ["company", "hybrid", "ai"])
def test_start_falls_back_to_ai_when_no_database_question(client, ai_question, mode):
    response = client.get(START, params={**PARAMS, "mode": mode})

    assert response.status_code == 200
    assert response.json()["question"] == "Explain ACID."
    assert response.json()["source"] == "ai"
    ai_question.assert_awaited_once()


def test_start_ai_mode_ignores_database_questions(client, add_question, ai_question):
    add_question()

    response = client.get(START, params={**PARAMS, "mode": "ai"})

    assert response.json()["source"] == "ai"


def test_start_defaults_to_hybrid_mode(client, add_question):
    add_question()

    assert client.get(START, params=PARAMS).json()["mode"] == "hybrid"


def test_start_matches_role_and_difficulty_case_insensitively(client, add_question):
    add_question(role="Backend Developer", difficulty="easy")

    response = client.get(START, params=PARAMS)

    assert response.json()["source"] == "database"


def test_start_does_not_use_question_of_other_difficulty(client, add_question, ai_question):
    add_question(difficulty="hard")

    assert client.get(START, params=PARAMS).json()["source"] == "ai"


def test_hybrid_mode_reports_at_most_three_database_questions(client, add_question):
    for number in range(5):
        add_question(question=f"Database question {number}")

    assert client.get(START, params=PARAMS).json()["db_questions_count"] == 3


def test_each_start_gets_a_new_session_id(client, add_question):
    add_question()

    first = client.get(START, params=PARAMS).json()["session_id"]
    second = client.get(START, params=PARAMS).json()["session_id"]

    assert first != second


def test_start_counts_one_question_against_the_daily_quota(client, add_question):
    add_question()
    client.get(START, params=PARAMS)

    usage = client.get("/api/interview/usage", params={"user_id": "user-1"}).json()

    assert usage["daily_questions_used"] == 1
    assert usage["questions_left_today"] == 9


@pytest.mark.parametrize(
    "override",
    [
        {"difficulty": "impossible"},
        {"difficulty": "EASY"},
        {"difficulty": ""},
        {"mode": "random"},
        {"user_id": "u"},
        {"role": "x"},
    ],
    ids=["bad-difficulty", "uppercase-difficulty", "empty-difficulty", "bad-mode", "short-user", "short-role"],
)
def test_start_rejects_invalid_query(client, override):
    assert client.get(START, params={**PARAMS, **override}).status_code == 422


@pytest.mark.parametrize("missing", ["user_id", "role", "difficulty"])
def test_start_requires_each_query_field(client, missing):
    params = {key: value for key, value in PARAMS.items() if key != missing}

    assert client.get(START, params=params).status_code == 422


@pytest.mark.parametrize("user_id, role", [("ab", "qa"), ("a" * 100, "r" * 100)])
def test_start_accepts_boundary_lengths(client, ai_question, user_id, role):
    response = client.get(START, params={"user_id": user_id, "role": role, "difficulty": "hard"})

    assert response.status_code == 200


def test_start_returns_503_when_ai_provider_is_down(client, monkeypatch):
    monkeypatch.setattr(
        candidate_routes,
        "generate_ai_question",
        AsyncMock(side_effect=AIServiceUnavailable("question generation", "insufficient_quota")),
    )

    response = client.get(START, params={**PARAMS, "mode": "ai"})

    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]
    # The provider's reason must not leak to the candidate.
    assert "insufficient_quota" not in response.json()["detail"]


def test_failed_start_does_not_use_up_quota(client, monkeypatch):
    monkeypatch.setattr(
        candidate_routes,
        "generate_ai_question",
        AsyncMock(side_effect=AIServiceUnavailable("question generation", "rate_limited")),
    )
    client.get(START, params={**PARAMS, "mode": "ai"})

    usage = client.get("/api/interview/usage", params={"user_id": "user-1"}).json()

    assert usage["daily_questions_used"] == 0
