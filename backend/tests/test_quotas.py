"""Daily question and token quotas, and GET /api/interview/usage."""
from datetime import timedelta

import pytest

from core.config import settings
from core.database import User, get_db, utc_now

START = "/api/interview/start"
USAGE = "/api/interview/usage"
ANSWER = "/api/interview/answer"
PARAMS = {"user_id": "user-1", "role": "backend developer", "difficulty": "easy"}


def start(client, requester):
    # A new x-user-id per call keeps the rate limiter out of the way: this file tests quotas only.
    return client.get(START, params=PARAMS, headers={"x-user-id": requester})


def answer(client, user_id="user-1"):
    return client.post(
        ANSWER,
        files={"audio": ("answer.wav", b"fake", "audio/wav")},
        data={"question": "What is an index?", "user_id": user_id},
    )


# ---------- usage summary ----------


def test_new_user_starts_with_full_free_quota(client):
    response = client.get(USAGE, params={"user_id": "user-1"})

    assert response.status_code == 200
    assert response.json() == {
        "user_id": "user-1",
        "plan": "free",
        "total_tokens_used": 0,
        "daily_tokens_used": 0,
        "daily_questions_used": 0,
        "questions_attempted": 0,
        "daily_tokens_limit": 1500,
        "daily_questions_limit": 10,
        "questions_left_today": 10,
        "tokens_left_today": 1500,
    }


def test_pro_plan_gets_larger_limits(client, set_user_usage):
    set_user_usage("user-1", plan="pro")

    usage = client.get(USAGE, params={"user_id": "user-1"}).json()

    assert usage["daily_tokens_limit"] == 15000
    assert usage["daily_questions_limit"] == 50


def test_left_today_never_goes_below_zero(client, set_user_usage):
    set_user_usage("user-1", daily_questions_used=25, daily_tokens_used=9999)

    usage = client.get(USAGE, params={"user_id": "user-1"}).json()

    assert usage["questions_left_today"] == 0
    assert usage["tokens_left_today"] == 0


@pytest.mark.parametrize("params", [{}, {"user_id": "u"}], ids=["missing-user", "short-user"])
def test_usage_rejects_bad_user_id(client, params):
    assert client.get(USAGE, params=params).status_code == 422


def test_daily_counters_reset_on_a_new_day(client, set_user_usage):
    set_user_usage("user-1", daily_questions_used=10, daily_tokens_used=1500)
    yesterday = (utc_now() - timedelta(days=1)).date().isoformat()
    with get_db() as db:
        db.query(User).filter(User.id == "user-1").update({"last_usage_day": yesterday})
        db.commit()

    usage = client.get(USAGE, params={"user_id": "user-1"}).json()

    assert usage["daily_questions_used"] == 0
    assert usage["daily_tokens_used"] == 0
    # Lifetime totals are kept.
    assert usage["total_tokens_used"] == 1500
    assert usage["questions_attempted"] == 10


# ---------- question quota ----------


def test_question_quota_boundary_with_small_limit(client, add_question, monkeypatch):
    monkeypatch.setattr(settings, "daily_questions_free", 3)
    add_question()

    statuses = [start(client, f"requester-{n}").status_code for n in range(4)]

    assert statuses == [200, 200, 200, 429]


@pytest.mark.parametrize("used, expected_status", [(8, 200), (9, 200), (10, 429), (11, 429)])
def test_question_quota_boundary_at_default_limit_of_ten(client, add_question, set_user_usage, used, expected_status):
    add_question()
    set_user_usage("user-1", daily_questions_used=used)

    assert start(client, "requester").status_code == expected_status


def test_question_quota_message(client, add_question, set_user_usage):
    add_question()
    set_user_usage("user-1", daily_questions_used=10)

    response = start(client, "requester")

    assert response.status_code == 429
    assert response.json()["detail"] == "Question limit reached. Please try again tomorrow."


def test_question_quota_is_per_user(client, add_question, set_user_usage):
    add_question()
    set_user_usage("user-1", daily_questions_used=10)

    response = client.get(START, params={**PARAMS, "user_id": "user-2"})

    assert response.status_code == 200


def test_rejected_start_does_not_increase_usage(client, add_question, set_user_usage):
    add_question()
    set_user_usage("user-1", daily_questions_used=10)
    start(client, "requester")

    assert client.get(USAGE, params={"user_id": "user-1"}).json()["daily_questions_used"] == 10


# ---------- token quota ----------


@pytest.mark.parametrize("used, expected_status", [(0, 200), (1499, 200), (1500, 429), (2000, 429)])
def test_token_quota_boundary(client, fake_openai, set_user_usage, used, expected_status):
    set_user_usage("user-1", daily_tokens_used=used)

    assert answer(client).status_code == expected_status


def test_token_quota_message_and_no_ai_call(client, fake_openai, set_user_usage):
    set_user_usage("user-1", daily_tokens_used=1500)

    response = answer(client)

    assert response.status_code == 429
    assert response.json()["detail"] == "Daily token limit exceeded."
    assert fake_openai.chat_calls == 0


def test_tokens_add_up_until_the_limit_blocks(client, fake_openai):
    fake_openai.total_tokens = 750

    statuses = [answer(client).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]
    assert client.get(USAGE, params={"user_id": "user-1"}).json()["daily_tokens_used"] == 1500


def test_answer_without_user_id_skips_token_quota(client, fake_openai, set_user_usage):
    set_user_usage("user-1", daily_tokens_used=1500)

    assert answer(client, user_id="").status_code == 200
