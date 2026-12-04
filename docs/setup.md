# Setup

From zero to a running deployment, about 1–2 hours the first time. Keep every key in `.env` locally and in Render / GitHub secrets — never in the repo.

## 1. Local tools

Python 3.12, Node 20+, Git, Antigravity / VS Code.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

## 2. AI keys

- **Gemini** (embeddings, and optional LLM): aistudio.google.com → *Get API key* → `GEMINI_API_KEY`. Embedding model `gemini-embedding-001` with output dimension `EMBEDDING_DIM=768`. Check it works with `python scripts/check_embeddings.py`: it prints the dimension and the similarity of a paraphrase vs an unrelated question.
- **Groq** (default LLM): console.groq.com → *API Keys* → `GROQ_API_KEY`; choose a model that supports JSON output and tool calling → `LLM_MODEL` (tested with the answer pipeline, 2026-12-02: `openai/gpt-oss-120b` recommended; `qwen/qwen3.8-27b` often garbles tool names, which Groq rejects). Free tier: 8,000 tokens per minute and 1,000 requests per day per model. One question uses about 2.6k tokens per LLM call and 2–3 calls with live data, so expect one or two questions per minute; beyond that the fallback provider answers.
- **Fallback LLM** (optional, recommended): `LLM_FALLBACK_PROVIDER=gemini` and `LLM_FALLBACK_MODEL` (e.g. `gemini-3.8-flash`). If the main provider fails, the same request goes to the fallback (ADR-0009). Check both with `python scripts/check_llm.py`: a JSON answer and a tool-call round trip per provider.
- Free tiers are rate-limited and change over time; over the limit returns HTTP 429, not a bill. Free-tier data may be used by providers — demo data must be fictional.

## 3. Supabase (Postgres + pgvector)

1. supabase.com → New project (region near your Render region).
2. *Database → Extensions* → enable **vector** (`create extension if not exists vector;` is also in `001_init.sql`).
3. *Project settings → Database → Connection string* → **pooler** URI → `DATABASE_URL`.
4. `python scripts/migrate.py` — applies `db/migrations/*.sql` in order in one transaction, tracked in `schema_migrations` with a checksum per file. It refuses to run if an applied migration file was edited (add a new numbered file instead). `--test` targets `TEST_DATABASE_URL`.
5. Free projects pause after about a week of inactivity — see the runbook.

## 4. Load demo data

```bash
python scripts/ingest.py data/sample-docs          # parse, chunk, embed, store documents (--test: TEST_DATABASE_URL)
python scripts/seed_live_data.py data/seed         # create live data sets + rows from CSVs (--test: TEST_DATABASE_URL; safe to re-run)
python scripts/seed_eval.py data/seed              # check the evaluation seed, upsert eval cases (--test: TEST_DATABASE_URL; --check: no database)
```

## 5. Google Sheets (optional live-data source)

1. console.cloud.google.com → new project → *APIs & Services → Enable* **Google Sheets API**.
2. *Credentials → Create credentials → Service account* → *Keys → Add key → JSON*.
3. Put the JSON on one line in `GOOGLE_SERVICE_ACCOUNT_JSON` (or base64 in `_B64`).
4. To link a sheet: share it with the service account's email (**Viewer**; Admin → Live data → a data set shows the address), then link it there: paste the link and range, run the test sync, map columns if needed, and confirm.
5. Without a service account only "Publish to web" CSV links work; anyone with such a link can read the sheet, so prefer the service account.

## 6. Security settings

| Variable | Value |
|---|---|
| `ADMIN_PASSWORD` | strong password |
| `ADMIN_TOKEN_SECRET`, `CRON_SECRET`, `CLIENT_HASH_SECRET` | random: `python -c "import secrets;print(secrets.token_urlsafe(32))"` |
| `ALLOWED_ORIGINS` | `http://localhost:5173,https://<web>.vercel.app` |
| `CRAWL_MAX_PAGES`, `CRAWL_ALLOW_PRIVATE_HOSTS` | Website crawler: pages per crawl (default 100); `true` only locally, to crawl `http://localhost:…` (never on Render) |
| `ADMIN_PUBLIC_READ` | `true` for the public portfolio demo (anyone can read the admin, ADR-0011); keep `false` for a real business |

## 7. Run locally

```bash
uvicorn app.main:app --reload          # API on :8000, docs at /docs
cd web && npm install && npm run dev   # site + chat widget on :5173, admin on :5173/admin (Node 22.12+)
```

## 8. Deploy

**API → Render:** New Web Service from the repo · Build `pip install -r requirements.txt` · Start `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'` · Free instance · add all env vars · check `/health`. Free instances sleep after 15 minutes idle; the first request after that is slow. `--proxy-headers` makes the real client IP available for the per-client rate limit. Trusting every forwarder (`'*'`) is safe on Render because the service can only be reached through Render's proxy; don't copy that flag to a host that is reachable directly.

**Web → Vercel:** New project · root `web` · keep *Include files outside the root directory in the Build Step* on (the site reads `data/sample-docs/` and `app/business.json` at build time) · env `VITE_API_URL=https://<service>.onrender.com` · add the Vercel URL to `ALLOWED_ORIGINS`. `npm run build` prerenders every public page to static HTML (`dist/index.html`, `about.html`, `treks/<slug>.html`) so crawlers and link previews read the text without JavaScript; `web/vercel.json` serves them with clean URLs and sends every other path (`/admin`, unknown pages) to the empty shell `app.html`. Redeploy after changing a sample document or `business.json`.

## 9. GitHub

- *Settings → Secrets → Actions:* `API_URL`, `CRON_SECRET` (scheduled jobs); `TEST_DATABASE_URL`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `LLM_MODEL` (evaluation workflow). `TEST_DATABASE_URL` must be a **separate** Postgres with pgvector (e.g. a second free Supabase project). The evaluation wipes and reseeds it, and the workflow fails if it isn't set. Never point it at production. Optional `DATABASE_URL` (the production one): the workflow then publishes each finished run there so Admin can show it (`--publish`, one insert per run; nothing else is read or changed).
- *Settings → Branches:* protect `main` — require PR + status check **CI / checks**.

## Checklist

- [ ] `/health` ok on Render
- [ ] A docs question gets an answer with a source; an unrelated question gets the fallback
- [ ] Changing a price in Admin → Live data changes the bot's answer
- [ ] Review queue shows unanswered groups; approving one makes the next identical question answer directly
- [ ] `scheduled.yml` sync job and `eval.yml` evaluation run succeed from the Actions tab
