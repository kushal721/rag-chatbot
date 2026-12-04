# AGENTS.md — Rules for AI coding agents

You are working on **rag-chatbot**: a document Q&A chatbot for a business that **only shows an answer when the LLM rates its confidence 100 and every safety check passes**; otherwise it shows a helpful fallback. Every question is logged (hidden from users) with its answer and confidence, grouped by meaning with an **ask count**, so the owner can review unanswered questions (most-asked first), approve **verified answers**, manage **frequently changing data** (prices, departures) in an admin table or a linked Google Sheet, and read **accuracy reports**.

Demo business: *Yeti Ridge Treks*, a fictional trekking agency in Kathmandu. All data is fake.

Read this file fully before every task. If a task conflicts with this file or the docs, stop and ask.

## 1. Source of truth — read before coding

| Need | Read |
|---|---|
| What to build (FR-x / NFR-x) | `docs/requirements.md` |
| **How an answer is produced, confidence, safety checks, fallback** | `docs/answer-pipeline.md` ← the core spec |
| Components and data model | `docs/architecture.md` |
| Live data (admin table + Google Sheet sync) | `docs/live-data.md` |
| Accuracy and live reports | `docs/accuracy-reports.md` |
| Endpoints | `docs/api.md` |
| LLM prompt | `docs/prompts/answer-prompt.md` |
| Testing rules | `docs/testing.md` |
| Why things are as they are | `docs/adr/` |
| Work queue | `docs/backlog.md` and GitHub issues |

Never invent requirements, thresholds or table columns. Thresholds live in `app/config.py` with the defaults given in the docs.

## 2. Tech stack (change only with a new ADR)

- Python **3.12**, **FastAPI**, **uvicorn**, **httpx** (all outbound HTTP), **pydantic v2**, **pydantic-settings**
- **PostgreSQL on Supabase** with the **pgvector** extension and Postgres full-text search; **psycopg 3**, plain parameterised SQL in `app/repo/`; numbered migrations in `db/migrations/`. No ORM.
- **Embeddings:** Gemini `gemini-embedding-001` via `app/embeddings.py` (dimension from `EMBEDDING_DIM`, default 768)
- **LLM:** Groq (OpenAI-compatible, JSON output + tool calling) default, Gemini alternative, behind `app/llm.py`
- **Documents:** PDF (`pypdf`), Markdown, plain text
- **Google Sheets** (optional live-data source): Sheets API via service account
- **Frontend** (`web/`): React + Vite + TypeScript, plain CSS, two apps in one: the public business site with a chat widget on every page (`/`, `/treks/…`, `/about`) and admin (`/admin`: read-only when signed out — the real data with `ADMIN_PUBLIC_READ` on, else sample data — and editable when signed in; ADR-0010, ADR-0011)
- Quality: **ruff**, **mypy** (strict, `app/`), **pytest**, **pytest-asyncio**, **respx**
- Hosting: Render (API), Vercel (web), GitHub Actions (CI + scheduled jobs)

Add a dependency only with a reason in the PR. Prefer the standard library.

## 3. Project layout

```
app/
  main.py                # FastAPI app, routers, startup (shared httpx client, DB pool)
  config.py              # Settings incl. all thresholds
  business.py            # business.json model + loader (validated at startup)
  clock.py               # Clock protocol + SystemClock (inject; never datetime.now() in logic)
  api/
    chat.py              # POST /chat, POST /feedback
    admin.py             # /admin/* routes (login, review, verified, documents)
    admin_live.py        # /admin/live/* routes (live data, CSV import/export)
    internal.py          # /internal/* (cron-protected jobs)
  pipeline/
    answer.py            # orchestrates the full answer pipeline (docs/answer-pipeline.md)
    verified.py          # verified-answer matching, placeholder filling, template validation
    entities.py          # entity extraction + same/subset/conflict guard (ADR-0008)
    retrieval.py         # hybrid search (vector + full-text), reranking order
    generate.py          # LLM call, JSON parsing, tool loop for live data
    safety.py            # SC-1..SC-4 safety checks (pure functions)
    fallback.py          # fallback + clarification messages, suggestions
    logging.py           # question_log + question_groups upsert
    limits.py            # daily question limits per session / client
    review.py            # review actions: approve (template prep + validation), eval case
  ingest/
    parse.py             # PDF/MD/TXT -> text with page numbers
    chunk.py             # heading-aware chunking (keeps tables/lists together)
    index.py             # embed + store chunks, versioning
    folder.py            # documents in a folder (ingest script, evaluation --prepare)
  livedata/
    service.py           # read/write live_facts, history, staleness
    sheets.py            # Google Sheet sync (one-way, validated)
    tools.py             # LLM tool definitions for live data
    seed.py              # live data seed folders (seed script, evaluation --prepare)
  reports/
    eval_cases.py        # evaluation seed files: loading and cross-checks
    eval_prepare.py      # evaluation --prepare: migrate, empty, reseed the test database
    eval_runner.py       # offline accuracy evaluation (CLI)
    grading.py           # grading table, metrics, Markdown report (pure)
    live_report.py       # period / per-N-questions reports
    insights.py          # top topics, unmet demand, trends
  repo/                  # all SQL, one module per area
  embeddings.py
  llm.py
  privacy.py             # PII masking
db/migrations/           # 001_init.sql, 002_..., never edit an applied one
scripts/                 # migrate.py, ingest.py, seed_live_data.py, seed_eval.py, similarity_report.py,
                         # check_embeddings.py (real API smoke check, never in CI)
reports/                 # evaluation output (git-ignored)
data/
  sample-docs/           # fictional Yeti Ridge Treks documents
  seed/                  # live_facts seed CSVs, eval cases
tests/
  unit/  integration/  fakes.py
web/                     # React site + chat widget, admin (web/src/admin/)
docs/
```

