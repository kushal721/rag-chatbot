# API

Base URL: `https://<service>.onrender.com`. JSON unless noted. Public endpoints never return confidence, drafts, checks or internal IDs (NFR-6).

## Public

### `GET /health`
`200 {"status":"ok","version":"0.2.0"}`

### `GET /suggestions`
Starter questions for the chat UI: the most-asked approved groups first, then `starter_questions` from `business.json`, without duplicates, at most 4. If the database is unavailable, only the configured list is returned.
`200 {"questions": ["How long is the Annapurna Base Camp trek?", "What permits do I need?", "What's your refund policy?"]}`

### `POST /chat`
```json
// request
{ "session_id": "6f1c…(uuid)", "message": "How much is the ABC trek?" }
```
```json
// 200 response
{
  "log_id": "0b7e…(uuid)",
  "type": "answer",                       // answer | verified | clarification | fallback | limit | error
  "message": "The Annapurna Base Camp trek costs USD 950 for 10 days, including permits and a guide.",
  "sources": [
    { "kind": "live", "label": "Trek prices", "as_of": "2027-01-05" },
    { "kind": "document", "label": "Annapurna Base Camp Trek", "page": 1, "snippet": "The ABC trek is a 10-day…" }
  ],
  "related_questions": []                 // filled for fallback
}
```
- `type = verified` → sources contain `{ "kind": "verified", "label": "Verified answer" }`
- `type = fallback` → `message` is the fallback text, `related_questions` up to 3, `sources` empty
- Validation: `session_id` UUID, `message` 1–500 chars → else `422`
- Rate limit (per session or per client, `answer-pipeline.md` §10) → `200` with `type = "limit"` (so the UI can show it nicely)
- `type = error` → a provider or database error during the answer; `message` is the error text from `business.json`
- `503` when the server has no database, embedding key or LLM key configured (development only; production refuses to start without them)
- CORS: `ALLOWED_ORIGINS` only

### `POST /feedback`
`{ "log_id": "0b7e…", "value": 1 }` (`1` = 👍, `-1` = 👎) → `200 {"ok": true}`. Only for answers shown in the last 24 h; one vote per log id (last wins).
- "Shown" means `type` `answer` or `verified`; fallbacks, clarifications, limit and error replies can't be rated.
- Unknown, older than 24 h or not a shown answer → `404` (the same reply for all three). `value` other than the integers `1` / `-1` → `422`. Database unavailable → `503`.
- 👎 puts the answer's group in the review queue (`answer-pipeline.md` SC-4). Changing the vote to 👍 later keeps the flag; the reviewer clears it.

## Admin — `Authorization: Bearer <admin token>`

Review actions clear the group's `thumbs_down` flag (a reviewer has looked at it); approving also clears `docs_missing`. Admin routes that need the database answer `503` without one.

Every admin route except login and access answers `401` with `WWW-Authenticate: Bearer` when the token is missing, invalid or expired, and `503` when admin isn't configured. With `ADMIN_PUBLIC_READ=true` (ADR-0011), `GET` routes answer without a token (read-only public admin); every other method still needs it. The token is HMAC-signed with `ADMIN_TOKEN_SECRET` (rotate it to sign everyone out). Failed logins are counted per client in memory (one instance; a restart clears them) and logged with the client hash only, never the IP or the password tried.

