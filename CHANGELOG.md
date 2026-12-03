# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) · Versioning: [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- LLM client (`app/llm.py`): `chat(messages, tools, json=True)` for Groq (OpenAI-compatible) and Gemini with provider-neutral messages and tool calls, JSON mode (dropped on Groq when tools are present, which Groq rejects), Gemini thought signatures kept for tool round trips, per-request timeout (`LLM_TIMEOUT_SECONDS`), one retry after 2 s on 429/5xx/timeout/network errors, typed errors; `FakeLLM`; `scripts/check_llm.py` real-API smoke check (#11)
- Automatic LLM fallback (ADR-0009): optional `LLM_FALLBACK_PROVIDER` / `LLM_FALLBACK_MODEL`; when the primary fails, the same call goes to the fallback; `LLMResponse.model` records which provider answered (#11)
- Live data (`app/repo/live_data.py`, `app/livedata/service.py`): data sets with typed fields (`text`, `int`, `number`, `money`, `date`), one parser for every input path (currency symbols/codes, DD/MM/YYYY, thousands separators), row upsert/delete with `live_fact_history` in one transaction, unchanged writes skipped, staleness (`LIVE_DATA_STALE_DAYS`; sheet data sets count from the last sync) (#12)
- `scripts/seed_live_data.py data/seed [--test]` and `data/seed/live_datasets.yaml`: validates all rows first, creates the 4 demo data sets, safe to re-run (#12)
- LLM tools `list_live_datasets` and `get_live_facts` (`app/livedata/tools.py`): catalogue of data sets in the tool description, typed exact-match filters, `existing_values` when nothing matches, one `L#` source per returned row, max 20 rows (#12)

- Generation step (`app/pipeline/generate.py`): prompt loaded from `docs/prompts/answer-prompt.md`, sources block (`D#`, `V#`, placeholder `L#`), live-data tool loop up to `LLM_MAX_TOOL_ROUNDS`, output schema also offered as an `answer` tool, lenient JSON parsing with schema validation, one retry on invalid output, `live_facts_used` checked against the facts seen in the request (#13)
- Safety checks (`app/pipeline/safety.py`): SC-1 citations, SC-2 grounding of numbers, dates and quoted terms in the cited sources (clarifying questions against all sources), SC-3 money, percentages, seat counts and dates from live data in the request plus live-question detection with whole-word `live_field_triggers`; final confidence = min(LLM, failed caps); shared normaliser for amounts, dates and numbers (#14)
- Verified answers (`app/repo/verified.py`, `app/pipeline/verified.py`): versioned store (a new version supersedes, nothing overwritten, full history), search over active answers not past `review_by`; placeholders with formats (`usd`, `npr`, `percent`, `number`, `date`) and "(as of …)"; direct match vs up to 3 context answers whose filled values become `L#` sources; unresolved placeholders → `needs_recheck` (`missing_live_field`); `validate_template` rejects literal live values with suggested placeholders, and `auto_convert` replaces exact `live_facts_used` values (#15)
- Entity guard (`app/pipeline/entities.py`, ADR-0008): alias extraction on whole words, longest alias wins; `same` / `subset` / `conflict` (#15)
- `load_snapshot` (`app/livedata/service.py`) for filling placeholders; span-returning `live_literals` and `number_spans` in the safety normaliser (#15)
- Fallback, clarification, limit and error replies (`app/pipeline/fallback.py`) from the `business.json` templates with contact details filled in; up to 3 related questions: nearest verified answers ≥ `RELATED_MIN_SIMILARITY` (new setting, 0.60), else the most-asked approved groups, never the question just asked; a failed lookup only drops them. `question_groups` repo with `top_approved_questions` (#16)
- Answer pipeline (`app/pipeline/answer.py`): steps 0–6 in one call — limits, PII masking, embedding, verified direct match (placeholders filled, `needs_recheck` on missing live fields), hybrid retrieval with the LLM skipped when nothing is relevant, generation, SC-1..SC-3, and the confidence-gated reply; any provider or database error → outcome `error` with the error reply. Returns the public reply plus every field step 7 logs (`PipelineResult`), with documented `fallback_reason` values (#17)
- `POST /chat` and `GET /suggestions` (`app/api/chat.py`): response models list only the `docs/api.md` fields (tests assert no confidence, draft, checks or reasons leak); `MAX_QUESTION_CHARS` validation → `422`; `503` when chat isn't configured; suggestions = most-asked approved groups, then `starter_questions`. Embedder, LLM, clock and prompt are created at startup (#17)
- Logging and question groups (`app/pipeline/logging.py`, #18): `POST /chat` writes the `question_log` row in a background task (masked question, outcome, confidences, `checks` with the LLM's reason, draft always saved, sources, live facts used, `public_id` = the reply's `log_id`), then joins the first of the 5 nearest groups at `GROUP_SIMILARITY_THRESHOLD` whose canonical question passes the entity guard as `same`, or starts a new group. Review status rules are a pure function; the repo writes them compare-and-set so an admin decision is never overwritten. `question_log.insert`/`set_group` and `question_groups.nearest`/`create`/`record_ask`/`get` with Postgres + fake contract tests (#18)
- `POST /feedback` (#19): 👍/👎 on answers shown (`answer`, `verified`) in the last 24 h, last vote wins; 👎 sets the group to `needs_review` with flag `thumbs_down` whatever its status (SC-4); unknown, expired or not-shown answers get one `404`; booleans and floats rejected (`422`)
- Web app (`web/`, #20): the Yeti Ridge Treks website — home (treks, why us, plan your trek, contact), a page per trek (overview, key facts, day-by-day itinerary) and About, all read at build time from `data/sample-docs/` and `app/business.json`, so the site and the bot can't disagree; no prices or dates on the site (a test enforces it), buttons ask the chat instead. Chat widget in the bottom-right corner of every page (full screen on phones): starter questions from `GET /suggestions`, answers with sources (document/page/snippet, "Verified answer", live "as of"), 👍/👎 with one retry while the answer is still being logged, related questions on the fallback, privacy notice, conversation kept across pages and reloads; keyboard accessible (Escape closes, focus returns, `role="log"`). Scenery is inline SVG and fonts are system fonts: no third-party requests. React + Vite + TypeScript, small built-in router, Vitest + Testing Library tests; CI web job on Node 22 runs the tests
- Admin authentication (`app/auth.py`, `app/api/admin.py`, #21): `POST /admin/login` checks `ADMIN_PASSWORD` in constant time and returns a token signed with HMAC-SHA256 (`ADMIN_TOKEN_SECRET`, valid `ADMIN_TOKEN_HOURS`; standard library, no JWT dependency); `require_admin` guards every other `/admin/*` route (`401` + `WWW-Authenticate`, a test fails if a new admin route skips it); sliding-window login throttle per client (`ADMIN_LOGIN_MAX_ATTEMPTS` in `ADMIN_LOGIN_WINDOW_MINUTES` → `429` + `Retry-After`, cleared on success, memory released for expired clients); failures logged with the client hash only; `503` when admin isn't configured
- Admin web app (`web/src/admin/`, part of #27, ADR-0010): `/admin` is public and view-only when signed out, with fictional sample data (review items and verified answers written for the demo; live data and documents read from `data/seed/` and `data/sample-docs/`) and every edit control disabled; `/admin/login` signs in through `POST /admin/login` and enables editing (token in `sessionStorage`, dropped at expiry, back to the page you came from). Pages: review queue (unanswered by ask count, 👎, re-check), group detail (draft, confidence, model reason, safety checks, sources, masked recent questions; approve / out of scope / docs missing / clear 👎), verified answers (template, filled preview, version history, edit → new version, retire, re-checked), live data (data sets, rows with typed validation, sheet-linked sets read-only, change history), documents (version, dates, expired). Until #22–#26 connect the APIs, signed-in edits apply to the sample data in the tab. Website footer links to the demo
- Review queue API (#22, FR-10, FR-11): `GET /admin/review` (unanswered by ask count, 👎 newest first, verified answers to re-check incl. a passed `review_by`; 20 per page with a total), `GET /admin/groups/{id}` (latest draft, both confidences, the LLM's reason, check results, logged sources, live facts used, 20 most recent masked questions), approve (citations stripped; an unedited draft's live values converted to placeholders; `validate_template` issues → `422 literal_live_values` with suggestions; verified answer v1 with the group's embedding, group `approved` and an eval case with a live check per placeholder, in one transaction; `409` if already approved), out of scope, docs missing (stays in the queue with flag `docs_missing`). Actions clear the 👎 flag. `app/repo/review.py` with Postgres + fake contract tests; `app/pipeline/review.py`
- Admin web app: signed in, the review queue and group pages use the review API (pagination, the API's literal-value issues with one-click placeholder suggestions, session expiry signs out); the demo follows the same rules (docs missing stays in the queue, 👎 newest first)

### Changed
- Recommended Groq model is now `openai/gpt-oss-120b`: with the `answer` tool it passes the tool round trip, while `qwen/qwen3.8-27b` often garbles tool names; `scripts/check_llm.py` offers the `answer` tool like the pipeline (#13)

### Fixed
- Groq `tool_use_failed` (the model called a tool that wasn't offered) is retried once like a 5xx instead of failing at once (#13)
- Gemini tool schemas are translated to its OpenAPI subset (`["string", "null"]` → `nullable`, no `additionalProperties`) (#13)
- Gemini tool declarations omit `parameters` for tools without arguments (Gemini rejects an object schema with no properties) (#12)

## [0.2.0] - 2026-12-01

Milestone **v0.2 Knowledge**: documents are parsed, chunked, embedded and stored with versioning, and hybrid retrieval finds the right passages. Similarity thresholds are calibrated on real embeddings. No chat answers yet; the answer engine arrives in v0.3.

### Added
- Embeddings client (`app/embeddings.py`): Gemini `gemini-embedding-001` via `batchEmbedContents`, query/document task types, `EMBEDDING_DIM` output, L2-normalised vectors, batching, retries on 429/5xx/network errors honouring `Retry-After` or Google `retryDelay` with capped exponential backoff; `FakeEmbedder`; `scripts/check_embeddings.py` real-API smoke check (#5)
- Document parsing (`app/ingest/parse.py`): PDF text per page (encrypted, corrupted and scanned PDFs rejected with a reason), Markdown with validated front matter (`slug`, `title`, `effective_date`, `valid_until`), plain text; size limit, allowed types, content must match extension, UTF-8 only (#6)
- Heading-aware chunking (`app/ingest/chunk.py`): sections by heading (a chunk never spans two), paragraphs packed to ~350 tokens with ~50 tokens of sentence overlap, tables/lists/code blocks never split, heading kept with its first block, heading path per chunk and prepended for embedding, PDF page ranges (#7)
- Sample documents for Yeti Ridge Treks (13 fictional Markdown files: five treks, permits, packing, altitude safety, current and outdated booking policy, FAQ, about us, prompt-injection test page) with a test enforcing the folder rules: no prices, fees, dates, seat counts or discounts; valid front matter; itinerary lengths match live data (#8)
- Document ingestion with versioning (`app/ingest/index.py`, `app/repo/documents.py`): parse → chunk → embed → store in one transaction; same slug = next version, previous version `superseded` and its chunks deleted, active verified answers linked to an older version flagged `needs_recheck` (`document_updated`); an upload identical to the active version (same bytes and metadata) is skipped; `scripts/ingest.py <folder> [--test]` (#9)
- Hybrid retrieval (`app/pipeline/retrieval.py`, `app/repo/retrieval.py`): pgvector cosine and full-text candidates over active, unexpired documents, reciprocal rank fusion (k = 60), top K with `D#` source IDs and best chunk similarity; `scripts/similarity_report.py` and `data/seed/similarity_pairs.yaml` for threshold calibration (#10)

### Changed
- Similarity thresholds calibrated on `gemini-embedding-001` (`answer-pipeline.md` §2.1): `VERIFIED_DIRECT_THRESHOLD` 0.92 → 0.80, `VERIFIED_CONTEXT_THRESHOLD` 0.80 → 0.65, `GROUP_SIMILARITY_THRESHOLD` 0.90 → 0.75; `RETRIEVAL_MIN_SIMILARITY` stays 0.55 (#10)

## [0.1.0] - 2026-11-30

Milestone **v0.1 Foundation**: project skeleton, settings, database schema, business config, privacy masking and question limits. No chat answers yet; the answer engine arrives in v0.3.

### Added
- Project skeleton per `AGENTS.md` layout, typed settings for every `.env.example` variable (production start fails on missing secrets), `GET /health`, pinned dependencies (#1)
- Database schema `001_init.sql` (all tables, HNSW + GIN indexes, constraints), `scripts/migrate.py` with checksum-protected `schema_migrations`, async connection pool (Supabase pooler safe), repo pattern with `SettingsRepo` and `FakeRepo`; CI runs database tests against a Postgres + pgvector service (#2)
- Business config loader (`app/business.py`): validates `business.json` at startup incl. entity aliases (no alias on two entities), SC-3 triggers (no generic words), template placeholders and time zone (#3)
- Privacy masking (`privacy.mask()`: emails, Nepali and international phones; prices, dates and altitudes untouched), client hashing (HMAC of IP), daily question limits per session and per client counted from `question_log` in Kathmandu days, injectable clock (#4)
- Project documentation: requirements, answer pipeline, architecture and data model, live data, accuracy reports, API, setup, testing, runbook, answer prompt, ADRs 0001–0008
- ADR-0008 entity guard: verified answers are returned directly, and questions grouped, only when they name the same trek/permit/offer (`answer-pipeline.md` §9; `entities` in `business.json`)
- Per-client rate limit and admin login throttle design (`answer-pipeline.md` §10); threshold calibration procedure (§2.1)
- AI agent rules (`AGENTS.md`), contributing guide, issue and PR templates, CI, scheduled jobs and evaluation workflows
- Demo business config, live-data seed CSVs, sample-document plan, example evaluation cases

### Changed
- Verified-answer templates can't contain literal prices, fees, dates, seat counts, discounts or current live values; approve auto-converts them to placeholders, anything left → 422
- Placeholders in verified answers used as LLM context are filled first and each value becomes an `L#` source accepted by SC-3
- SC-3 live-question detection uses specific `live_field_triggers` phrases instead of generic `live_field_keywords` ("available", "date", "offer" removed)
- Evaluation runs only against `TEST_DATABASE_URL` (no fallback to production) with `--prepare` to migrate, wipe and reseed; one run at a time; workflow input no longer interpolated into the shell script
- Ruff enforces no `print()` (`T20`); CI `web` job detects `web/` in a step (job-level `hashFiles` is not supported) (#1)
- GitHub Actions updated to v7: `checkout`, `setup-python`, `setup-node`, `upload-artifact` (#36–#39)

[Unreleased]: https://github.com/kushal721/rag-chatbot/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/kushal721/rag-chatbot/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/kushal721/rag-chatbot/releases/tag/v0.1.0
