from io import BytesIO
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

from docx import Document
import httpx
import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import inference, usage_store
from app.config import Settings
from app.main import create_app
from app.runtime import visitor_address
from app.usage_store import UsageStore


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(inference, "POLL_INTERVAL_SECONDS", 0.001)
    profile = tmp_path / "knowledge.md"
    profile.write_text("## CV, page 1\nDeveloped Python APIs with FastAPI.", encoding="utf-8")
    return Settings(_env_file=None, knowledge_path=profile, inference_provider="runpod",
                    runpod_endpoint_id="endpoint-123", runpod_api_key="test-secret", requests_per_minute=1000)


class Runpod:
    """Counts billed submissions."""
    def __init__(self, status="COMPLETED"):
        self.jobs, self.status = 0, status

    def __call__(self, request):
        self.jobs += request.url.path.endswith("/run")
        return httpx.Response(200, json={"id": "job-123", "status": self.status,
                                         "output": {"message": {"content": "Python (CV, page 1)."}}})


def chat(client, **options):
    return client.post("/api/chat", json={"conversationId": str(uuid4()), "messageId": str(uuid4()),
                                          "prompt": "What skills?"}, **options)


def job_match(client):
    return client.post("/api/job-match", json={"jobDescription": "Python API development experience is required."})


def upload(client, name="job.docx", data=None):
    if data is None:
        document, output = Document(), BytesIO()
        document.add_paragraph("Python development experience is required.")
        document.save(output)
        data = output.getvalue()
    return client.post("/api/job-description/extract", files={"file": (name, data)})


def saved_uploads(client):
    return len(client.app.state.job_store.list_uploads())


def rows(settings):
    with sqlite3.connect(settings.resolved_job_storage_path) as connection:
        return connection.execute("SELECT day, visitor, kind, gpu_seconds FROM inference_usage ORDER BY id").fetchall()


def test_visitor_limit_blocks_only_that_visitor_and_survives_a_restart(settings):
    settings.daily_chats_per_visitor = 2
    runpod = Runpod()
    with TestClient(create_app(settings, httpx.MockTransport(runpod)), client=("203.0.113.1", 1)) as client:
        assert [chat(client).status_code for _ in range(3)] == [200, 200, 429]
    with TestClient(create_app(settings, httpx.MockTransport(runpod)), client=("203.0.113.1", 1)) as client:
        blocked = chat(client)
        assert blocked.status_code == 429 and "limit of 2 questions" in blocked.json()["detail"]
        assert not client.app.state.agent_lock.locked()
    assert runpod.jobs == 2
    with TestClient(create_app(settings, httpx.MockTransport(runpod)), client=("203.0.113.2", 1)) as client:
        assert chat(client).status_code == 200


def test_chats_and_job_analyses_are_limited_separately_and_failures_count(settings):
    settings.daily_job_matches_per_visitor = 1
    runpod = Runpod()
    with TestClient(create_app(settings, httpx.MockTransport(runpod))) as client:
        assert job_match(client).status_code == 502  # The mocked reply is not a valid report.
        jobs = runpod.jobs
        blocked = job_match(client)
        assert blocked.status_code == 429 and "1 job analyses" in blocked.json()["detail"]
        assert runpod.jobs == jobs
        assert chat(client).status_code == 200


def test_gpu_budget_is_shared_by_all_visitors_and_includes_idle_time(settings):
    settings.daily_gpu_minutes, settings.runpod_idle_seconds = 1, 30
    runpod = Runpod()
    app = create_app(settings, httpx.MockTransport(runpod))
    for number, expected in ((1, 200), (2, 200), (3, 429)):
        with TestClient(app, client=(f"203.0.113.{number}", 1)) as client:
            response = chat(client)
            assert response.status_code == expected
    assert "usage limit for today" in response.json()["detail"]
    assert runpod.jobs == 2
    assert all(30 < row[3] < 35 for row in rows(settings))


def test_zero_minutes_pauses_runpod(settings):
    settings.daily_gpu_minutes = 0
    runpod = Runpod()
    with TestClient(create_app(settings, httpx.MockTransport(runpod))) as client:
        assert chat(client).status_code == 429
        assert job_match(client).status_code == 429
    assert runpod.jobs == 0


def test_unfinished_request_keeps_the_maximum_charged(settings):
    store = UsageStore(settings.resolved_job_storage_path)
    store.initialize()
    store.start("203.0.113.1", "chat", 330)  # A crash means finish() never runs.
    assert store.used_today("203.0.113.1", "chat") == (1, 1, 330, 0)
    assert store.used_today("203.0.113.2", "chat") == (0, 1, 330, 0)


def test_timed_out_job_is_charged_for_its_time(settings):
    settings.runpod_timeout_seconds, settings.runpod_idle_seconds = 0.05, 0
    with TestClient(create_app(settings, httpx.MockTransport(Runpod("IN_PROGRESS")))) as client:
        assert chat(client).status_code == 504
    assert rows(settings)[0][3] >= 0.05


def test_new_day_resets_limits_and_removes_old_addresses(settings, monkeypatch):
    settings.daily_chats_per_visitor = 1
    with TestClient(create_app(settings, httpx.MockTransport(Runpod()))) as client:
        monkeypatch.setattr(usage_store, "today", lambda: "2026-01-01")
        assert [chat(client).status_code for _ in range(2)] == [200, 429]
        monkeypatch.setattr(usage_store, "today", lambda: "2026-01-02")
        assert chat(client).status_code == 200
    assert [row[0] for row in rows(settings)] == ["2026-01-02"]