| Method & path | Purpose |
|---|---|
| `POST /admin/login` `{password}` | → `{token}` (signed, `ADMIN_TOKEN_HOURS` validity); `401` wrong password; `429` + `Retry-After` (seconds) after `ADMIN_LOGIN_MAX_ATTEMPTS` failures in `ADMIN_LOGIN_WINDOW_MINUTES`, even with the right password; `503` when `ADMIN_PASSWORD` / `ADMIN_TOKEN_SECRET` aren't set |
| `GET /admin/access` | No token needed → `{public_read}`: whether admin `GET` routes are open (ADR-0011) |
| `GET /admin/questions?outcome=&guest=&q=&page=1` | Every logged question, newest first, 20 per page: `{page, page_size, total, items}`; each item `{id, asked_at, guest, question, outcome, llm_confidence, confidence, answer, draft, fallback_reason, group_id, feedback}`. `id` is the chat reply's `log_id`; `guest` is the chat's session id; `question` is masked; `answer` is what the visitor saw, `draft` what was saved (also for fallbacks). Filters: `outcome` (one of the logged outcomes), `guest` (exact), `q` (case-insensitive text in the question; blank ignored). Never includes the client hash |
| `GET /admin/review?list=unanswered\|thumbs_down\|recheck&page=1` | Review queue, 20 per page: `{list, page, page_size, total, items}`. Unanswered: `ask_count` desc, then `last_asked` desc; thumbs down: newest first; recheck: active verified answers with `needs_recheck` or `review_by` passed (`{verified_answer_id, question, version, group_id, reason, review_by}`) |
| `GET /admin/groups/{id}` | Group detail: canonical question, ask count, status, flags, note, `latest` (answer = draft or shown, `llm_confidence`, final `confidence`, `reason`, `checks`, logged `sources`, `live_facts_used`, `fallback_reason`, `model`, `stale`), the 20 most recent questions in the group (masked); `404` unknown |
| `POST /admin/groups/{id}/approve` `{answer_template?, review_by?}` | Approve the draft (citation markers removed) or the edited text → `{verified_answer_id, version: 1, answer_template, converted: [{literal, placeholder}]}`; verified answer v1 (embedding of the canonical question), group `approved`, eval case (`verified`, `answer`, a live check per placeholder). Live values in an unedited draft are converted to placeholders automatically; any literal price/fee/date/seat/discount left, or a placeholder that doesn't resolve → `422` (see below). No draft and no text → `422`; already has an active verified answer → `409` |
| `POST /admin/groups/{id}/out-of-scope` `{note?}` | Mark out of scope → the group detail |
| `POST /admin/groups/{id}/docs-missing` `{note}` | Mark docs missing info: stays `needs_review`, flag `docs_missing`, note (required) → the group detail |
| `PATCH /admin/groups/{id}` `{canonical_question?, topic?}` | Edit canonical text / topic → the group (as `GET`). Fields left out are kept. The question is masked and re-embedded so new questions group by it (`503` without embeddings or when embedding fails; empty → `422`, max 500 chars). The topic is trimmed and lower-cased; empty or null clears it (max 40 chars). `404` if unknown |
| `GET /admin/verified?status=active\|superseded\|retired\|all&page=1` | Verified answer versions, 20 per page, needing re-check first, then newest: `{status, page, page_size, total, items}`; each item `{id, question, answer_template, version, status, group_id, review_by, needs_recheck, recheck_reason, approved_by, approved_at}` |
| `GET /admin/verified/{id}/history` | `{current, versions, preview}`: every version of the chain `id` belongs to (oldest first), the newest one, and `preview` = `{text, unresolved}`, the newest template filled from current live data as a visitor sees it; `404` unknown |
| `PUT /admin/verified/{id}` `{answer_template, question?, review_by?}` | New version of the active answer (old → `superseded`, never changed) → the history of the new version (new `id`). The template is validated like approval but without automatic conversion → `422` (below). Omitted `review_by` keeps the date, `null` clears it. A changed question is re-embedded (`503` without embeddings); an unchanged one keeps its embedding. The group and the eval case (question, live checks) move to the new version; the re-check flag starts clear. `409` if `id` isn't the active version |
| `POST /admin/verified/{id}/retire` | Retire the active version → history. Its group goes back to `needs_review` if it was `approved`; its eval case is deactivated. `409` if not active |
| `POST /admin/verified/{id}/rechecked` `{review_by?}` | Clear `needs_recheck` on the active version (no new version) → history. Omitted `review_by` keeps a future date and drops a passed one; a given value (or `null`) is set. `422 {"error": "unresolved_placeholders", "items": [...]}` if a placeholder can't be filled (edit the answer instead); `409` if not active |
| `GET /admin/website` | `{address, excluded, max_pages, last_crawl}`: the site the bot reads, the paths it must skip, `CRAWL_MAX_PAGES`, and the last crawl's summary or `null` (#86) |
| `PUT /admin/website` `{address, excluded}` | Save them → as `GET`. `address` is normalised (`site.example` → `https://site.example/`), `null` or blank clears it; only http(s), no user/password → `422` with the reason. `excluded`: paths, one per item (max 100): trimmed, `/` added, blanks and duplicates dropped; `/finance` also covers `/finance/…`, `*` matches anything |
| `POST /admin/website/crawl` | Read the site now (synchronous; at most `CRAWL_MAX_PAGES` pages) → the summary `{address, excluded, started_at, finished_at, pages: [{url, slug, title, outcome: created\|updated\|unchanged}], skipped: [{url, reason}], retired: [slug], limit_reached, error}`, also saved for `GET`. Starts at the address and the sitemaps (`/sitemap.xml` and those in `robots.txt`), follows same-host links (no query strings), obeys `robots.txt` (user agent `rag-chatbot-crawler`), skips `noindex`, excluded, non-HTML, oversized (`MAX_UPLOAD_MB`) and text-less pages. Each page is a document with slug `web-<path>` (new version only when its text changed); after a complete crawl (no limit reached, no error) active `web-…` documents not seen are retired. A failure part-way keeps the pages stored so far and sets `error`. `422` no address or the host is refused (private/loopback unless `CRAWL_ALLOW_PRIVATE_HOSTS=true`, or unknown); `409` a crawl is running; `503` without embeddings |
| `GET /admin/documents` | `{items}`: the newest version of every slug (active or retired), by title: `id`, `slug`, `title`, `filename`, `version`, `status`, `effective_date`, `valid_until`, `expired` (past `valid_until`: kept, not searched), `uploaded_at`, `chunks` |
| `POST /admin/documents` (multipart: `file`, `slug?`, `title?`, `effective_date?`, `valid_until?`) | Upload a new document or a new version of a slug (ingestion: parse → chunk → embed → store). PDF/MD/TXT, max `MAX_UPLOAD_MB`. Form fields win over Markdown front matter; with all fields blank the front matter is used, and without it `slug`, `title`, `effective_date` are required. Returns `{outcome: created\|updated\|unchanged, version, chunks, rechecked, document}`; identical content → `unchanged`, nothing re-indexed; a new version flags linked verified answers (`document_updated`). `422` bad file or fields, `503` embeddings unavailable (nothing stored) |
| `POST /admin/documents/{id}/retire` | Retire an active version: status `retired`, chunks deleted (no longer searched), linked active verified answers flagged `needs_recheck` (`document_retired`). Returns `{rechecked, document}`; `404` unknown, `409` not active. Uploading the slug again starts a new version |
| `GET /admin/live` | `{items}` by name: `name`, `title`, `description`, `key_field`, `fields` (`name`, `type`, `required`, `unit`), `source`, `rows`, `updated_at` (last row change), `data_as_of` (or last successful sync), `stale` (older than `LIVE_DATA_STALE_DAYS`), `last_synced_at`, `last_sync_status` |
| `POST /admin/live` `{name, title, description?, key_field?, fields}` | Create a manual data set → `201` with the data set. Names and field names are lowercase identifiers; field types `text`, `int`, `number`, `money`, `date`. Invalid → `422`; name taken → `409` |
| `GET /admin/live/{dataset}/rows` | `{dataset, items}`: rows by key with `values`, `updated_at`, `updated_by` |
| `PUT /admin/live/{dataset}/rows/{key}` `{values}` | Add or replace the row (values as text or numbers, parsed by field type as in `live-data.md` §2; blank optional fields left out) → `{change: added\|changed\|unchanged, row}`. Invalid → `422 {detail, column}`; `409` if linked to a sheet |
| `DELETE /admin/live/{dataset}/rows/{key}` | Delete the row → `204`; `404` no such row; `409` if linked to a sheet |
| `GET /admin/live/{dataset}/history?limit=100` | `{items}` newest first: `key`, `old_values` (null = added), `new_values` (null = deleted), `changed_by`, `changed_at` |
| `POST /admin/live/{dataset}/import?dry_run=true` (multipart `file`, CSV UTF-8) | Validates the whole file (first row = column names: the key field and fields, any order) → `{dry_run, applied, counts: {added, changed, unchanged}, rows: [{line, key, change, values}], problems: [{line, column, message}]}`. Without `dry_run` it applies only when there are no problems (otherwise `422` with the same body, nothing written); rows not in the file are kept. `changed_by = 'csv_import'`. `409` if linked to a sheet |
| `GET /admin/live/{dataset}/export` | `text/csv` attachment in the columns import expects (an export imports unchanged) |
| `POST /admin/live/{dataset}/sheet?dry_run=true` `{sheet_url, sheet_range, column_map?}` | Test sync, nothing written → `{header, column_map, counts: {added, changed, unchanged, removed}, problems: [{row, column, message}], error}`. `column_map` is sheet column → data set column; omitted, sheet columns named like the data set's are used. `error` (with zero counts) when the sheet was read but the map doesn't cover the key and required fields or names a missing column. Bad link or range, or a sheet that can't be read → `422` |
| `POST /admin/live/{dataset}/sheet` (same body) | Link and run the first sync → `{dataset, sync}`; refused with `422` for anything the test sync would refuse or flag in `error`. `GET /admin/live` lists `service_account_email`, the address to share sheets with |
| `POST /admin/live/{dataset}/sheet/sync` | Sync now → `{status: ok\|partial\|failed, added, changed, unchanged, removed, problems}`; `409` if not linked |
| `DELETE /admin/live/{dataset}/sheet` | Unlink → the data set, `source = manual`, rows kept and editable; `409` if not linked |
| `GET /admin/live/{dataset}/sync-log?limit=20` | `{items}` newest first: `id`, `started_at`, `finished_at`, `status` (null while running), `added`, `changed`, `removed`, `errors` (`{row, column, message}`; `row` null for a failed read) |
| `GET /admin/reports/live?from=2027-01-01&to=2027-01-31` or `?last_n=500` | Live report (`accuracy-reports.md` §2). `from`/`to` are whole days in the business time zone, both or neither (default: the last 30 days), at most 366 days; `last_n` 1–10,000, not with `from`/`to`; otherwise `422`. JSON `{generated_at, timezone, period, volume, outcomes, confidence, feedback, review, top_asked, top_unanswered, freshness, latency}`; rates are fractions (null when there is nothing to divide by). `&format=md\|csv` returns a `text/markdown` or `text/csv` attachment (CSV rows: `section,metric,value`) |
| `GET /admin/reports/eval?page=1` | Evaluation runs published from the test database (`eval_runner --publish`), newest first, 20 per page → `{page, page_size, total, items}`; each item: `id`, `started_at`, `finished_at`, `model`, `embedding_model`, `git_sha` and the headline totals (`cases`, `correct`, `safe_fallback`, `wrong`, their rates, `answer_rate`, `calibration_final`, `calibration_llm`, `checks_saved`; null while unfinished) |
| `GET /admin/reports/eval/{run_id}` | `{run, settings, totals, previous, changes, results}`: the summary, the thresholds/models/clock used, every total incl. `by_category`, the previous run's summary and `changes` vs it (`{key, label, current, previous, delta}`, rates in percentage points), and one result per case (`case`, `question`, `category`, `expected_outcome`, `outcome`, `verdict`, both confidences, `answer`, `notes`), wrong first; `404` if unknown |
| `GET /admin/insights?days=30` | `days` 1–365 (default 30) → `{generated_at, timezone, days, start, end, log_retention_days, top_all_time, top_recent, unmet_demand, topics, weeks, busiest_hours}` (`accuracy-reports.md` §3): top questions with `recent`, `previous` and `trend` (`new\|up\|down\|same`), unmet demand (`kind` `out_of_scope\|docs_missing`, `note`), questions per topic (`topic` null = none), weeks from Monday with `fallback_rate` and questions per topic, 24 hourly counts |
| `GET /admin/settings` | `{bot_enabled, config}`: `bot_enabled` (unset = on); `config` read-only server settings (LLM provider and model, embedding model, daily question limits, `LIVE_DATA_STALE_DAYS`, `LOG_RETENTION_DAYS`, `MAX_UPLOAD_MB`; never secrets) |
| `PUT /admin/settings` `{bot_enabled}` | Switch the bot off or on → the settings. Off, `POST /chat` answers every question with the fallback and contact line (`docs/answer-pipeline.md` §3, `bot_disabled`) |

