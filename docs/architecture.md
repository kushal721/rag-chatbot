# Architecture

One FastAPI backend, one Postgres database (with pgvector and full-text search), one React app with a public chat and a private admin. The LLM writes answers and rates its confidence; code decides what the user sees.

## 1. Components

```
┌──────────── web/ (Vercel) ─────────────┐        ┌──────────────────── API (Render, FastAPI) ─────────────────────┐
│  Site + chat      Admin (/admin)       │        │ api/chat.py ──► pipeline/answer.py                              │
│  widget (/…)      review queue         │ ─────► │                   ├─ verified.py   (match + placeholders)       │
│  sources, 👍/👎    verified answers      │        │                   ├─ retrieval.py  (vector + full-text, RRF)    │
│  privacy notice   documents            │        │                   ├─ generate.py ──► llm.py ──► Groq / Gemini   │
│                   live data / sheets   │        │                   │        └─ livedata/tools.py                 │
│                   reports, insights    │        │                   ├─ safety.py     (SC-1..SC-3)                 │
└────────────────────────────────────────┘        │                   ├─ fallback.py                                │
                                                  │                   └─ logging.py    (log + groups)               │
┌─ GitHub Actions ───────────────────────┐        │ api/admin.py ──► review, verified, documents, livedata, reports │
│ every 15 min: /internal/sync-sheets    │ ─────► │ api/internal.py ─► sheets sync, retention cleanup, eval run     │
│ daily: /internal/cleanup, /crawl       │        │ ingest/ ──► embeddings.py ──► Gemini embeddings                  │
│ weekly / manual: evaluation            │        │ livedata/sheets.py ──► Google Sheets API                        │
└────────────────────────────────────────┘        │ repo/ ──────────────► Supabase Postgres (pgvector, tsvector)    │
                                                  └─────────────────────────────────────────────────────────────────┘
```

