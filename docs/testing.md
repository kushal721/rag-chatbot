# Testing

Three layers: unit tests for pure logic, integration tests for routes and the full pipeline with fakes, and the **evaluation** with real models (see `accuracy-reports.md`).

```
ruff check . && ruff format --check . && mypy app && pytest -q --cov=app --cov-report=term-missing
```

CI runs unit + integration tests. The evaluation uses real API keys and runs from `eval.yml` (weekly / manual) or locally.

## 1. Test doubles (`tests/fakes.py`)

| Fake | Behaviour |
|---|---|
| `FakeEmbedder` | Deterministic vectors (e.g. hashed bag-of-words, normalised) so similar texts are similar and tests are repeatable |
| `FakeLLM` | Returns scripted JSON responses / tool calls per test |
| `FakeRepo` | In-memory implementation of every repo protocol |
| `FixedClock` | `2027-01-09T10:00+05:45` |
| `FakeSheets` | Returns scripted sheet rows / errors |

## 2. Unit tests — must cover

**Safety checks (`pipeline/safety.py`, ≥ 90 %)**
- SC-1: confidence 100 with no citations → capped 90; citing an ID not in context → capped; confidence < 100 untouched
- SC-2: number in answer missing from sources → capped 80; normalisation ("USD 950"/"$950", "10 days"/"10-day", "4,130 m"/"4130m"); clarifying question introducing a number → fails
- SC-3: price in answer not from a live tool result → capped 70; price matching a tool result passes; price from a filled placeholder in a context verified answer passes; live-value question with no live data used → fails; price only in a document passage → fails
- SC-3 triggers: "How much is the ABC trek?", "seats left on 6 March?", "kati ho?" trigger; "Is wifi available?", "Do you offer vegetarian food?", "How much water should I carry?", "best dates to trek?" don't
- Final confidence = min of LLM confidence and caps; checks never raise

**Verified answers (`pipeline/verified.py`, ≥ 90 %)**
- Placeholder parsing/filling incl. format suffix; unknown dataset/field/key → unresolved; "as of" date appended
- Direct threshold boundary (0.799 vs 0.80); retired/superseded/expired answers ignored
- New version supersedes the old; history intact
- Context verified answers: placeholders filled before the LLM, each value added as an `L#` source; unresolved → excluded + `needs_recheck`
- `validate_template`: rejects money, percent, dates, seat counts and current live values ("10 days" when `days:abc` = 10); allows altitudes/distances; unknown placeholder rejected; approve auto-converts exact `live_facts_used` values and reports what's left

**Entity guard (`pipeline/entities.py`, ≥ 90 %)**
- Alias extraction, case-insensitive, whole words, longest alias wins ("langtang national park" → `langtang_np`)
- `same` / `subset` / `conflict` table from `answer-pipeline.md` §9, including both-empty and multi-entity cases
- A verified ABC price answer at similarity 0.97 is not returned for an EBC question (`conflict`); a generic insurance answer is a context source, not direct, for "insurance for ABC?" (`subset`)

**Chunking (`ingest/chunk.py`, ≥ 90 %)**
- Splits by headings; never splits a table or list; overlap; heading path stored; page numbers for PDFs

**Grouping and logging**
- Similarity ≥ 0.75 joins group and increments `ask_count`, updates latest answer/confidence/outcome; < 0.75 creates group
- Similarity ≥ 0.75 but entity `conflict` or `subset` ("ABC price?" vs "EBC price?") creates a new group; second-nearest group with `same` is joined
- Below-100 → `needs_review` unless `out_of_scope`; approved groups stay approved
- Draft saved even when the fallback is shown; masked text stored

**Generation (`pipeline/generate.py`)**
- Prompt read from the doc markers, placeholders filled, JSON example braces untouched; sources block format for `D#` (page, page range, section), `V#`, placeholder `L#`
- Tool loop: tools offered up to `LLM_MAX_TOOL_ROUNDS`, then only `answer`; tool results become `L#`; parallel calls in one round; reply accepted as text or `answer` tool call
- JSON: lenient wrapping accepted, schema violations rejected; one retry, then `invalid_llm_output`; provider errors propagate
- `live_facts_used` keeps only facts seen in the request plus facts of cited `L#`