Template validation error (`answer-pipeline.md` §6):

```json
// 422
{ "error": "literal_live_values",
  "items": [ { "text": "USD 950", "start": 34, "end": 41, "kind": "money",
               "suggestion": "{trek_prices.price_usd:abc|usd}",
               "message": "money written out; live values must be placeholders" } ] }
```

## Internal — `Authorization: Bearer <CRON_SECRET>`

| Path | Called by | Does |
|---|---|---|
| `POST /internal/sync-sheets` | `scheduled.yml` every 15 min | Sync all sheet-linked data sets → `{datasets: [{name, status, added, changed, removed, skipped}], ok, partial, failed}`; one data set failing doesn't stop the others. `Authorization: Bearer CRON_SECRET` (`401` otherwise; `503` when CRON_SECRET isn't set) |
| `POST /internal/cleanup` | `scheduled.yml` daily | Delete `question_log` rows older than `LOG_RETENTION_DAYS` (groups keep counts and canonical text; their latest answer link is cleared); flag active verified answers whose `review_by` is before today (business time zone) with `needs_recheck`, reason `review_date_passed` (answers already flagged keep their reason) → `{cutoff, deleted_logs, flagged_verified}`. Safe to run again. Same auth as above |
| `POST /internal/crawl` | `scheduled.yml` daily | Re-read the website like `POST /admin/website/crawl` → its summary, or `{skipped: "no website set"}`. Same auth as above |

The evaluation runs as a script (`python -m app.reports.eval_runner`) in GitHub Actions or locally, not via HTTP (it takes minutes); `--publish` makes its runs visible to the endpoints above.
