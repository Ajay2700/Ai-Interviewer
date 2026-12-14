"""POST /api/interview/answer: file type check, 5 MB limit, mocked Whisper + GPT."""
import json

import openai
import pytest

from services import speech_service

ANSWER = "/api/interview/answer"
MAX_BYTES = 5 * 1024 * 1024
FORM = {"question": "What is an index?"}


def upload(client, content=b"RIFF-fake-audio", filename="answer.wav", content_type="audio/wav", data=None):
    return client.post(
        ANSWER,
        files={"audio": (filename, content, content_type)},
        data=FORM if data is None else data,
    )


# ---------- file type ----------


@pytest.mark.parametrize(
    "filename, content_type",
    [
        ("notes.txt", "text/plain"),
        ("photo.png", "image/png"),
        ("clip.mp4", "video/mp4"),
        ("data.json", "application/json"),
        ("tool.exe", "application/octet-stream"),
        ("noextension", "application/octet-stream"),
        ("answer.wav", "application/pdf"),
    ],
)
def test_non_audio_upload_is_rejected(client, fake_openai, filename, content_type):
    response = upload(client, filename=filename, content_type=content_type)

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid file type. Please upload an audio file."
    assert fake_openai.transcribe_calls == 0


@pytest.mark.parametrize(
    "filename, content_type",
    [
        ("answer.wav", "audio/wav"),
        ("answer.webm", "audio/webm"),
        ("answer.mp3", "audio/mpeg"),
        ("answer.bin", "AUDIO/OGG"),
        ("answer.wav", "application/octet-stream"),
        ("answer.mp3", "application/octet-stream"),
        ("answer.m4a", "application/octet-stream"),
        ("answer.webm", "application/octet-stream"),
        ("ANSWER.OGG", "application/octet-stream"),
    ],
)
def test_audio_upload_is_accepted(client, fake_openai, filename, content_type):
    response = upload(client, filename=filename, content_type=content_type)

    assert response.status_code == 200
    assert fake_openai.transcribe_calls == 1


# ---------- size limit ----------


def test_file_one_byte_over_5mb_is_rejected(client, fake_openai):
    response = upload(client, content=b"0" * (MAX_BYTES + 1))

    assert response.status_code == 413
    assert response.json()["detail"] == "Audio file too large. Max allowed size is 5MB."
    assert fake_openai.transcribe_calls == 0


def test_file_of_exactly_5mb_is_accepted(client, fake_openai):
    response = upload(client, content=b"0" * MAX_BYTES)

    assert response.status_code == 200
    assert fake_openai.transcribe_calls == 1


def test_empty_file_passes_validation(client, fake_openai):
    assert upload(client, content=b"").status_code == 200


# ---------- valid upload, AI mocked ----------


def test_valid_upload_returns_transcript_and_evaluation(client, fake_openai):
    response = upload(client)

    assert response.status_code == 200
    body = response.json()
    assert body["transcript"] == "I would add an index."
    assert body["evaluation"]["score"] == 8
    assert body["evaluation"]["verdict"] == "pass"
    assert body["evaluation"]["strengths"] == ["Clear"]
    assert fake_openai.chat_calls == 1


def test_upload_leaves_no_temp_file_behind(client, fake_openai):
    temp_dir = speech_service.Path(speech_service.__file__).resolve().parents[1] / "tmp_uploads"
    before = set(temp_dir.glob("*")) if temp_dir.exists() else set()

    upload(client)

    assert set(temp_dir.glob("*")) == before


def test_upload_with_user_id_records_token_usage(client, fake_openai):
    upload(client, data={**FORM, "user_id": "user-1"})

    usage = client.get("/api/interview/usage", params={"user_id": "user-1"}).json()

    assert usage["total_tokens_used"] == 120
    assert usage["tokens_left_today"] == 1500 - 120


@pytest.mark.parametrize(
    "raw_score, raw_confidence, expected_score, expected_confidence",
    [(15, 250, 10, 100), (-3, -1, 0, 0), ("7", "55", 7, 55), ("high", None, 0, 0)],
)
def test_out_of_range_ai_scores_are_clamped(
    client, fake_openai, raw_score, raw_confidence, expected_score, expected_confidence
):
    fake_openai.chat_content = json.dumps({"score": raw_score, "confidence": raw_confidence, "verdict": "pass"})

    evaluation = upload(client).json()["evaluation"]

    assert evaluation["score"] == expected_score
    assert evaluation["confidence"] == expected_confidence


def test_empty_transcript_is_scored_zero_and_failed(client, fake_openai):
    fake_openai.transcript = "   "

    evaluation = upload(client).json()["evaluation"]

    assert evaluation["score"] == 0
    assert evaluation["verdict"] == "fail"


def test_ai_reply_wrapped_in_code_fence_is_still_parsed(client, fake_openai):
    fake_openai.chat_content = '```json\n{"score": 6, "confidence": 70, "verdict": "pass"}\n```'

    assert upload(client).json()["evaluation"]["score"] == 6


# ---------- missing fields and provider failures ----------


def test_missing_audio_field_is_rejected(client):
    assert client.post(ANSWER, data=FORM).status_code == 422


def test_missing_question_field_is_rejected(client, fake_openai):
    assert upload(client, data={}).status_code == 422


def test_whisper_failure_returns_503(client, fake_openai, monkeypatch):
    def broken(**kwargs):
        raise openai.OpenAIError("whisper down")

    monkeypatch.setattr(fake_openai.audio.transcriptions, "create", broken)

    response = upload(client)

    assert response.status_code == 503
    assert "could not be scored" in response.json()["detail"]
    assert client.get("/health").json()["ai_last_error"] == "OpenAIError"


def test_unreadable_ai_reply_returns_500(client, fake_openai):
    fake_openai.chat_content = "not json at all"

    assert upload(client).status_code == 500
