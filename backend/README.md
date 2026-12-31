# CV Chatbot backend

FastAPI provides `POST /api/chat` and `POST /api/job-match`, backed by local Ollama or an Ollama Runpod Serverless worker. MCP, a vector database, and an agent framework are not needed at application runtime. Replies and job comparisons use reviewed CV information. Successfully extracted job uploads and accepted chat messages are saved in a private SQLite archive for the owner.

## Optional Runpod inference

Local Ollama remains the default (`INFERENCE_PROVIDER=ollama`). For cloud GPU inference,
follow the [worker build and deployment guide](../deploy/runpod/README.md), then set
`INFERENCE_PROVIDER=runpod`, `RUNPOD_ENDPOINT_ID`, `RUNPOD_API_KEY`, and a matching
`OLLAMA_MODEL` in the ignored backend `.env`. Use `RUNPOD_TIMEOUT_SECONDS=300` and
`JOB_MATCH_TIMEOUT_SECONDS=600` to accommodate cold starts and both analysis stages.
Restart FastAPI after configuration changes. Missing cloud credentials fail settings
validation; provider failures never fall back silently to local inference.

The backend sends messages, relevant CV context, and JSON output schemas through
Runpod's queue API, polls with a bounded deadline, and cancels known unfinished jobs
on timeout or backend task cancellation. Local `OLLAMA_NUM_GPU` only applies to local
Ollama. Keep API keys server-side, and keep SQLite/uploads on the backend's persistent
disk. No model, private documents, or database are included in the worker build context.

Run `.venv/Scripts/python.exe -m app.check_inference` from `backend` to invoke the
selected provider with a fixed test prompt and no CV data. `/health` only reports
configuration/knowledge readiness and never starts a GPU worker.

## Setup (PowerShell)

From `backend` with Python 3.11+ installed:

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e '.[dev]'
Copy-Item .env.example .env
```

The development virtual environment has already been created for this checkout.

Install/start Ollama, then download the configured model:

```powershell
ollama pull llama3.1:8b
```

If Ollama is not already running, run `ollama serve` in another terminal. To select another installed model, set `OLLAMA_MODEL` in `backend/.env` and restart FastAPI.

## Import and review your documents

For fictional test data, run `.venv/Scripts/python.exe scripts/create_dummy_documents.py` from `backend`. It creates `data/dummy_cv.pdf`, `data/dummy_info.docx`, and the draft and active knowledge files. The generator refuses to overwrite existing documents or knowledge. Its data describes an invented candidate, Alex Marin. A local `data/test-questions.md` provides sample questions and expected facts. Replace the active knowledge when using your own CV.

Put your PDF CV and Word `.docx` file in `backend/data/`. Everything in that folder except `.gitkeep` is excluded from Git.

From `backend`:

```powershell
.venv/Scripts/python.exe -m app.ingest data/cv.pdf data/info.docx
```

This creates `data/knowledge.draft.md` and refuses to overwrite an existing draft. Review the text locally, fix PDF reading order, check dates and table content, and remove details recruiters should not receive. Then create the active knowledge file:

```powershell
Copy-Item data/knowledge.draft.md data/knowledge.md
```

Use a different `--output` path for subsequent imports or remove the old draft yourself. The API rereads the approved knowledge file for each request. Source labels such as `CV, page 1` are preserved for answer references. PDF image-only pages require OCR outside this importer. Word extraction covers body paragraphs and tables, not every possible embedded object, header, or footnote. Older `.doc` files must be converted to `.docx`.

Knowledge is limited to 12,000 characters; oversized documents are rejected rather than silently truncated. Shorten the reviewed file if needed. A missing or empty knowledge file returns a setup error without calling the model. Review generated answers too: prompt instructions and references reduce unsupported claims but do not guarantee factual answers.

## Run

```powershell
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Interactive API documentation: http://localhost:8000/docs. Set `API_DOCS=false` to turn off `/docs`, `/redoc` and `/openapi.json`; the public start script does.

`GET /health` reports API liveness, knowledge availability, and the configured model. It does not check whether Ollama or its model is ready.

From `frontend`, copy `.env.example` to `.env.local` if a custom backend URL is needed, then run `npm run dev`. The default URL is `http://localhost:8000`; the default allowed frontend origin is `http://localhost:3000`. Restart Next.js after changing `NEXT_PUBLIC_API_URL` (rebuild for production).

## API contract

```json
{
  "conversationId": "30c0e97b-fbf7-4d42-b1ca-03265d5ed870",
  "messageId": "e70cbeae-204c-4cbe-8fda-5d96263dff78",
  "prompt": "What technical experience does the candidate have?",
  "history": [{ "role": "user", "content": "Tell me about the candidate." }]
}
```

