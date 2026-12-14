"""Rate limit middleware: 10 requests per minute per user (x-user-id) or IP."""
from datetime import timedelta

import pytest

from core.config import settings
from core.database import RequestLog, get_db, utc_now
from services.usage_service import record_request

USAGE = "/api/interview/usage"
LIMIT = 10


def hit(client, user=None, path=USAGE):
    headers = {"x-user-id": user} if user else {}
    return client.get(path, params={"user_id": "someone"}, headers=headers)


def add_old_requests(requester_key, count, seconds_ago):
    with get_db() as db:
        for _ in range(count):
            db.add(
                RequestLog(
                    requester_key=requester_key,
                    endpoint=USAGE,
                    timestamp=utc_now() - timedelta(seconds=seconds_ago),
                )
            )
        db.commit()


def test_limit_is_ten_per_minute():
    assert settings.request_limit_per_minute == LIMIT


def test_tenth_request_passes_and_eleventh_is_rejected(client):
    statuses = [hit(client, user="alice").status_code for _ in range(LIMIT + 1)]

    assert statuses[:LIMIT] == [200] * LIMIT
    assert statuses[LIMIT] == 429


def test_rejected_request_has_clear_message(client):
    for _ in range(LIMIT):
        hit(client, user="alice")

    response = hit(client, user="alice")

    assert response.status_code == 429
    assert response.json() == {"detail": "Too many requests. Please slow down."}


def test_requests_stay_blocked_after_the_limit(client):
    for _ in range(LIMIT):
        hit(client, user="alice")

    assert [hit(client, user="alice").status_code for _ in range(3)] == [429, 429, 429]


def test_each_user_has_a_separate_counter(client):
    for _ in range(LIMIT + 1):
        hit(client, user="alice")

    assert hit(client, user="alice").status_code == 429
    assert hit(client, user="bob").status_code == 200


def test_requests_without_user_header_are_limited_by_ip(client):
    statuses = [hit(client).status_code for _ in range(LIMIT + 1)]

    assert statuses == [200] * LIMIT + [429]


def test_user_header_is_not_blocked_by_the_ip_counter(client):
    for _ in range(LIMIT + 1):
        hit(client)

    assert hit(client, user="alice").status_code == 200


def test_limit_counts_all_api_paths_together(client, admin_headers):
    for _ in range(LIMIT):
        hit(client, user="alice")

    response = client.get("/api/admin/questions", headers={**admin_headers, "x-user-id": "alice"})

    assert response.status_code == 429


def test_invalid_requests_also_count(client):
    for _ in range(LIMIT):
        client.get("/api/interview/start", headers={"x-user-id": "alice"})  # 422 each

    assert hit(client, user="alice").status_code == 429


@pytest.mark.parametrize("path", ["/health", "/docs", "/openapi.json"])
def test_non_api_paths_are_not_rate_limited(client, path):
    statuses = {client.get(path, headers={"x-user-id": "alice"}).status_code for _ in range(LIMIT + 5)}

    assert statuses == {200}


def test_requests_older_than_a_minute_do_not_count(client):
    add_old_requests("alice", count=LIMIT, seconds_ago=61)

    assert hit(client, user="alice").status_code == 200


def test_requests_inside_the_minute_do_count(client):
    add_old_requests("alice", count=LIMIT, seconds_ago=30)

    assert hit(client, user="alice").status_code == 429


def test_old_request_rows_are_deleted(client):
    add_old_requests("alice", count=5, seconds_ago=120)

    hit(client, user="bob")

    with get_db() as db:
        assert db.query(RequestLog).count() == 1


def test_record_request_returns_running_count():
    counts = [record_request("carol", USAGE) for _ in range(3)]

    assert counts == [1, 2, 3]
    assert record_request("dave", USAGE) == 1