## 4. Non-negotiable rules

1. **Confidence gate.** The user sees a generated answer **only** when the LLM's confidence is **100** *and* all safety checks pass. Anything else → fallback (or clarification). Never lower this gate in code.
2. **Safety checks are code, not prompt.** Implement SC-1 to SC-4 from `docs/answer-pipeline.md` in `pipeline/safety.py` as pure, unit-tested functions. They can only **lower** confidence, never raise it.
3. **Changing facts come from live data only.** Prices, departure dates, seats, offers and fees are read from `live_facts` via tools or placeholders. Never hard-code them, never trust them from document text (SC-3).
4. **Hidden logging.** Every question is logged with answer, confidence, signals, sources and outcome — but confidence scores, drafts and logs are **never** returned by public endpoints, except admin `GET` routes when `ADMIN_PUBLIC_READ` is on (ADR-0011; off by default). Public responses contain only what `docs/api.md` lists.
5. **Draft answers are always saved.** Below-100 answers are stored as drafts for review even though the user gets the fallback.
6. **Verified answers are versioned, never overwritten.** An edit inserts a new version and marks the old one `superseded`.
7. **Privacy.** Mask emails and phone numbers (`app/privacy.py`) before storing questions. Retention per `LOG_RETENTION_DAYS`. Show the privacy notice in the chat UI.
8. **Never commit secrets.** All keys via `app/config.py`; update `.env.example` when adding settings.
9. **All SQL in `app/repo/`**, parameterised. Never build SQL with f-strings.
10. **No real personal or client data** anywhere in the repo. Demo documents are fictional.
11. **Time:** store UTC (`timestamptz`); display in `BUSINESS_TIMEZONE` (Asia/Kathmandu). No naive datetimes.
12. **Graceful failure:** LLM/embedding/DB errors → fallback message to the user, error logged with outcome `error`.

## 5. Code style

- Type hints everywhere; `mypy app` passes. `ruff check .` and `ruff format .` pass. Line length 100.
- Pure logic (safety checks, chunking, placeholder filling, grouping decisions, report maths) has no I/O so it is easy to test.
- Inject `Clock`, `LLM`, `Embedder`, `Repo` dependencies; never call `datetime.now()` or providers directly inside logic.
- `logging` with structured `extra={...}`; no `print` in `app/`.
- Async route handlers; one shared `httpx.AsyncClient`.

## 6. Testing rules

- Every change ships with tests; bug fix = failing test first.
- Unit tests never touch the network: `respx` for HTTP, `FakeLLM`, `FakeEmbedder` (deterministic vectors), `FakeRepo` in `tests/fakes.py`.
- Coverage: `pipeline/safety.py`, `pipeline/verified.py`, `ingest/chunk.py`, `livedata/sheets.py` validation ≥ 90 %; project ≥ 80 %.
- CI never calls real LLM/embedding APIs. The accuracy evaluation runs manually or on schedule with real keys.
- Before saying a task is done:
  ```
  ruff check . && ruff format --check . && mypy app && pytest -q
  ```

## 7. Git workflow

- One issue = one branch = one PR. Branches: `feat/<issue#>-short-name`, `fix/…`, `docs/…`, `chore/…`, `ci/…`.
- Conventional Commits referencing the issue: `feat: add SC-3 live-data check (#18)`.
- Never push to `main`. PR uses the template and says `Closes #N`.
- Update `CHANGELOG.md` (Unreleased) and affected docs in the same PR.

## 8. How to work on a task

1. Read the issue, the FR numbers it links and the referenced doc sections.
2. Share a short plan (files, functions, tests) before coding if more than 3 files change.
3. Implement in small steps; run checks after each.
4. Update docs, `.env.example`, `CHANGELOG.md`.
5. Report: what changed, how it was tested, open questions.

## 9. Do not

- Change thresholds' meaning, the confidence gate, table schemas or public response shapes without being asked (schema change = new migration; never edit an applied one).
- Expose confidence, drafts, logs or admin data on public endpoints (the only exception is ADR-0011's opt-in public admin reads).
- Disable tests, lint or type checks to get green CI.
- Add analytics or third-party trackers to the web app.
- Commit `.env`, service-account JSON, uploaded documents other than `data/sample-docs/`, or generated reports with personal data.
