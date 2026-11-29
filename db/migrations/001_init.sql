-- 001_init.sql: initial schema (docs/architecture.md section 3).
-- Never edit this file once applied anywhere; add 002_... instead (scripts/migrate.py checks).
-- Embedding columns are vector(768) and must equal EMBEDDING_DIM.

create extension if not exists vector;

-- Outcome values (docs/answer-pipeline.md section 3, step 6) are repeated in question_log,
-- question_groups.latest_outcome and eval_results.outcome; keep the three lists identical.

-- Documents and chunks -------------------------------------------------------------------------

create table documents (
  id             uuid primary key default gen_random_uuid(),
  slug           text not null,
  title          text not null,
  filename       text,
  mime           text,
  version        int  not null check (version >= 1),
  status         text not null default 'active'
                 check (status in ('active', 'superseded', 'retired')),
  effective_date date not null,
  valid_until    date,
  content_hash   text,
  uploaded_at    timestamptz not null default now(),
  unique (slug, version)
);

-- At most one active version per document (re-upload supersedes the old one).
create unique index documents_one_active_per_slug on documents (slug) where status = 'active';

create table chunks (
  id           bigserial primary key,
  document_id  uuid not null references documents (id) on delete cascade,
  chunk_index  int  not null check (chunk_index >= 0),
  page_from    int,
  page_to      int,
  heading_path text,
  text         text not null,
  embedding    vector(768) not null,
  tsv          tsvector generated always as
                 (to_tsvector('english', coalesce(heading_path, '') || ' ' || text)) stored,
  unique (document_id, chunk_index),
  check (page_to is null or page_from is null or page_to >= page_from)
);

create index chunks_embedding_hnsw on chunks using hnsw (embedding vector_cosine_ops);
create index chunks_tsv_gin on chunks using gin (tsv);

-- Question groups, verified answers, question log ----------------------------------------------

create table question_groups (
  id                  uuid primary key default gen_random_uuid(),
  canonical_question  text not null,
  embedding           vector(768) not null,
  ask_count           int  not null default 1 check (ask_count >= 1),
  first_asked         timestamptz not null default now(),
  last_asked          timestamptz not null default now(),
  latest_log_id       bigint,            -- FK added below (question_log is created later)
  latest_answer       text,
  latest_confidence   int check (latest_confidence between 0 and 100),
  latest_outcome      text check (latest_outcome in
                        ('answered', 'verified', 'clarified', 'fallback', 'error', 'rate_limited')),
  latest_answer_stale boolean not null default false,
  review_status       text not null
                      check (review_status in ('needs_review', 'approved', 'out_of_scope', 'no_action')),
  flags               text[] not null default '{}'
                      check (flags <@ array['thumbs_down', 'docs_missing']::text[]),
  admin_note          text,
  verified_answer_id  uuid,              -- FK added below (verified_answers references this table)
  topic               text
);

create index question_groups_review_queue on question_groups (review_status, ask_count desc);
create index question_groups_embedding_hnsw on question_groups using hnsw (embedding vector_cosine_ops);

create table verified_answers (
  id                   uuid primary key default gen_random_uuid(),
  group_id             uuid references question_groups (id) on delete set null,
  question             text not null,
  answer_template      text not null,    -- may contain {dataset.field:key} placeholders
  version              int  not null check (version >= 1),
  status               text not null default 'active'
                       check (status in ('active', 'superseded', 'retired')),
  -- Versions form a chain; each version can be superseded by at most one newer version.
  supersedes_id        uuid unique references verified_answers (id),
  embedding            vector(768) not null,
  related_document_ids uuid[] not null default '{}',
  review_by            date,
  needs_recheck        boolean not null default false,
  recheck_reason       text,
  approved_by          text,
  approved_at          timestamptz not null default now()
);

create index verified_answers_status on verified_answers (status);
create index verified_answers_embedding_hnsw on verified_answers using hnsw (embedding vector_cosine_ops);

alter table question_groups
  add constraint question_groups_verified_answer_fk
  foreign key (verified_answer_id) references verified_answers (id) on delete set null;

create table question_log (
  id               bigserial primary key,
  public_id        uuid not null unique default gen_random_uuid(),  -- only id exposed publicly
  group_id         uuid references question_groups (id) on delete set null,
  session_id       text,
  client_hash      text,             -- HMAC of client IP (answer-pipeline.md section 10)
  question_masked  text not null,
  outcome          text not null check (outcome in
                     ('answered', 'verified', 'clarified', 'fallback', 'error', 'rate_limited')),
  llm_confidence   int check (llm_confidence between 0 and 100),
  final_confidence int check (final_confidence between 0 and 100),
  checks           jsonb,
  draft_answer     text,
  answer_shown     text,
  sources          jsonb,
  live_facts_used  text[] not null default '{}',
  fallback_reason  text,
  model            text,
  latency_ms       int check (latency_ms >= 0),
  feedback         smallint check (feedback in (-1, 1)),   -- 1 = thumbs up, -1 = thumbs down
  created_at       timestamptz not null default now()
);