The prompt excludes previous messages. History may contain only `user` and `assistant` roles; client-supplied system messages are rejected. The response is `{ "content": "..." }`. The frontend validates this response at runtime.

`conversationId` must be a UUID and stays the same across every message in one conversation. Use a different UUID for each new conversation/session. `messageId` is an optional UUID identifying one prompt; the frontend supplies it, and the backend generates one when omitted. Retrying a completed message with the same IDs and prompt returns its saved reply without duplicating records or invoking the model again. Reusing a message ID for different text/conversation or resending a pending message returns 409. Failed messages can be retried with the same message ID.

## Saved conversations

The existing private SQLite database (`JOB_STORAGE_PATH`, default `backend/storage/job_descriptions.sqlite3`) now also contains `conversations` and `conversation_messages`. Existing job uploads are preserved. Each conversation has a UUID, title, and UTC timestamps. Each message has its own UUID, a conversation foreign key, role, content, timestamp, and status. An assistant message's `reply_to` references its user prompt. Messages are listed in insertion order; deleting a conversation through the owner command cascades to all its messages.

A UUID is generated in the browser on every chat page mount (including refresh), and each **New conversation** click always generates another UUID, even if the previous conversation is empty. Switching sidebar entries retains their IDs. Empty conversations are registered in SQLite only when their first prompt is accepted. A prompt is archived as `pending` before inference; the reply and `completed` status are saved together before returning success. Model failures preserve the prompt as `failed`. On startup, the single FastAPI worker marks interrupted pending prompts as failed. Resending the same message ID retries the original prompt. Recovery itself does not submit inference jobs. Requests rejected during input validation, rate limiting, busy checks, or missing-CV checks are not archived.

Conversation history still comes from the bounded `history` field for model context. Only actual prompts and model replies are archived; resubmitted history is not inserted as new messages. Browser history and drafts are in memory and are not restored after a refresh. Removing a chat from the browser sidebar does not remove the owner's archive. A cancelled browser request may still complete on the server and be archived. No public conversation listing, retrieval, or delete endpoints are exposed, and IDs do not act as authenticated recruiter accounts.

Owner commands, run locally from `backend`:

```powershell
.venv/Scripts/python.exe -m app.saved_conversations list
.venv/Scripts/python.exe -m app.saved_conversations show CONVERSATION_UUID
.venv/Scripts/python.exe -m app.saved_conversations delete CONVERSATION_UUID
```

`list` also accepts `--limit` and `--offset`. Records remain until the owner deletes them. Database files and sidecars remain excluded from Git. Keep the database directory private on the host. The archive stores chat conversations only; the job-fit report flow remains separate.

Requests allow at most 2,000 prompt characters, 12 history messages, and 4,000 total history characters. The frontend retains only a contiguous recent history within those limits. Chat uses the same context window as job analysis (`JOB_MATCH_CONTEXT_TOKENS`, default 16,384 tokens) and a 400-token output limit. Character limits are conservative estimates, not exact token counts; test with the actual documents and languages before deployment.

With Ollama or Runpod, one agent request runs at a time per API process. Chat and job analysis share the generation lock and the default per-IP limit of 20 requests per minute (429). Busy requests return 503. Model timeouts return 504, Ollama connectivity errors 503, and invalid upstream responses 502. Deleting a conversation cancels the browser request; an already running server generation may finish until the server timeout.

## Daily Runpod limits

With `INFERENCE_PROVIDER=runpod`, the backend also limits spending per UTC day. Local Ollama is not limited.

| Setting | Default | Purpose |
| --- | --- | --- |
| `DAILY_GPU_MINUTES` | 60 | Shared by all visitors; `0` pauses everything that uses Runpod |
| `DAILY_CHATS_PER_VISITOR` | 30 | Chat requests per visitor |
| `DAILY_JOB_MATCHES_PER_VISITOR` | 5 | Job analyses per visitor |
| `RUNPOD_IDLE_SECONDS` | 30 | Added to every request; match the endpoint's idle timeout |

Usage is stored in the private SQLite database, so restarting does not reset it. GPU time is estimated from request duration, including the queue, plus idle seconds; it is not Runpod's bill and normally overcounts. A request already running may finish, so the total can pass the budget by one request. Failed requests count, while saved replies returned for a retry do not. If usage cannot be read or saved, requests are refused. Reaching a limit returns 429 with a message the frontend shows.

