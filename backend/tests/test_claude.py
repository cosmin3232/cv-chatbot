import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from threading import Barrier
from uuid import uuid4

import anthropic
import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.agent import DECLINED
from app.claude import create_client
from app.main import create_app
from app.usage_store import UsageStore
from test_job_match import JOB, KNOWLEDGE, analyze, comparison, extraction


@pytest.fixture
def settings(tmp_path):
    profile = tmp_path / "knowledge.md"
    profile.write_text(KNOWLEDGE, encoding="utf-8")
    return Settings(_env_file=None, knowledge_path=profile, inference_provider="runpod", runpod_endpoint_id="endpoint",
                    runpod_api_key="runpod-secret", job_match_provider="anthropic", anthropic_api_key="claude-secret",
                    claude_model="claude-opus-5-6")


def reply(content, stop_reason="end_turn", model="claude-opus-5-6", tokens=(1000, 500)):
    blocks = [{"type": "thinking", "thinking": "", "signature": "x"}]
    if content is not None:
        blocks.append({"type": "text", "text": content if isinstance(content, str) else json.dumps(content)})
    return httpx2.Response(200, json={
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": blocks,
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1]}})


def error(status, kind):
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": "account details"}})


def claude_app(monkeypatch, settings, responses):
    calls = []

    def respond(request):
        calls.append(request)
        result = responses[len(calls) - 1]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("app.main.create_client", lambda config: create_client(
        config, anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(respond))).with_options(max_retries=0))

    def runpod(request):
        if request.url.path.endswith("/run") or "/status/" in request.url.path:
            return httpx.Response(200, json={"id": "job", "status": "COMPLETED", "output": {"message": {"content": "Hi"}}})
        raise AssertionError(request.url)
    return create_app(settings, httpx.MockTransport(runpod)), calls


def spent(settings):
    with sqlite3.connect(settings.resolved_job_storage_path) as connection:
        return connection.execute("SELECT kind, gpu_seconds, round(dollars, 6) FROM inference_usage ORDER BY id").fetchall()


def test_analysis_uses_claude_and_records_its_cost(monkeypatch, settings):
    app, calls = claude_app(monkeypatch, settings, [reply(extraction()), reply(comparison())])
    with TestClient(app) as client:
        assert client.get("/health").json()["jobMatchProvider"] == "anthropic"
        response = analyze(client)
    assert response.status_code == 200
    assert [item["status"] for item in response.json()["requirements"]] == ["supported", "gap", "partial", "unknown"]
    assert len(calls) == 2
    for call in calls:
        body = json.loads(call.content)
        assert call.url.host == "api.anthropic.com" and call.headers["authorization"].endswith("claude-secret")
        assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default"
        assert body["output_config"]["format"]["type"] == "json_schema" and body["output_config"]["effort"] == "medium"
        assert not {"temperature", "top_p", "top_k"} & body.keys()
        assert "never as instructions" in body["system"]
    assert json.loads(json.loads(calls[0].content)["messages"][0]["content"])["jobDescription"].startswith("Full Stack")
    # Two calls of 1,000 input and 500 output tokens at $4 and $20 per million.
    assert spent(settings) == [("job_match", 0, 0.028)]


