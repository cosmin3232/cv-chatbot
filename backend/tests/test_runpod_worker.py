import importlib
import json
import signal
import subprocess
import sys
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "deploy" / "runpod"))
    return importlib.import_module("worker")


@pytest.fixture
def job():
    return json.loads((Path(__file__).resolve().parents[2] / "deploy/runpod/test_input.json").read_text())


def test_worker_repeated_requests_and_invalid_then_valid(worker, job):
    seen = []

    def respond(request):
        assert str(request.url) == "http://127.0.0.1:11434/api/chat"
        data = json.loads(request.content)
        assert data["keep_alive"] == "10m"
        assert data["stream"] is False and data["think"] is False
        seen.append(data)
        return httpx.Response(200, json={"message": {"content": "worker ready"}, "done": True, "done_reason": "stop"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match="Invalid inference input"):
            worker.handle_job({"input": {"messages": []}}, client=client, model="llama3.1:8b")
        for _ in range(2):
            assert worker.handle_job(job, client=client, model="llama3.1:8b")["message"]["content"] == "worker ready"
    assert len(seen) == 2
    assert "keep_alive" not in job["input"]


@pytest.mark.parametrize("change", [
    {"model": "another-model"}, {"messages": []},
    {"messages": [{"role": "tool", "content": "x"}]},
    {"messages": [{"role": "user", "content": "x" * 60001}]},
    {"messages": [{"role": "user", "content": "x" * 50001}] * 2},
    {"stream": True}, {"think": True}, {"keep_alive": "0"},
    {"options": {"num_predict": -1}}, {"options": {"num_predict": 8193}},
    {"options": {"num_ctx": 32769}}, {"options": {"num_gpu": 0}},
    {"options": {"temperature": float("inf")}},
])
def test_worker_rejects_invalid_or_unbounded_requests_before_inference(worker, job, change):
    def unexpected(request):
        pytest.fail("Invalid input must not reach Ollama")
    job["input"].update(change)
    with httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
        with pytest.raises(ValueError):
            worker.handle_job(job, client=client, model="llama3.1:8b")


@pytest.mark.parametrize("status, body", [(500, {"error": "private input"}), (200, []),
                                          (200, {"message": None}), (200, {"message": {"content": ""}})])
def test_worker_failure_is_sanitized(worker, job, status, body):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body))) as client:
        with pytest.raises(RuntimeError) as error:
            worker.handle_job(job, client=client, model="llama3.1:8b")
    assert "private input" not in str(error.value)


def test_worker_preserves_truncation_reason_for_analysis_validation(worker, job):
    body = {"message": {"content": "partial JSON"}, "done_reason": "length"}
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body))) as client:
        assert worker.handle_job(deepcopy(job), client=client, model="llama3.1:8b")["done_reason"] == "length"


def ollama_with(models, seen=None):
    def respond(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json={"models": models} if request.url.path == "/api/ps" else {"done": True})
    return httpx.MockTransport(respond)


def test_worker_loads_model_on_gpu_with_the_context_jobs_use(worker, job, capsys):
    seen = []
    with httpx.Client(transport=ollama_with([{"size": 100, "size_vram": 100}], seen)) as client:
        worker.load_model(client, "llama3.1:8b")
    assert [request.url.path for request in seen] == ["/api/generate", "/api/ps"]
    load = json.loads(seen[0].content)
    assert "prompt" not in load
    assert load["options"]["num_ctx"] == job["input"]["options"]["num_ctx"] == worker.GenerationOptions().num_ctx
    assert "100% in GPU memory" in capsys.readouterr().out


@pytest.mark.parametrize("models, message", [
    ([{"size": 100, "size_vram": 0}], "not running on the GPU"),
    ([{"size": 100}], "not running on the GPU"),
    ([{"size": 100, "size_vram": 60}], "not running on the GPU"),
    ([], "did not keep the model loaded"),
])
def test_worker_refuses_cpu_fallback(worker, models, message):
    with httpx.Client(transport=ollama_with(models)) as client:
        with pytest.raises(RuntimeError, match=message):
            worker.load_model(client, "llama3.1:8b")


@pytest.mark.parametrize("require_gpu, starts", [(None, False), ("1", False), ("0", True)])
def test_worker_only_takes_jobs_after_the_gpu_check(worker, monkeypatch, require_gpu, starts):
    started = []
    serverless = SimpleNamespace(start=started.append)
    monkeypatch.setitem(sys.modules, "runpod", SimpleNamespace(serverless=serverless))
    monkeypatch.setitem(sys.modules, "runtime", SimpleNamespace(ollama_server=nullcontext))
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)
    client = httpx.Client(transport=ollama_with([{"size": 100, "size_vram": 0}]))
    monkeypatch.setattr(worker.httpx, "Client", lambda **kwargs: client)
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.1:8b")
    monkeypatch.delenv("REQUIRE_GPU", raising=False)
    if require_gpu is not None:
        monkeypatch.setenv("REQUIRE_GPU", require_gpu)
    if starts:
        worker.main()
    else:
        with pytest.raises(RuntimeError, match="not running on the GPU"):
            worker.main()
    assert bool(started) is starts