Visitors are identified by IP address (IPv6 by `/64` network). Addresses from earlier days are deleted by the next billed request. Behind a reverse proxy, Uvicorn reads `X-Forwarded-For` only from trusted proxies: `127.0.0.1` by default, otherwise set `--forwarded-allow-ips` to the proxy's address. Do not use `*`, which lets visitors invent addresses. If this is wrong, everyone shares one visitor's limits.

## Claude (hosted by Anthropic)

Chat and job analysis can use Anthropic's hosted Claude models, which need no GPU and have no cold start. Create an API key in the [Claude Console](https://platform.claude.com/), then set these in `backend/.env` and restart the backend:

| Setting | Default | Purpose |
| --- | --- | --- |
| `INFERENCE_PROVIDER` | `ollama` | `anthropic` uses Claude for chat and job analysis; `runpod` or `ollama` switches back |
| `JOB_MATCH_PROVIDER` | `default` | `anthropic` keeps job analysis on Claude when chat uses another provider |
| `ANTHROPIC_API_KEY` | none | Required for Claude; keep it only in `backend/.env` |
| `CLAUDE_MODEL` | `claude-haiku-5-5` | Or `claude-sonnet-5-6` or `claude-opus-5-6`, which are stronger but cost about 20 and 40 times as much |
| `CLAUDE_CHAT_TIMEOUT_SECONDS` | 60 | Limit for each attempt at a chat answer |
| `DAILY_CLAUDE_DOLLARS` | 1 | Estimated spending by all visitors on chat and analysis per UTC day; `0` pauses both |

There is no automatic failover between providers. The per-visitor daily limits still apply, but the GPU budget does not. Costs are estimated from the tokens each response reports and the prices in `app/claude.py`; update those if prices change. Requests already running may finish, so the total can pass the limit slightly. Also set a monthly spend limit in the Console and keep auto-reload off: that is the hard cap if the key leaks.

The reviewed CV text, chat messages and job descriptions are sent to Anthropic. Opus and Sonnet requests that a safety filter declines are retried on another Claude model by Anthropic; Haiku has no such fallback. Up to five visitors can chat at once, and one analysis runs at a time.

## Job-match analysis (text input)

Start the backend as described above. Open `/docs` to try `POST /api/job-match`, or run this from `backend`:

```powershell
Invoke-RestMethod -Uri http://localhost:8000/api/job-match `
  -Method Post -ContentType 'application/json' `
  -Body (Get-Content -Raw examples/job-match.json) -TimeoutSec 260 |
  ConvertTo-Json -Depth 12
```

The request is `{ "jobDescription": "..." }`. The server loads the reviewed CV itself; clients cannot override it. Open `http://localhost:3000/job-match` or choose **Analyze a job description** in the chat sidebar to paste text or upload a PDF/DOCX, review the extracted text, and request the report.

The report contains `jobTitle`, `summary`, `requirements`, `strengths`, `gaps`, `questions`, and `limitations`. Each requirement includes its stable report-local `id`, description, `importance`, original `jobExcerpt`, `status`, `candidateEvidence` (source ID, label and quote), `explanation`, and optional `followUpQuestion`. `strengths` and `gaps` contain requirement IDs for referencing the detailed entries. Unknown means the information is not established, not that the candidate lacks a skill. A gap requires explicit contradictory evidence; partial support and unknowns require a clarification question. The summary counts validated assessments and is constructed by the backend, not generated independently by the model.

Analysis has two stages: extract requirements from the description, then compare them against server-provided CV sections. Ollama receives JSON schemas, and Pydantic validates its output. The server verifies each requirement on its own. Excerpts must appear in the description and candidate quotes in the CV (ignoring whitespace); a quote cited under the wrong section is moved to the right one, and unverifiable quotes are never published. Requirements that fail are sent once more on their own with an explanation, and are marked unknown if they still fail. Extracted items that are duplicates or not in the description are left out, and the report's limitations say how many. This makes two model calls normally, at most four with corrections. If nothing can be verified, the API returns 502; incomplete token-limited output is never used. The backend log records how many items failed, without document text.

Input is limited to 30–8,000 characters. Up to 40 distinct requirements are supported; if the extraction model reports more, the API returns 422 and asks for a narrower description. Quote presence and schema validation cannot guarantee correct interpretations or complete extraction. In particular, a model could still mislabel a requirement or overlook one; use the manual evaluation cases in `examples/job-match-evaluation.md` before relying on results. No hiring decision or probability score is returned.

Job-analysis settings (also listed in `.env.example`):

