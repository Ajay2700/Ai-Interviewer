"""Question bank: create, list, update and delete (with a valid admin token)."""
import pytest

QUESTION = {"company": "Acme", "role": "backend developer", "difficulty": "easy", "question": "What is an index?"}


@pytest.fixture
def create(client, admin_headers):
    def _create(**overrides):
        return client.post("/api/admin/question", json={**QUESTION, **overrides}, headers=admin_headers)

    return _create


# ---------- create ----------


def test_create_question_returns_saved_row(create):
    response = create()

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body.pop("id"), int)
    assert body == QUESTION


@pytest.mark.parametrize("difficulty", ["easy", "medium", "hard"])
def test_create_accepts_each_difficulty(create, difficulty):
    assert create(difficulty=difficulty).json()["difficulty"] == difficulty


def test_create_uses_general_when_company_is_missing(client, admin_headers):
    payload = {key: value for key, value in QUESTION.items() if key != "company"}

    response = client.post("/api/admin/question", json=payload, headers=admin_headers)

    assert response.json()["company"] == "General"


def test_create_trims_spaces(create):
    body = create(company="  Acme  ", role="  backend developer ", question="  What is an index?  ").json()

    assert body["company"] == "Acme"
    assert body["role"] == "backend developer"
    assert body["question"] == "What is an index?"


@pytest.mark.parametrize(
    "overrides",
    [
        {"difficulty": "extreme"},
        {"difficulty": "Easy"},
        {"difficulty": ""},
        {"question": "Why?"},
        {"question": ""},
        {"role": "x"},
        {"company": "A"},
        {"role": None},
        {"question": 12345},
    ],
    ids=[
        "unknown-difficulty",
        "capital-difficulty",
        "empty-difficulty",
        "question-4-chars",
        "empty-question",
        "role-1-char",
        "company-1-char",
        "null-role",
        "number-question",
    ],
)
def test_create_rejects_invalid_payload(create, client, admin_headers, overrides):
    assert create(**overrides).status_code == 422
    assert client.get("/api/admin/questions", headers=admin_headers).json() == []


@pytest.mark.parametrize("field", ["role", "difficulty", "question"])
def test_create_requires_each_field(client, admin_headers, field):
    payload = {key: value for key, value in QUESTION.items() if key != field}

    assert client.post("/api/admin/question", json=payload, headers=admin_headers).status_code == 422


@pytest.mark.parametrize(
    "overrides",
    [{"question": "Why??"}, {"role": "qa"}, {"company": "AB"}],
    ids=["question-5-chars", "role-2-chars", "company-2-chars"],
)
def test_create_accepts_shortest_valid_values(create, overrides):
    assert create(**overrides).status_code == 200


def test_create_with_empty_body_is_rejected(client, admin_headers):
    assert client.post("/api/admin/question", headers=admin_headers).status_code == 422


# ---------- list ----------


def test_list_is_empty_at_start(client, admin_headers):
    assert client.get("/api/admin/questions", headers=admin_headers).json() == []


def test_list_returns_newest_first(create, client, admin_headers):
    first = create(question="First question").json()["id"]
    second = create(question="Second question").json()["id"]

    listed = client.get("/api/admin/questions", headers=admin_headers).json()

    assert [row["id"] for row in listed] == [second, first]
    assert [row["question"] for row in listed] == ["Second question", "First question"]


# ---------- update ----------


def test_update_changes_all_fields(create, client, admin_headers):
    question_id = create().json()["id"]
    changed = {"company": "Globex", "role": "data engineer", "difficulty": "hard", "question": "Explain sharding."}

    response = client.put(f"/api/admin/question/{question_id}", json=changed, headers=admin_headers)

    assert response.status_code == 200
    assert response.json() == {"id": question_id, **changed}
    assert client.get("/api/admin/questions", headers=admin_headers).json() == [{"id": question_id, **changed}]


def test_update_missing_question_returns_404(client, admin_headers):
    response = client.put("/api/admin/question/999", json=QUESTION, headers=admin_headers)

    assert response.status_code == 404
    assert response.json()["detail"] == "Question not found"


def test_update_with_invalid_payload_keeps_old_values(create, client, admin_headers):
    question_id = create().json()["id"]

    response = client.put(
        f"/api/admin/question/{question_id}",
        json={**QUESTION, "difficulty": "extreme"},
        headers=admin_headers,
    )

    assert response.status_code == 422
    assert client.get("/api/admin/questions", headers=admin_headers).json()[0]["difficulty"] == "easy"


# ---------- delete ----------


def test_delete_removes_the_question(create, client, admin_headers):
    question_id = create().json()["id"]

    response = client.delete(f"/api/admin/question/{question_id}", headers=admin_headers)

    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert client.get("/api/admin/questions", headers=admin_headers).json() == []


def test_delete_twice_returns_404_the_second_time(create, client, admin_headers):
    question_id = create().json()["id"]
    client.delete(f"/api/admin/question/{question_id}", headers=admin_headers)

    response = client.delete(f"/api/admin/question/{question_id}", headers=admin_headers)

    assert response.status_code == 404


def test_delete_only_removes_the_chosen_question(create, client, admin_headers):
    keep = create(question="Keep this one").json()["id"]
    remove = create(question="Remove this one").json()["id"]

    client.delete(f"/api/admin/question/{remove}", headers=admin_headers)

    assert [row["id"] for row in client.get("/api/admin/questions", headers=admin_headers).json()] == [keep]


@pytest.mark.parametrize("method", ["put", "delete"])
@pytest.mark.parametrize("bad_id", ["abc", "1.5"])
def test_non_integer_id_is_rejected(client, admin_headers, method, bad_id):
    response = client.request(method, f"/api/admin/question/{bad_id}", json=QUESTION, headers=admin_headers)

    assert response.status_code == 422


@pytest.mark.parametrize("method", ["put", "delete"])
@pytest.mark.parametrize("missing_id", [0, -1])
def test_id_that_cannot_exist_returns_404(client, admin_headers, method, missing_id):
    response = client.request(method, f"/api/admin/question/{missing_id}", json=QUESTION, headers=admin_headers)

    assert response.status_code == 404


# ---------- admin questions feed the candidate flow ----------


def test_created_question_is_served_to_a_candidate(create, client):
    create(question="What is a deadlock?")

    response = client.get(
        "/api/interview/start",
        params={"user_id": "user-1", "role": "backend developer", "difficulty": "easy", "mode": "company"},
    )

    assert response.json()["question"] == "What is a deadlock?"
    assert response.json()["source"] == "database"
