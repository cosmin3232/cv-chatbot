"""Exercise the production UI, real inference, and SQLite across an API restart."""

import argparse
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

import httpx
from docx import Document
from playwright.sync_api import expect, sync_playwright


BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"
UI = "http://localhost:3000"
API = "http://localhost:8000"
FACT = "Alex Marin developed Python APIs with FastAPI."
JOB = "Experience developing Python APIs with FastAPI is required."


@contextmanager
def service(command, cwd, env, url, log):
    with log.open("ab") as output:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 45
            with httpx.Client(trust_env=False, timeout=2) as client:
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get(url).is_success:
                            break
                    except httpx.RequestError:
                        pass
                    time.sleep(0.5)
                else:
                    raise RuntimeError(f"Could not start {url}. See {log}")
            yield
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    # The Windows venv launcher can have a separate Python child.
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                                   check=True, stdout=subprocess.DEVNULL)
                else:
                    process.terminate()
                process.wait(timeout=15)


def browser_journey(job_path, channel):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel)
        page = browser.new_page()
        page.goto(UI)
        question = "Which Python framework did Alex Marin use for APIs? Answer in one sentence."
        page.get_by_label("Your message").fill(question)

        def wait_for_post(path):
            return page.expect_response(
                lambda r: r.url == API + path and r.request.method == "POST", timeout=620_000)

        with wait_for_post("/api/chat") as pending:
            page.get_by_role("button", name="Send message").click()
        chat = pending.value
        assert chat.ok, f"Chat returned {chat.status}"
        reply = chat.json()["content"]
        assert "fastapi" in reply.lower(), reply
        expect(page.get_by_label("Conversation messages")).to_contain_text("FastAPI", ignore_case=True)
        print("Browser received a grounded chat reply:", reply, flush=True)

        page.get_by_role("link", name="Analyze a job description").click()
        with wait_for_post("/api/job-description/extract") as pending:
            page.get_by_label("Upload PDF or Word").set_input_files(job_path)
        upload = pending.value
        assert upload.ok, f"Upload returned {upload.status}"
        preview = upload.json()
        assert JOB in preview["text"]
        expect(page.locator("#job-description")).to_have_value(preview["text"])
        print("Browser uploaded the DOCX and displayed its extracted text.", flush=True)

        with wait_for_post("/api/job-match") as pending:
            page.get_by_role("button", name="Analyze fit").click()
        response = pending.value
        assert response.ok, f"Job match returned {response.status}: {response.text()}"
        requirements = response.json()["requirements"]
        assert len(requirements) == 1, requirements
        row = requirements[0]
        assert row["status"] == "supported" and row["importance"] == "required", row
        # Extraction can include the section heading in the reviewed browser text.
        assert row["jobExcerpt"] in preview["text"] and "fastapi" in row["jobExcerpt"].lower(), row
        evidence = next(e for e in row["candidateEvidence"] if e["source"] == "CV, page 1"
                        and e["quote"] in FACT and "fastapi" in e["quote"].lower())
        article = page.get_by_role("article")
        for value in ("Supported", evidence["quote"], evidence["source"], row["explanation"]):
            expect(article).to_contain_text(value)
        print("Browser report verified:", evidence["quote"], "/", evidence["source"], flush=True)
        return chat.request.post_data_json, reply, preview


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("ollama", "runpod"), default="ollama")
    parser.add_argument("--browser-channel", default="msedge")
    args = parser.parse_args()
    for port in (3000, 8000):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    run = BACKEND / "storage" / "verification" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8])
    run.mkdir(parents=True)
    print("Verification files:", run, flush=True)
    knowledge, db, job = run / "knowledge.md", run / "archive.sqlite3", run / "role.docx"
    knowledge.write_text("## CV, page 1\n" + FACT, encoding="utf-8")
    document = Document()
    document.add_paragraph(JOB)
    document.save(job)
    env = {**os.environ, "INFERENCE_PROVIDER": args.provider,
           "JOB_MATCH_PROVIDER": "default", "KNOWLEDGE_PATH": str(knowledge),
           "JOB_STORAGE_PATH": str(db), "FRONTEND_ORIGIN": UI, "OLLAMA_TIMEOUT_SECONDS": "300",
           "JOB_MATCH_TIMEOUT_SECONDS": "600"}
    if args.provider == "ollama":
        env["JOB_MATCH_CONTEXT_TOKENS"] = "8192"  # Lighter for local CPU; Runpod must match its worker.
    def api_server():
        return service([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                        "--port", "8000"], BACKEND, env, API + "/health", run / "api.log")

    with api_server(), service([shutil.which("node") or "node", "node_modules/next/dist/bin/next",
                                "start", "-H", "127.0.0.1", "-p", "3000"],
                               FRONTEND, os.environ.copy(), UI, run / "frontend.log"):
        body, reply, upload = browser_journey(job, args.browser_channel)

    with api_server(), httpx.Client(trust_env=False, timeout=10) as client:
        assert client.get(API + "/health").json()["inferenceProvider"] == args.provider
        cached = client.post(API + "/api/chat", json=body)
        cached.raise_for_status()
        assert cached.json()["content"] == reply
        with closing(sqlite3.connect(db)) as connection:
            messages = connection.execute(
                "SELECT content, status FROM conversation_messages WHERE conversation_id=? ORDER BY sequence",
                (body["conversationId"],)).fetchall()
            assert messages == [(body["prompt"], "completed"), (reply, "completed")]
            stored = connection.execute("SELECT extracted_text, original_file FROM job_descriptions WHERE id=?",
                                        (upload["documentId"],)).fetchone()
            assert stored == (upload["text"], job.read_bytes())
    print("Restart verified: cached reply, two completed messages, original DOCX and extracted text.", flush=True)


if __name__ == "__main__":
    main()