| Setting | Default | Purpose |
| --- | --- | --- |
| `JOB_MATCH_TIMEOUT_SECONDS` | 240 | Total deadline across both stages and corrections |
| `JOB_MATCH_CONTEXT_TOKENS` | 16384 | Context window for job analysis and chat; one size avoids model reloads |
| `JOB_MATCH_OUTPUT_TOKENS` | 4096 | Output limit per model call |

The timeout and output budgets are independent of chat; the context window is shared. Larger context windows need additional memory; measure latency with the installed model and actual documents. The deadline bounds the API request even when correction is needed. Character limits do not guarantee token fit for every language; reduce input or adjust the context after measurement. An already submitted Ollama generation may continue briefly after request cancellation.

If the installed Ollama GPU runner fails with a CUDA/toolchain error, set `OLLAMA_NUM_GPU=0` in `backend/.env` to request CPU-only inference for both chat and job analysis. Leaving it unset retains Ollama's automatic GPU selection. CPU inference can be slower; use a locally available model and measure latency. No driver changes or automatic model downloads are performed by the app.

`POST /api/job-description/extract` accepts one multipart `file` field and returns `{ "documentId": "...", "text": "...", "warnings": ["..."] }`. It uses neutral job-description labels, not CV labels. Uploads are limited to 5 MB, PDFs to 10 pages, and extracted text to 8,000 characters. Expanded DOCX archives are limited to 10 MB and 1,000 entries. Streamed request bodies are bounded before multipart parsing can spool a large file. Each document is read in a separate process, which is stopped after `UPLOAD_EXTRACT_SECONDS` (default 20) with a 422. Temporary extraction files and multipart files are cleaned up after the original bytes and extracted text are saved in SQLite; uploaded text never replaces `knowledge.md`. Scanned PDFs require OCR elsewhere or pasted text. Review the preview for extraction errors before submitting it for analysis.

## Private saved job descriptions

Successful PDF/DOCX uploads are automatically archived in `backend/storage/job_descriptions.sqlite3`. Set `JOB_STORAGE_PATH` in `backend/.env` to override this location; relative paths are resolved against `backend`, not the terminal's working directory. SQLite uses Python's standard library, so there is no separate database service or new dependency to install. The database is initialized on backend startup. Failure to initialize stops startup; failure to save an upload returns 503 instead of claiming success.

Each row contains a generated UUID, original basename (metadata only), media type, byte size, SHA-256 checksum, UTC upload timestamp, extraction status, extracted text, and the original file bytes as a SQLite BLOB. Keeping the file and text in one database transaction avoids separate filesystem/database consistency problems. Repeat uploads are saved as separate records. Rejected or unextractable uploads are not archived. Text pasted directly into analysis, recruiter edits after preview, and generated reports are not saved by this feature.

The archive has no public listing, retrieval, download, or delete routes, and no recruiter history UI. A returned document ID does not grant HTTP access. The owner reads it through filesystem access or the following local commands, run from `backend`:

```powershell
# List recent upload metadata (use --limit and --offset for pagination)
.venv/Scripts/python.exe -m app.saved_jobs list

# Show one upload's metadata and extracted text
.venv/Scripts/python.exe -m app.saved_jobs show DOCUMENT_ID

# Export the original upload or its extracted text to an explicit path
.venv/Scripts/python.exe -m app.saved_jobs export DOCUMENT_ID saved-job.docx
.venv/Scripts/python.exe -m app.saved_jobs export DOCUMENT_ID saved-job.txt --text

# Remove one record from the archive
.venv/Scripts/python.exe -m app.saved_jobs delete DOCUMENT_ID
```

Export refuses to overwrite an existing file. An exported original is a visitor's file: on Windows it gets the mark of an internet download, so Word opens it in Protected View and blocks its macros. That mark needs an NTFS drive; elsewhere the export is refused, and `--text` still works. Uploads remain until the owner deletes them; no automatic expiry is configured. Deletion removes the archive record, not any prior exports or backups. `backend/storage/`, including SQLite WAL/SHM sidecars, is excluded from Git. Access is limited by the backend machine's filesystem permissions; do not serve this directory as static files. Back up SQLite using a SQLite-aware backup tool or stop the backend before copying the database and any remaining sidecar files.

Uploads share the per-IP rate limit and have a separate one-at-a-time extraction lock. Each visitor can upload `DAILY_UPLOADS_PER_VISITOR` files per UTC day (default 10), and all visitors together `DAILY_UPLOADS_TOTAL` (default 50, at most about 250 MB). These limits apply with every inference provider. Files that fail extraction count; files with a wrong type or size do not. Every other request body is limited to 256 KB. A hostile document can keep one CPU core busy and block other uploads only until the extraction time limit. The extraction process has the backend's own access to the computer and no memory limit, so it bounds time, not what a parser bug could reach. The frontend supports cancellation, errors and retry; browser cancellation does not guarantee an already submitted local model generation stops immediately.