**Live data and sheets (`livedata/`, sheet validation ≥ 90 %)**
- Type validation per field type (money symbols/codes, DD/MM/YYYY dates, thousands separators; invalid values name the column); keys lowercase; unknown columns rejected
- Repo contract on fake and Postgres: add / change / unchanged (no history), delete, history newest first, data set `updated_at` bumped; staleness (manual vs sheet)
- Tools: `L#` per row, IDs stable within a request, filters by type, `existing_values` on no match, errors returned not raised, max 20 rows, schemas within Gemini's subset
- Seed: committed `data/seed` validates; re-run is a no-op; any invalid row → nothing written
- Sheets: bad rows skipped with row numbers; sheet unreadable → no changes, status failed
- Diff: add / change / remove; removals only on a successful read; history rows written
- Manual edits rejected (409) when linked; unlink keeps data
- Value change marks dependent groups stale

**Other:** privacy masking (emails, Nepali and international phone formats), client hashing (HMAC, raw IP never in log rows or log output), fallback message assembly with related questions, rate limiting (session limit, client limit across many session ids, `rate_limited` rows not counted, day boundary in Asia/Kathmandu), admin login throttle (6th failure → 429 + `Retry-After`), report maths (rates, calibration, per-category) on fixed data, eval grading table from `accuracy-reports.md`.

## 3. Integration tests

FastAPI test client with fakes, plus database tests against Postgres + pgvector at `TEST_DATABASE_URL`:

- **CI** starts a throwaway `pgvector/pgvector:pg17` service container and sets `TEST_DATABASE_URL`, so database tests run on every PR without secrets.
- **Locally** database tests are skipped unless `TEST_DATABASE_URL` is set (e.g. to a disposable hosted Postgres). No local database is required.
- Each database test runs in its own freshly migrated schema (`tests/integration/conftest.py`), dropped afterwards.
- Don't point the suite at Supabase's pooler. Each per-test schema is a separate connection setting, so Supavisor keeps a separate pool for each and the free tier (60 connections) runs out of slots after a few dozen tests. The Supabase `TEST_DATABASE_URL` in `.env` is for evaluation and calibration data; integration tests read `TEST_DATABASE_URL` only from the environment, never from `.env`, so a plain `pytest` never touches it.
- Repo contract tests run the same cases against the `FakeRepo` area and the Postgres implementation, so the fake can't drift from real behaviour.

- `/chat` happy path → `answer` with sources; response contains **no** confidence/draft fields
- Verified direct match → `verified`; placeholder renders current live value
- No relevant context → `fallback` without calling the LLM
- LLM says 100 but SC-3 fails → user gets fallback; log has draft + checks; group `needs_review`
- Invalid JSON twice → fallback; provider error → `error` outcome + fallback text
- `/feedback` 👎 → group flagged
- Admin: login, review list order by ask count, approve → next same question answered directly, eval case created
- Document re-upload → old chunks gone, linked verified answers `needs_recheck`
- Live data CRUD + CSV import dry-run + sheet link/sync/unlink with `FakeSheets`
- Internal endpoints reject missing/wrong `CRON_SECRET`
- Many session ids from one client → `limit` after `MAX_QUESTIONS_PER_IP_PER_DAY`
- Approve with a literal price left in the edited text → `422` with suggestion; nothing saved
- Eval runner refuses to start without `TEST_DATABASE_URL` or when it equals a set `DATABASE_URL`; works with `DATABASE_URL` unset

## 4. Evaluation

See `accuracy-reports.md` ("Running it"). It needs `TEST_DATABASE_URL` (a separate Supabase project), `GEMINI_API_KEY` and the LLM key; it calls the real APIs, so it never runs in CI. Run locally:

```bash
python -m app.reports.eval_runner --prepare --cases data/seed/eval_cases.yaml --report reports/
python -m app.reports.eval_runner --filter docs_fact   # a subset, without reseeding
```

CI covers the runner with fakes (`tests/unit/test_eval_runner.py`, `test_grading.py`) and the evaluation tables with the Postgres contract tests.

## 5. Test data rules

Fictional business only. No real names, phones or emails beyond obviously fake ones (`+9779800000000`, `@example`). Fixed clock — never call `datetime.now()` in logic.