def test_unreadable_usage_blocks_instead_of_spending(settings, monkeypatch):
    runpod = Runpod()
    with TestClient(create_app(settings, httpx.MockTransport(runpod))) as client:
        for method in ("used_today", "start"):
            with monkeypatch.context() as patch:
                def fail(*args):
                    raise sqlite3.OperationalError("disk problem")
                patch.setattr(client.app.state.usage_store, method, fail)
                response = chat(client)
                assert response.status_code == 503 and "disk problem" not in response.text
    assert runpod.jobs == 0


def test_saved_replies_and_local_ollama_are_not_charged(settings):
    settings.daily_chats_per_visitor = 5
    body = {"conversationId": str(uuid4()), "messageId": str(uuid4()), "prompt": "What skills?"}
    with TestClient(create_app(settings, httpx.MockTransport(Runpod()))) as client:
        assert [client.post("/api/chat", json=body).status_code for _ in range(2)] == [200, 200]
    assert len(rows(settings)) == 1

    settings.inference_provider, settings.daily_gpu_minutes = "ollama", 0
    local = httpx.MockTransport(lambda request: httpx.Response(200, json={"message": {"content": "Reply"}}))
    with TestClient(create_app(settings, local)) as client:
        assert chat(client).status_code == 200
    assert len(rows(settings)) == 1


@pytest.mark.parametrize("host, expected", [
    ("203.0.113.9", "203.0.113.9"), ("::ffff:203.0.113.9", "203.0.113.9"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"), ("2001:db8:1:2:bbbb::2", "2001:db8:1:2::/64"),
    ("2001:db8:1:3::1", "2001:db8:1:3::/64"), ("testclient", "testclient"),
])
def test_visitor_address(host, expected):
    assert visitor_address(SimpleNamespace(client=SimpleNamespace(host=host))) == expected


def test_forwarded_address_is_used_only_from_a_trusted_proxy(settings):
    app = ProxyHeadersMiddleware(create_app(settings, httpx.MockTransport(Runpod())), trusted_hosts="127.0.0.1")
    # The proxy appends the real address, so an invented first entry must not win.
    headers = {"X-Forwarded-For": "198.51.100.77, 203.0.113.5"}
    for peer in ("127.0.0.1", "192.0.2.10"):
        with TestClient(app, client=(peer, 1)) as client:
            assert chat(client, headers=headers).status_code == 200
    assert [row[1] for row in rows(settings)] == ["203.0.113.5", "192.0.2.10"]


@pytest.mark.parametrize("provider", ["runpod", "ollama"])
def test_uploads_are_limited_per_visitor_and_in_total(settings, provider):
    settings.inference_provider = provider
    settings.daily_uploads_per_visitor, settings.daily_uploads_total = 2, 3
    app = create_app(settings, httpx.MockTransport(Runpod()))
    with TestClient(app, client=("203.0.113.1", 1)) as client:
        assert [upload(client).status_code for _ in range(3)] == [200, 200, 429]
        assert "limit of 2 uploads" in upload(client).json()["detail"]
        assert chat(client).status_code == (200 if provider == "runpod" else 502)  # Counted separately.
    with TestClient(app, client=("203.0.113.2", 1)) as client:
        assert upload(client).status_code == 200
        blocked = upload(client)
        assert blocked.status_code == 429 and "limit for today" in blocked.json()["detail"]
        assert saved_uploads(client) == 3
        assert not client.app.state.document_lock.locked()


def test_unreadable_documents_count_but_rejected_files_do_not(settings):
    settings.daily_uploads_per_visitor = 1
    with TestClient(create_app(settings)) as client:
        assert upload(client, "bad.exe", b"data").status_code == 415
        assert upload(client, "empty.pdf", b"").status_code == 422
        assert upload(client, "bad.pdf", b"not a PDF").status_code == 422  # Costs parsing work.
        assert upload(client).status_code == 429


def test_unreadable_usage_blocks_uploads(settings, monkeypatch):
    with TestClient(create_app(settings)) as client:
        for method in ("used_today", "start"):
            with monkeypatch.context() as patch:
                def fail(*args):
                    raise sqlite3.OperationalError("disk problem")
                patch.setattr(client.app.state.usage_store, method, fail)
                assert upload(client).status_code == 503
        assert saved_uploads(client) == 0


@pytest.mark.parametrize("path", ["/api/chat", "/api/job-match"])
def test_large_json_is_stopped_while_streaming(settings, path):
    sent = []

    def body():
        for _ in range(100):
            sent.append(1)
            yield b" " * 65536
    runpod = Runpod()
    with TestClient(create_app(settings, httpx.MockTransport(runpod))) as client:
        assert client.post(path, content=body(), headers={"content-type": "application/json"}).status_code == 413
        # The longest valid message still fits when every character is escaped.
        longest = "\U0001f600" * 2000
        response = client.post("/api/chat", json={"conversationId": str(uuid4()), "prompt": longest,
                                                  "history": [{"role": "user", "content": longest}] * 2})
        assert response.status_code == 200
    assert runpod.jobs == 1