| Module | Responsibility |
|---|---|
| `pipeline/answer.py` | Orchestrates steps 0–7 of `answer-pipeline.md`; returns `PublicAnswer` + `InternalTrace` |
| `pipeline/verified.py` | Verified-answer search, placeholder parsing and filling, template validation (pure) |
| `pipeline/entities.py` | Entity extraction and the same/subset/conflict guard (pure, ADR-0008) |
| `pipeline/retrieval.py` | Hybrid search, reciprocal rank fusion, source IDs |
| `pipeline/generate.py` | Prompt assembly, LLM call, tool loop, JSON validation |
| `pipeline/safety.py` | SC-1..SC-3 as pure functions |
| `pipeline/fallback.py` | Fallback/clarification/limit messages, related-question suggestions |
| `pipeline/logging.py` | `question_log` insert, group matching and upsert |
| `ingest/*` | Parse → chunk → embed → store; versioning; flag linked verified answers |
| `ingest/html.py`, `ingest/crawl.py`, `ingest/website.py` | The website as a source (#86): page HTML → Markdown-like text (main content only), crawl by robots.txt / sitemaps / same-site links / excluded paths, each page stored as a `web-…` document through the same ingest; pages gone from the site retired. Settings and the last crawl's summary live in `settings` (`website`, `website_crawl`) |
| `livedata/*` | Data sets, rows, history, staleness, sheet sync, LLM tools |
| `reports/*` | Evaluation runner, live reports, insights queries |
| `repo/*` | All SQL |
| `pipeline/limits.py` | Daily question limits per session and per client (Kathmandu calendar day) |
| `privacy.py` | Masking emails/phones, client hashing (HMAC of IP), retention cleanup |
| `clock.py` | Injectable clock; logic never calls `datetime.now()` |

## 2. Chunking (ingest/chunk.py)

- Parse to text with page numbers (PDF) or headings (Markdown).
- Split by headings first; then by paragraphs up to ~350 tokens with ~50 tokens overlap.
- **Never split** a table, a list, or a heading from its first paragraph. Each chunk stores `heading_path` (e.g. "Annapurna Base Camp › Itinerary") and is embedded with that path prepended.
- Re-uploading a document with the same `slug` creates a new version: old chunks are deleted, old document row → `superseded`, linked verified answers → `needs_recheck` (reason `document_updated`).
- All of that happens in one transaction (`repo/documents.py`); concurrent uploads of the same slug are serialised. An upload identical to the active version (same file bytes, title, `effective_date` and `valid_until`) is skipped, so re-running ingestion costs no embedding calls and flags nothing.

## 3. Data model

Embedding columns use `vector(768)` (must equal `EMBEDDING_DIM`). Indexes: HNSW on embeddings (`vector_cosine_ops`), GIN on `chunks.tsv`.

```sql
documents (
  id uuid pk, slug text, title text, filename text, mime text,
  version int, status text check (status in ('active','superseded','retired')),
  effective_date date not null, valid_until date,
  content_hash text, uploaded_at timestamptz default now(),
  unique (slug, version)
)

chunks (
  id bigserial pk, document_id uuid references documents on delete cascade,
  chunk_index int, page_from int, page_to int, heading_path text,
  text text not null, embedding vector(768) not null,
  tsv tsvector generated always as (to_tsvector('english', coalesce(heading_path,'') || ' ' || text)) stored
)

verified_answers (
  id uuid pk, group_id uuid references question_groups,
  question text not null, answer_template text not null,     -- may contain {dataset.field:key}
  version int not null, status text check (status in ('active','superseded','retired')),
  supersedes_id uuid references verified_answers,
  embedding vector(768) not null,
  related_document_ids uuid[] default '{}',
  review_by date, needs_recheck boolean default false, recheck_reason text,
  approved_by text, approved_at timestamptz default now()
)

question_groups (
  id uuid pk, canonical_question text not null, embedding vector(768) not null,
  ask_count int not null default 1, first_asked timestamptz, last_asked timestamptz,
  latest_log_id bigint, latest_answer text, latest_confidence int, latest_outcome text,
  latest_answer_stale boolean default false,
  review_status text check (review_status in ('needs_review','approved','out_of_scope','no_action')),
  flags text[] default '{}',            -- 'thumbs_down', 'docs_missing'
  admin_note text, verified_answer_id uuid, topic text
)

question_log (
  id bigserial pk, public_id uuid unique default gen_random_uuid(),  -- the only id exposed publicly (feedback)
  group_id uuid references question_groups, session_id text,
  client_hash text,                     -- HMAC of client IP (answer-pipeline.md §10); raw IP never stored
  question_masked text not null, outcome text check (outcome in
    ('answered','verified','clarified','fallback','error','rate_limited')),
  llm_confidence int, final_confidence int, checks jsonb,
  draft_answer text, answer_shown text, sources jsonb, live_facts_used text[],
  fallback_reason text, model text, latency_ms int,
  feedback smallint,                    -- 1 = 👍, -1 = 👎
  created_at timestamptz default now()
)

live_datasets (
  id uuid pk, name text unique, title text, description text,
  key_field text not null, fields jsonb not null,      -- [{name, type: text|number|date|money|int, required, unit}]
  source text check (source in ('manual','sheet')) default 'manual',
  sheet_id text, sheet_range text, column_map jsonb,
  last_synced_at timestamptz, last_sync_status text, updated_at timestamptz
)

live_facts (
  id bigserial pk, dataset_id uuid references live_datasets on delete cascade,
  key text not null, "values" jsonb not null, updated_at timestamptz, updated_by text,
  unique (dataset_id, key)
)

live_fact_history (id bigserial pk, dataset_id uuid, key text, old_values jsonb, new_values jsonb,
  changed_by text, changed_at timestamptz default now())

sheet_sync_log (id bigserial pk, dataset_id uuid, started_at timestamptz, finished_at timestamptz,
  added int, changed int, removed int, errors jsonb, status text)

eval_cases (
  id uuid pk, question text not null, category text,
  expected_outcome text check (expected_outcome in ('answer','fallback','clarify')),
  slug text unique,                      -- the case id from YAML
  must_include text[] default '{}', must_include_any text[] default '{}', must_not_include text[] default '{}',
  live_checks jsonb default '[]',       -- [{dataset, key, field}] expected value read at run time
  origin text check (origin in ('manual','verified_answer')), verified_answer_id uuid,
  active boolean default true, created_at timestamptz default now()
)

eval_runs (id uuid pk, started_at timestamptz, finished_at timestamptz, model text,
  embedding_model text, settings jsonb, git_sha text, totals jsonb)

eval_results (id bigserial pk, run_id uuid references eval_runs, case_id uuid references eval_cases,
  outcome text, llm_confidence int, final_confidence int, verdict text check (verdict in
  ('correct','safe_fallback','wrong')), answer text, notes text)

settings (key text pk, value jsonb)     -- e.g. bot_enabled

review_actions (id bigserial pk, group_id uuid references question_groups on delete set null,
  action text check (action in ('approved','out_of_scope','docs_missing')),
  edited boolean,                       -- approvals only: the admin changed the draft
  created_at timestamptz)               -- append-only, written with the decision (002)
```

Integrity rules beyond the columns: at most one `active` document per `slug` (partial unique index); a verified answer can be superseded by at most one newer version (`supersedes_id` unique); deleting a `question_log` row (retention) clears `question_groups.latest_log_id` and keeps the group. Applied migrations are tracked in `schema_migrations (filename, checksum, applied_at)`.

Useful indexes: `question_groups (review_status, ask_count desc)`, `question_log (created_at)`, `question_log (session_id, created_at)`, `question_log (client_hash, created_at)`, HNSW on `question_groups.embedding` and `verified_answers.embedding`, `verified_answers (status)`, `review_actions (created_at)`.

## 4. Request flows

**Chat:** `POST /chat` → rate limits (session + client) → pipeline → `PublicAnswer` returned → background `logging.py`.
**Feedback:** `POST /feedback {log_id, value}` → updates `question_log.feedback`; 👎 → group flag `thumbs_down` + `needs_review`.
**Approve:** `POST /admin/groups/{group_id}/approve` → live literals converted to placeholders + template validated → new verified answer (embedding of canonical question), group `approved`, eval case created.
**Live value edit:** admin `PUT /admin/live/{dataset}/{key}` → `live_facts` update + history → mark stale groups whose latest log used that fact.
**Sheet sync:** cron → `/internal/sync-sheets` → for each `source='sheet'` dataset: read, validate, diff, apply, log.

## 5. Error handling

| Failure | Behaviour |
|---|---|
| LLM 429/5xx/timeout, or Groq `tool_use_failed` (the model called a tool that wasn't offered) | Retry once after 2 s; then, if `LLM_FALLBACK_PROVIDER` is set, the same call goes to the fallback provider (ADR-0009; also on any other LLM error); both fail → outcome `error`, fallback message |
| Invalid LLM JSON | Retry once → outcome `fallback` (`invalid_llm_output`) |
| Embedding API down | Outcome `error`, fallback message; ingestion job fails visibly in admin |
| DB down | 503 with fallback message from the API layer |
| Sheet sync errors | Bad rows skipped and listed; whole-sheet failure keeps last good data; status shown in admin |

## 6. Deployment

| Part | Where |
|---|---|
| API | Render free web service (sleeps when idle; ephemeral disk — uploads go straight to DB after parsing) |
| DB | Supabase free (pgvector enabled) |
| Web | Vercel (`web/`, `VITE_API_URL`) |
| CI + cron | GitHub Actions (`ci.yml`, `scheduled.yml`) |

Decisions and trade-offs: [ADRs](adr/).