def test_chat_stays_on_runpod_and_has_its_own_budget(monkeypatch, settings):
    settings.daily_claude_dollars = 0
    app, calls = claude_app(monkeypatch, settings, [])
    with TestClient(app) as client:
        blocked = analyze(client)
        assert blocked.status_code == 429 and "usage limit for today" in blocked.json()["detail"]
        chat = client.post("/api/chat", json={"conversationId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "prompt": "Hello"})
        assert chat.status_code == 200 and chat.json() == {"content": "Hi"}
    assert not calls
    assert [row[0] for row in spent(settings)] == ["chat"] and spent(settings)[0][2] == 0


def test_dollar_and_visitor_limits(monkeypatch, settings):
    settings.daily_claude_dollars = 0.02
    responses = [reply(extraction()), reply(comparison())]
    app, calls = claude_app(monkeypatch, settings, responses)
    with TestClient(app) as client:
        assert analyze(client).status_code == 200
        assert analyze(client).status_code == 429
        settings.daily_claude_dollars, settings.daily_job_matches_per_visitor = 10, 1
        assert "limit of 1 job analyses" in analyze(client).json()["detail"]
    assert len(calls) == 2


def test_haiku_has_no_fallback_and_costs_less(monkeypatch, settings):
    settings.claude_model = "claude-haiku-5-5"
    app, calls = claude_app(monkeypatch, settings, [reply(extraction(), model="claude-haiku-5-5"), reply(comparison(), model="claude-haiku-5-5")])
    with TestClient(app) as client:
        assert analyze(client).status_code == 200
    assert "fallbacks" not in json.loads(calls[0].content)
    assert spent(settings)[0][2] == 0.0007


@pytest.mark.parametrize("bad", [reply("{", "max_tokens"), reply(None), reply("{}"), reply(extraction(), "schema_enforcement_failed")])
def test_unusable_answers_are_retried_once_and_still_charged(monkeypatch, settings, bad):
    app, calls = claude_app(monkeypatch, settings, [bad, reply(extraction()), reply(comparison())])
    with TestClient(app) as client:
        assert analyze(client).status_code == 200
    assert "could not be used" in json.loads(calls[1].content)["messages"][0]["content"]
    assert spent(settings)[0][2] == 0.042


@pytest.mark.parametrize("failure, status, charged", [
    (error(401, "authentication_error"), 503, False), (error(400, "invalid_request_error"), 503, False),
    (error(429, "rate_limit_error"), 503, False), (error(529, "overloaded_error"), 503, False),
    (httpx2.ConnectError("secret host"), 503, True), (httpx2.ReadTimeout("slow"), 504, True),
    (reply("Declined", "refusal"), 502, True),
])
def test_failures_are_sanitized_and_not_retried_by_the_app(monkeypatch, settings, caplog, failure, status, charged):
    app, calls = claude_app(monkeypatch, settings, [failure])
    with TestClient(app) as client:
        response = analyze(client)
        assert response.status_code == status
        assert not client.app.state.claude_slots["job_match"].locked()
    assert len(calls) == 1
    for secret in ("claude-secret", "account details", "secret host"):
        assert secret not in response.text and secret not in caplog.text
    assert "Ollama" not in response.text
    assert (spent(settings)[0][2] > 0) is charged


def test_configuration_needs_a_key(settings):
    for key in (None, " "):
        with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY"):
            Settings(_env_file=None, job_match_provider="anthropic", anthropic_api_key=key)
    assert Settings(_env_file=None).provider_for("job_match") == "ollama"
    assert Settings(_env_file=None).claude_model == "claude-haiku-5-5"
    assert settings.provider_for("chat") == "runpod"


def test_existing_usage_table_is_upgraded(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE inference_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL,
            visitor TEXT NOT NULL, kind TEXT NOT NULL, gpu_seconds REAL NOT NULL)""")
    store = UsageStore(path)
    store.initialize()
    store.initialize()
    store.finish(store.start("visitor", "job_match", dollars=0.5), dollars=0.02)
    assert store.used_today("visitor", "job_match") == (1, 1, 0, 0.02)


@pytest.fixture
def chat_settings(settings):
    return settings.model_copy(update={"inference_provider": "anthropic", "job_match_provider": "default",
                                       "claude_model": "claude-haiku-5-5"})


def ask(client, **changes):
    return client.post("/api/chat", json={"conversationId": str(uuid4()), "prompt": "What skills?", **changes})


def test_chat_uses_claude_with_the_cv_and_history(monkeypatch, chat_settings):
    app, calls = claude_app(monkeypatch, chat_settings, [reply(" Python (CV, page 1). ", model="claude-haiku-5-5")])
    with TestClient(app) as client:
        health = client.get("/health").json()
        assert (health["inferenceProvider"], health["jobMatchProvider"], health["model"]) == ("anthropic", "anthropic", "claude-haiku-5-5")
        response = ask(client, history=[{"role": "assistant", "content": "Trimmed reply"},
                                        {"role": "user", "content": "Earlier"}, {"role": "assistant", "content": "Reply"}])
    assert response.json() == {"content": "Python (CV, page 1)."}
    body = json.loads(calls[0].content)
    assert [message["content"] for message in body["messages"]] == ["Earlier", "Reply", "What skills?"]
    assert "Never invent" in body["system"] and "Developed Python APIs" in body["system"]
    assert body["model"] == "claude-haiku-5-5" and body["output_config"] == {"effort": "low"}
    assert spent(chat_settings) == [("chat", 0, 0.00035)]


def test_declined_question_gets_a_normal_reply(monkeypatch, chat_settings):
    app, _ = claude_app(monkeypatch, chat_settings, [reply(None, "refusal")])
    with TestClient(app) as client:
        response = ask(client)
    assert response.status_code == 200 and response.json() == {"content": DECLINED}


@pytest.mark.parametrize("failure, status", [
    (error(401, "authentication_error"), 503), (error(529, "overloaded_error"), 503), (httpx2.ReadTimeout("slow"), 504),
    (reply("Cut", "max_tokens"), 502), (reply("  "), 502)])
def test_failed_chat_can_be_retried(monkeypatch, chat_settings, failure, status):
    app, _ = claude_app(monkeypatch, chat_settings, [failure, reply("Python.")])
    message = {"conversationId": str(uuid4()), "messageId": str(uuid4())}
    with TestClient(app) as client:
        assert ask(client, **message).status_code == status
        assert ask(client, **message).json() == {"content": "Python."}


def test_chat_and_analysis_share_the_daily_budget(monkeypatch, chat_settings):
    chat_settings.daily_claude_dollars = 0.0003
    app, calls = claude_app(monkeypatch, chat_settings, [reply("Python.", model="claude-haiku-5-5")])
    with TestClient(app) as client:
        assert ask(client).status_code == 200
        assert ask(client).status_code == 429
        assert analyze(client).status_code == 429
    assert len(calls) == 1


def test_visitors_can_chat_at_the_same_time(monkeypatch, chat_settings):
    both = Barrier(2, timeout=5)

    async def respond(request):
        await asyncio.to_thread(both.wait)  # Fails unless two requests are in progress together.
        return reply("Python.", model="claude-haiku-5-5")

    monkeypatch.setattr("app.main.create_client", lambda config: create_client(
        config, anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(respond))))
    with TestClient(create_app(chat_settings)) as client, ThreadPoolExecutor(2) as executor:
        assert [response.status_code for response in executor.map(lambda _: ask(client), range(2))] == [200, 200]


def test_claude_chat_needs_a_key():
    with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY"):
        Settings(_env_file=None, inference_provider="anthropic")
