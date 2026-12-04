# Runbook

When something breaks. Start with Render logs (each question logs outcome, latency, model, fallback reason) and Admin → Reports.

| Symptom | Likely cause | Fix |
|---|---|---|
| Chat slow on first message | Render free instance waking up | Wait ~1 min; open `/health` before demos |
| Every answer is a fallback | Embeddings/LLM key invalid or quota hit; documents not ingested; thresholds too strict | Check logs for `error`/`no_relevant_context`; check provider console and run `scripts/check_llm.py` (both providers); re-run `scripts/ingest.py`; compare with last evaluation |
| `no_relevant_context` for questions that are in the docs | Document expired (`valid_until`), retired, or chunking split the answer | Admin → Documents; re-upload with correct dates; check chunk preview |
| Answers stopped mentioning prices | Live data set empty, renamed field, or SC-3 blocking | Admin → Live data; check placeholders flagged `missing_live_field` |
| Price in answers is old | Sheet sync failing (last good data kept) | Admin → Live data → sync log; re-share sheet with the service account; "Sync now" |
| Sheet sync `failed` | Sheet not shared, wrong range, API disabled | Share with service account (Viewer); fix range; enable Sheets API |
| Sheet sync `partial` | Some rows invalid | Sync log lists row numbers and reasons; fix in the sheet |
| DB connection errors | Supabase project paused (inactivity) or wrong URL | Supabase dashboard → restore; use the pooler URI |
| Embedding dimension error on insert | `EMBEDDING_DIM` ≠ `vector(768)` | Set `EMBEDDING_DIM=768` or write a migration for the new size and re-ingest |
| Wrong answer reported by a user | Confident-but-wrong case | Find it in Admin (👎 list); fix the document or approve a corrected verified answer; add an eval case; check whether a safety check should have caught it |
| Evaluation wrong-answer rate went up | Prompt/model/threshold change | Compare runs; revert the change or tighten; record in prompt history |
| Review queue empty but users complain | Bot switched off (its questions skip the queue) or rate limit too low | Admin → Settings: the bot switch and `MAX_QUESTIONS_PER_SESSION_PER_DAY` |
| Bot gave one trek's answer to a question about another | Alias missing in `entities` (`app/business.json`), so the entity guard couldn't tell them apart | Add the alias; add an eval case; check whether the group needs splitting (edit canonical question) |
| A plain question (e.g. "is wifi available?") always falls back with an SC-3 failure | A too-generic phrase in `live_field_triggers` | Remove or narrow the trigger; add a false-positive test |
| Approve fails with `422 literal_live_values` | Answer text contains a price/date/seat/discount | Use the suggested placeholder (`{dataset.field:key}`) |
| Users on a shared network (office, hostel) hit the limit | `MAX_QUESTIONS_PER_IP_PER_DAY` too low for a shared IP | Raise it; the session limit still applies |
| Admin login returns 429 | Too many failed attempts | Wait `ADMIN_LOGIN_WINDOW_MINUTES` or restart the service |
| Evaluation workflow fails at "Require a separate test database" | `TEST_DATABASE_URL` secret missing | Create a separate Supabase project with pgvector; add the secret. Never use the production URL |
| Deposit questions always fall back | `booking_terms` missing (added in #76) or an old `booking-policy.md` still indexed | `python scripts/seed_live_data.py data/seed` (adds the data set, keeps the others' rows) and `python scripts/ingest.py data/sample-docs` (new policy version) |
| Scheduled jobs fail | Missing `API_URL`/`CRON_SECRET` secrets; server asleep | Check repo secrets; jobs include a wake-up step |

## Before a demo

1. Open `/health`; ask one question.
2. Make sure live data is fresh (no stale warnings).
3. Check provider quota.
4. Have one unanswered question ready to show the review → approve → answered loop.

## Rotating a secret

New value → Render env → redeploy → GitHub secret if used → revoke the old one.