Live verification on this checkout succeeded for one FastAPI requirement using `llama3.1:8b`, `OLLAMA_NUM_GPU=0`, and an 8,192-token analysis context. It took about 120 seconds. Automatic GPU selection failed locally with a CUDA/PTX toolchain error. Accuracy and latency for longer job descriptions still need evaluation.

## Tests

```powershell
.venv/Scripts/python.exe -m pytest -q
```

Tests use synthetic documents and mocked Ollama responses; they do not assert model quality. Before public release, evaluate real recruiter questions against reviewed CV facts, missing information, and instruction-changing prompts.

## Hosting

Production addresses:

| Part | Address | Setting |
| --- | --- | --- |
| Frontend (Vercel, root directory `frontend`) | `https://your-site.example` | `NEXT_PUBLIC_API_URL` in Vercel: the backend address below, without a trailing slash |
| Backend (own computer, Tailscale Funnel) | `https://YOUR-COMPUTER.YOUR-TAILNET.ts.net` | `PUBLIC_FRONTEND_ORIGIN=https://your-site.example` in `backend/.env`, applied by the start script |

The backend allows one exact origin, so redirect the `www` address to the main one in Vercel. The site uses HTTPS, so the API needs a certificate too. `data/knowledge.md` and `.env` are not in Git; on another server, copy them privately.

### Host on your own computer

[start-backend.ps1](../deploy/home/start-backend.ps1) runs one backend process on `127.0.0.1:8000` and restarts it if it stops, with the interactive API pages turned off. Tailscale Funnel gives it a public HTTPS address without opening router ports. Run from the repository root:

```powershell
# Start now, or start hidden at every Windows sign-in
powershell -File deploy/home/start-backend.ps1
powershell -File deploy/home/start-backend.ps1 -InstallStartup

# Publish it; this survives restarts
tailscale funnel --bg 8000

# Take it offline
tailscale funnel --https=443 off

# Load code or .env changes: the script starts a new process within seconds
Stop-Process -Id (Get-NetTCPConnection -LocalPort 8000 -State Listen).OwningProcess
```

Funnel supports only `ts.net` addresses, so a custom API domain is not possible with it. It replaces `X-Forwarded-For` with the visitor's address, which the per-visitor limits rely on. Cloudflare Tunnel does not fit this API: it ends requests that send nothing for 100 seconds, and chat can take 300. The computer must stay awake, online and signed in. Errors are in `storage/public-backend.log`. Stop the script before developing on port 8000.

### Run it in a container

[compose.yaml](../deploy/home/compose.yaml) runs the same backend in Docker instead of the start script. Docker Desktop is free for personal use. A break-in through the API then reaches only `data/knowledge.md` (read-only), `storage/` and the settings in `.env`, not the rest of the computer. The container runs as an unprivileged user with a read-only filesystem and at most 1 GB of memory. It can still reach the internet, which Claude needs, and so also other devices on your network.

Both use port 8000, so stop the start script first and delete its startup shortcut if you installed it. `data/knowledge.md` must exist before the first start. Run from the repository root:

```powershell
# Build and start. Run it again to load code or .env changes
docker compose -f deploy/home/compose.yaml up -d --build

# State and errors
docker compose -f deploy/home/compose.yaml ps
docker compose -f deploy/home/compose.yaml logs

# Stop it
docker compose -f deploy/home/compose.yaml down
```

Docker restarts the container after a crash and whenever Docker Desktop starts, so turn on **Start Docker Desktop when you sign in** in its settings. Tailscale Funnel stays as above. Edits to `data/knowledge.md` apply without a restart. The container trusts the visitor address only from its own network's gateway, which is where Funnel's requests arrive. `OLLAMA_URL` on `127.0.0.1` points at the container itself, so use Claude or Runpod with this setup.

While the container runs, use the owner commands inside it, because two systems must not open the SQLite database at once:

```powershell
docker compose -f deploy/home/compose.yaml exec backend python -m app.saved_jobs list
docker compose -f deploy/home/compose.yaml exec backend python -m app.saved_conversations list
```

To export an original upload, stop the container (`docker compose -f deploy/home/compose.yaml stop`), run the Windows export command above, which adds the download mark, and start it again with `start`.

Keep Ollama private and expose only the application through HTTPS when deploying. Rate limits and concurrency are process-local, so use one API worker for this configuration. Source references are model-generated text, not independently verified citations. Streaming responses can be added after the basic model quality and latency are measured.