create index question_log_created_at on question_log (created_at);
create index question_log_session on question_log (session_id, created_at);
create index question_log_client on question_log (client_hash, created_at);
create index question_log_group on question_log (group_id);

-- Retention deletes old log rows; groups keep their counts and lose only the link.
alter table question_groups
  add constraint question_groups_latest_log_fk
  foreign key (latest_log_id) references question_log (id) on delete set null;

-- Live data (docs/live-data.md) ----------------------------------------------------------------

create table live_datasets (
  id               uuid primary key default gen_random_uuid(),
  -- Used in placeholders ({dataset.field:key}) and tool calls, so identifier-like.
  name             text not null unique check (name ~ '^[a-z][a-z0-9_]*$'),
  title            text not null,
  description      text,
  key_field        text not null,
  fields           jsonb not null check (jsonb_typeof(fields) = 'array'),
  source           text not null default 'manual' check (source in ('manual', 'sheet')),
  sheet_id         text,
  sheet_range      text,
  column_map       jsonb,
  last_synced_at   timestamptz,
  last_sync_status text check (last_sync_status in ('ok', 'partial', 'failed')),
  updated_at       timestamptz not null default now()
);

create table live_facts (
  id         bigserial primary key,
  dataset_id uuid not null references live_datasets (id) on delete cascade,
  key        text not null,
  "values"   jsonb not null check (jsonb_typeof("values") = 'object'),
  updated_at timestamptz not null default now(),
  updated_by text,
  unique (dataset_id, key)
);

create table live_fact_history (
  id         bigserial primary key,
  dataset_id uuid not null references live_datasets (id) on delete cascade,
  key        text not null,
  old_values jsonb,
  new_values jsonb,
  changed_by text,
  changed_at timestamptz not null default now()
);

create index live_fact_history_dataset on live_fact_history (dataset_id, changed_at desc);

create table sheet_sync_log (
  id          bigserial primary key,
  dataset_id  uuid not null references live_datasets (id) on delete cascade,
  started_at  timestamptz not null default now(),
  finished_at timestamptz,
  added       int,
  changed     int,
  removed     int,
  errors      jsonb,
  status      text check (status in ('ok', 'partial', 'failed'))   -- null while running
);

create index sheet_sync_log_dataset on sheet_sync_log (dataset_id, started_at desc);

-- Evaluation (docs/accuracy-reports.md) --------------------------------------------------------

create table eval_cases (
  id                 uuid primary key default gen_random_uuid(),
  question           text not null,
  category           text,
  expected_outcome   text not null check (expected_outcome in ('answer', 'fallback', 'clarify')),
  slug               text unique,      -- the case id from YAML
  must_include       text[] not null default '{}',
  must_include_any   text[] not null default '{}',
  must_not_include   text[] not null default '{}',
  live_checks        jsonb not null default '[]' check (jsonb_typeof(live_checks) = 'array'),
  origin             text not null default 'manual' check (origin in ('manual', 'verified_answer')),
  verified_answer_id uuid references verified_answers (id) on delete set null,
  active             boolean not null default true,
  created_at         timestamptz not null default now()
);

create table eval_runs (
  id              uuid primary key default gen_random_uuid(),
  started_at      timestamptz not null default now(),
  finished_at     timestamptz,
  model           text,
  embedding_model text,
  settings        jsonb,
  git_sha         text,
  totals          jsonb
);

create table eval_results (
  id               bigserial primary key,
  run_id           uuid not null references eval_runs (id) on delete cascade,
  case_id          uuid not null references eval_cases (id) on delete cascade,
  outcome          text check (outcome in
                     ('answered', 'verified', 'clarified', 'fallback', 'error', 'rate_limited')),
  llm_confidence   int check (llm_confidence between 0 and 100),
  final_confidence int check (final_confidence between 0 and 100),
  verdict          text not null check (verdict in ('correct', 'safe_fallback', 'wrong')),
  answer           text,
  notes            text,
  unique (run_id, case_id)
);

-- Settings (e.g. bot_enabled) ------------------------------------------------------------------

create table settings (
  key   text primary key,
  value jsonb not null
);
