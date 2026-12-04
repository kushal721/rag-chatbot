# Roadmap and backlog

Create these as GitHub issues **in this order** so numbers match references elsewhere (e.g. #8 sample docs, #26 sheet sync). Each issue: matching template, labels shown, milestone, acceptance criteria as checkboxes. The agent can create them with `gh issue create` — see `docs/ai-workflow.md`.

Milestones: **v0.1 Foundation · v0.2 Knowledge · v0.3 Answer engine · v0.4 Admin · v0.5 Reports · v1.0 Portfolio**

Labels: `type:feature|bug|task|docs` · `area:pipeline|ingest|livedata|admin|web|reports|db|ci` · `priority:must|should|could` · `good-first-ai-task` · `blocked`

---

## v0.1 Foundation

### #1 chore: project skeleton, settings and green CI
`type:task` `area:ci` `priority:must` · NFR-7
- [x] Layout from `AGENTS.md` §3 with empty modules; `GET /health` + test
- [x] `app/config.py` covering every `.env.example` variable (typed, defaults from docs)
- [x] Dependencies installed and pinned in `requirements*.txt`
- [x] ruff, mypy, pytest pass locally and in CI; branch protection on `main`

### #2 chore: database schema, migrations and repo layer
`type:task` `area:db` `priority:must` · `architecture.md` §3
- [x] `db/migrations/001_init.sql`: `create extension vector`, all tables, indexes (HNSW, GIN), constraints
- [x] `scripts/migrate.py` with `schema_migrations`
- [x] `app/repo/` protocols + Postgres implementations; `tests/fakes.py` `FakeRepo`

### #3 feat: business config loader
`type:feature` `area:pipeline` `priority:must` `good-first-ai-task` · NFR-9
- [x] Pydantic model for `app/business.json` incl. `live_field_triggers` and `entities` (no alias claimed by two entities); startup fails clearly on invalid config; tests

### #4 feat: privacy masking and session rate limit
`type:feature` `area:pipeline` `priority:must` `good-first-ai-task` · FR-25, NFR-4
- [x] `privacy.mask()` for emails and phone numbers (Nepali + international); tests
- [x] Rate limits per session and per client (`client_hash` = HMAC of IP, `CLIENT_HASH_SECRET`) per day from `question_log` (`answer-pipeline.md` §10); tests

## v0.2 Knowledge

### #5 feat: embeddings client
`type:feature` `area:ingest` `priority:must` · ADR-0003
- [x] `embeddings.embed(texts, task)` for Gemini with `EMBEDDING_DIM`; batching; retry on 429; respx tests
- [x] `FakeEmbedder` (deterministic)

### #6 feat: document parsing
`type:feature` `area:ingest` `priority:must`
- [x] PDF (pages), Markdown (front matter: slug, title, effective_date, valid_until), TXT; size/type checks; tests

### #7 feat: heading-aware chunking
`type:feature` `area:ingest` `priority:must` · `architecture.md` §2
- [x] Heading split → paragraph packing ~350 tokens, ~50 overlap; tables/lists never split; heading path; ≥ 90 % coverage

### #8 docs: write the sample documents
`type:docs` `area:ingest` `priority:must`
- [x] All files listed in `data/sample-docs/README.md`, following its rules (no prices/dates in documents)

### #9 feat: ingestion with versioning
`type:feature` `area:ingest` `priority:must` · FR-13
- [x] Parse → chunk → embed → store; same slug = new version, old chunks deleted, old doc `superseded`
- [x] Linked verified answers → `needs_recheck` (`document_updated`)
- [x] `scripts/ingest.py <folder>`; tests with fakes

### #10 feat: hybrid retrieval
`type:feature` `area:pipeline` `priority:must` · `answer-pipeline.md` §3
- [x] Vector + full-text candidates, RRF (k=60), top K; excludes retired/expired docs; source IDs `D#`; tests
- [x] `scripts/similarity_report.py` + threshold calibration per `answer-pipeline.md` §2.1; measured table and calibrated defaults committed

## v0.3 Answer engine

### #11 feat: LLM client
`type:feature` `area:pipeline` `priority:must` · ADR-0002
- [x] `llm.chat(messages, tools, json=True)` for Groq and Gemini; timeout; one retry; typed errors; respx tests

### #12 feat: live data service, seed and LLM tools
`type:feature` `area:livedata` `priority:must` · FR-7, `live-data.md`
- [x] Data sets with typed fields; rows; history; staleness
- [x] `scripts/seed_live_data.py data/seed` creates the demo data sets (4, then `booking_terms` in #76)
- [x] Tools `list_live_datasets`, `get_live_facts` returning `L#` sources; tests

### #13 feat: generation step
`type:feature` `area:pipeline` `priority:must` · FR-2
- [x] Load prompt from `docs/prompts/answer-prompt.md`; sources block; tool loop (max rounds); JSON schema validation; one retry on invalid JSON; tests with `FakeLLM`

### #14 feat: safety checks SC-1..SC-3
`type:feature` `area:pipeline` `priority:must` · FR-3, ADR-0004
- [x] Pure functions per `answer-pipeline.md` §5 incl. number/date/currency normalisation
- [x] SC-3 live-question detection with `live_field_triggers` (whole-word phrases); false-positive tests
- [x] Final confidence = min(LLM, caps); never raises; ≥ 90 % coverage with the cases in `testing.md`

### #15 feat: verified answers core
`type:feature` `area:pipeline` `priority:must` · FR-6, FR-14, ADR-0005
- [x] Search active, non-expired answers; direct vs context thresholds
- [x] Entity guard `pipeline/entities.py` (ADR-0008) applied to direct and context matches
- [x] Context verified answers: placeholders filled before the LLM, values added as `L#` sources
- [x] `validate_template` (no literal live values) + auto-conversion helper
- [x] Placeholder parse/fill with format + "as of"; unresolved → `needs_recheck` and continue
- [x] Versioning in repo (new version supersedes); tests

### #16 feat: fallback, clarification and related questions
`type:feature` `area:pipeline` `priority:must` · FR-4, FR-5
- [x] Templates from `business.json`; up to 3 related questions; limit/error messages; tests

### #17 feat: answer pipeline and POST /chat
`type:feature` `area:pipeline` `priority:must` · FR-1, NFR-6
- [x] Orchestrate steps 0–6; skip LLM when no relevant context
- [x] Public response exactly as `api.md` (no confidence/draft/checks — test asserts absence)
- [x] `GET /suggestions`; CORS

### #18 feat: logging and question groups
`type:feature` `area:pipeline` `priority:must` · FR-8, FR-9, ADR-0007
- [x] Background insert into `question_log` (draft always saved, masked text, checks JSON, `public_id`)
- [x] Group upsert at `GROUP_SIMILARITY_THRESHOLD` (0.75) + entity guard `same`: `ask_count`, latest answer/confidence/outcome, review status rules; tests

### #19 feat: feedback endpoint
`type:feature` `area:pipeline` `priority:must` · FR-12
- [x] `POST /feedback`; 👎 → group `thumbs_down` + `needs_review`; 24 h window; tests

### #20 feat: chat UI
`type:feature` `area:web` `priority:must` · FR-22, NFR-10
- [x] `web/` React + Vite + TS; business website (trek pages from `data/sample-docs`, no prices) with a bottom-right chat widget; chat, starter questions, sources panel (document/page/snippet, "Verified answer", live "as of"), 👍/👎, fallback with related questions, privacy notice; mobile + keyboard accessible
- [ ] Deployed to Vercel; release v0.3.0

## v0.4 Admin

### #21 feat: admin authentication
`type:feature` `area:admin` `priority:must` · FR-24
- [x] Login → signed expiring token; dependency guarding `/admin/*`; login throttle (`ADMIN_LOGIN_MAX_ATTEMPTS` / `ADMIN_LOGIN_WINDOW_MINUTES` → 429); tests

### #22 feat: review queue and actions
`type:feature` `area:admin` `priority:must` · FR-10, FR-11
- [x] Three lists per `answer-pipeline.md` §4 (unanswered sorted by ask_count)
- [x] Group detail with draft, sources, checks, reason, recent questions
- [x] Approve / edit & approve (→ verified answer v1 + eval case; live literals auto-converted, leftovers → 422), out of scope, docs missing; tests

### #23 feat: verified answers management API
`type:feature` `area:admin` `priority:must` · FR-14
- [x] List, history, edit = new version, retire, mark rechecked; template validation on save (placeholders resolve, no literal live values); tests

### #24 feat: documents management API
`type:feature` `area:admin` `priority:must` · FR-13
- [x] Upload / new version (multipart), list with chunk counts, retire; triggers ingestion; tests

### #25 feat: live data management API
`type:feature` `area:livedata` `priority:must` · FR-15, FR-17
- [x] Data set create; row CRUD (409 when sheet-linked); history; CSV import (dry run) / export; stale flag
- [x] Change propagation: dependent groups → `latest_answer_stale`; tests

### #26 feat: Google Sheet link and sync
`type:feature` `area:livedata` `priority:should` · FR-16, ADR-0006
- [x] Link (test sync first), column map, one-way sync with validation + diff + history, sync log, unlink
- [x] `POST /internal/sync-sheets` (CRON_SECRET); `scheduled.yml` every 15 min; tests with `FakeSheets`

### #27 feat: admin UI
`type:feature` `area:web` `priority:must` · FR-23
- [x] `/admin` shell, login, view-only demo with sample data (ADR-0010); review queue (3 tabs), group detail + actions, verified answers (history), documents, live data table + history
- [x] Connect each page to its API as #22–#26 land; CSV import/export, sheet link + sync log, document upload
- [x] Settings page (bot on/off, read-only server configuration)
- [ ] Release v0.4.0

## v0.5 Reports

### #28 feat: evaluation cases
`type:feature` `area:reports` `priority:must` · FR-19
- [x] `data/seed/eval_cases.yaml` with ≥ 60 cases across the categories in `accuracy-reports.md`
- [x] `scripts/seed_eval.py`; approved verified answers auto-create cases (from #22)
- [x] `data/seed/verified_answers.yaml` (placeholders, no literal live values) for the `verified` category

### #29 feat: evaluation runner and report
`type:feature` `area:reports` `priority:must` · FR-18
- [x] Runs real pipeline with fixed clock; grading table; draft grading for blocked 100s; metrics incl. both calibrations; per category; vs previous run
- [x] Saves `eval_runs`/`eval_results`; writes `reports/eval-YYYY-MM-DD.md`; `eval.yml` (manual + weekly)
- [x] Uses only `TEST_DATABASE_URL` (refuses otherwise); `--prepare` migrates, wipes and reseeds per `accuracy-reports.md` "Test database"
- [x] Admin endpoints to list/view runs (runs published from the test database with `--publish`)
- [x] Cases created by approval copied from production by `--prepare` and published back by id (#77)

### #30 feat: live reports
`type:feature` `area:reports` `priority:must` · FR-20
- [x] Date range or last N; all sections in `accuracy-reports.md` §2; Markdown/CSV export; admin UI page
- [x] Review decisions recorded with their time (`review_actions`, migration 002) for the Review section

### #31 feat: business insights
`type:feature` `area:reports` `priority:should` · FR-21
- [x] Top questions + trend, unmet demand, topics, busiest hours, weekly fallback rate; admin UI page
- [x] Admin-set topics (`PATCH /admin/groups/{id}`)
- [ ] LLM topic suggestions (needs a job and prompt spec)

### #32 feat: retention cleanup and re-check flags
`type:feature` `area:admin` `priority:must` · NFR-4
- [x] `POST /internal/cleanup`: delete old logs (groups keep counts), flag verified answers past `review_by`; daily in `scheduled.yml`
- [ ] Release v0.5.0

## v1.0 Portfolio

### #33 docs: final README, demo video and portfolio entry
`type:docs` `priority:must`
- [ ] README with demo GIF/video, live link, latest evaluation numbers, architecture image (architecture image, admin and evaluation sections done; links, numbers and GIF wait for the deployment)
- [x] Video script: `docs/demo-video.md`
- [ ] 60–90 s video: sourced answer → fallback → admin review → approve → answered; price change in admin → new answer

### #34 chore: release v1.0.0
`type:task` `priority:must`
- [ ] All Must issues closed; success criteria in `requirements.md` met; changelog, tag, GitHub release

## v1.1 Package (2026-12-04: a chatbot any website can add)

### #80 feat: all questions view and real data in the public admin
`type:feature` `area:admin` `priority:must` · FR-8, FR-23, FR-24, ADR-0011
- [x] `ADMIN_PUBLIC_READ` (default off): admin `GET` routes without a token; changes still need it; `GET /admin/access`
- [x] `GET /admin/questions` (outcome, guest, text filters; paged) and the **All questions** page with guest conversations
- [x] Signed-out admin reads the real API when public read is on, sample data otherwise

### #82 feat: clearer admin: start page, grouped menu, plain names
`type:feature` `area:admin` `priority:must` · FR-23
- [x] Start here at `/admin`; grouped menu with hints; "What it is / What to do here" on every page; To review, Approved answers

### #84 feat: prerender the public site to static HTML
`type:feature` `area:web` `priority:must` · FR-22
- [x] Home, about and trek pages prerendered with full text and titles; `app.html` shell for the rest; Vercel `cleanUrls`

### #86 feat: learn from the website: crawler with excluded paths
`type:feature` `area:ingest` `priority:must` · FR-26
- [x] Website page (address, excluded paths, crawl now, last crawl); crawler (sitemaps, links, robots.txt, noindex, main content); pages as `web-…` documents, gone pages retired
- [x] Private hosts refused unless allowed; page limit; nightly `/internal/crawl`

Next, each its own issue: script-tag widget with business settings in admin, FAQ (admin-picked verified answers on a public page and in the widget).
