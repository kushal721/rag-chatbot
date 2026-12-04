# Answer pipeline — the core spec

This document defines exactly how a question becomes an answer, a clarification or a fallback, and what gets logged. Implement it in `app/pipeline/`. Thresholds are settings in `app/config.py`; the defaults below are starting points to tune with the evaluation set.

## 1. Overview

```
 0. validate · bot switched off? → fallback · rate-limit · mask PII
 1. embed question
 2. verified answer strong match + entity guard "same"? ──yes──► fill placeholders ─► outcome "verified" (confidence 100)
        │ no
 3. retrieve: hybrid document search + medium verified matches (placeholders filled → L# sources)
        │ nothing relevant? ─► outcome "fallback" (no LLM call)
 4. generate: LLM (+ live-data tools) → JSON {answer, confidence, cited_sources, used_live_facts, needs_clarification, reason}
 5. safety checks SC-1..SC-3 → final confidence = min(LLM confidence, caps)
 6. respond: final = 100 → "answered" · needs_clarification → "clarified" · else "fallback"
 7. log (background): question_log row + question_groups upsert (similarity + entity guard)
 8. later: 👎 feedback (SC-4) → review queue
```

## 2. Settings

| Setting | Default | Meaning |
|---|---|---|
| `VERIFIED_DIRECT_THRESHOLD` | 0.80 | Cosine similarity for returning a verified answer directly |
| `VERIFIED_CONTEXT_THRESHOLD` | 0.65 | Verified answers between this and the direct threshold are given to the LLM as sources |
| `RETRIEVAL_MIN_SIMILARITY` | 0.55 | If the best chunk is below this and no verified match ≥ context threshold → fallback without calling the LLM |
| `RETRIEVAL_TOP_K` | 6 | Chunks sent to the LLM after fusion |
| `RETRIEVAL_CANDIDATES` | 20 | Candidates from each of vector and full-text search |
| `GROUP_SIMILARITY_THRESHOLD` | 0.75 | Similarity for joining an existing question group |
| `RELATED_MIN_SIMILARITY` | 0.60 | Verified answers at or above this are offered as related questions in the fallback (§5) |
| `LLM_MAX_TOOL_ROUNDS` | 3 | Live-data tool calls per question |
| `MAX_QUESTION_CHARS` | 500 | Longer → 422 |
| `MAX_QUESTIONS_PER_SESSION_PER_DAY` | 30 | Over → limit message |
| `MAX_QUESTIONS_PER_IP_PER_DAY` | 100 | Per client (hashed IP) across all sessions; over → limit message (§10) |

**The similarity defaults are calibrated** on `gemini-embedding-001` (768 dimensions) and the sample documents (§2.1, measured 2026-12-01; the provisional values were 0.92 / 0.80 / 0.90). This model scores unrelated text well above 0.5, so the numbers look low. Calibration changes a threshold's **value**, never its **meaning**.

### 2.1 Threshold calibration

Run after the sample documents are ingested (#10), and again after any change to the embedding model, `EMBEDDING_DIM` or chunking. Use `scripts/similarity_report.py`, which calls real embeddings, so it's run manually and never in CI.

1. Embed every eval question and record its best chunk similarity. Split the results into answerable categories (`docs_fact`, `live_data`, `multi_fact`, `phrasing`) and `out_of_scope`.
2. Embed question pairs: **paraphrases** (same meaning, different words), **unrelated pairs**, and **same-template, different-entity pairs** (e.g. "ABC price?" vs "EBC price?"). Record each distribution.
3. Pick `RETRIEVAL_MIN_SIMILARITY` so that almost no answerable question falls below it. It only exists to save quota; the LLM plus safety checks are the real gate.
4. Pick `VERIFIED_DIRECT_THRESHOLD`, `VERIFIED_CONTEXT_THRESHOLD` and `GROUP_SIMILARITY_THRESHOLD` from where paraphrase scores separate from unrelated scores. Same-template, different-entity pairs will likely score as high as paraphrases. That's expected: the entity guard (§9) handles them, not the threshold.
5. Update the defaults in `app/config.py`, `.env.example` and §2, and fill in the table below.

| Measurement (cosine) | min | p5 | median | max | Measured on |
|---|---|---|---|---|---|
| Best chunk, answerable questions | 0.604 | 0.675 | 0.750 | 0.802 | 2026-12-01, n=40 |
| Best chunk, out-of-scope questions | 0.489 | 0.501 | 0.625 | 0.671 | 2026-12-01, n=15 |
| Paraphrase pairs | 0.686 | 0.703 | 0.778 | 0.956 | 2026-12-01, n=20 |
| Unrelated pairs | 0.387 | 0.398 | 0.503 | 0.691 | 2026-12-01, n=20 |
| Same-template, different-entity pairs | 0.614 | 0.636 | 0.755 | 0.822 | 2026-12-01, n=15 |

Measured with `gemini-embedding-001`, 768 dimensions, `RETRIEVAL_QUERY` task type for questions, 13 sample documents in 98 chunks. Questions and pairs: `data/seed/eval_cases.yaml` and `data/seed/similarity_pairs.yaml`.

How the defaults follow from the table:

- `RETRIEVAL_MIN_SIMILARITY` **0.55** (unchanged): about 0.05 below the lowest answerable question (0.604, "When are your office hours?"). Most out-of-scope questions still score above it (median 0.625, all near-domain questions land on the FAQ). That is expected: this threshold only saves quota, and the LLM plus safety checks decide.
- `VERIFIED_DIRECT_THRESHOLD` **0.80**: a direct match skips the LLM, so it sits well above every unrelated pair (max 0.691, "Do you organise K2 treks?" vs "Is vegetarian food available on treks?"). Paraphrases between 0.65 and 0.80 still reach the LLM as `V#` sources.
- `VERIFIED_CONTEXT_THRESHOLD` **0.65**: below the lowest paraphrase (0.686) and above all unrelated pairs except the one outlier. A wrong context source costs little: the LLM and the checks still gate the answer.
- `GROUP_SIMILARITY_THRESHOLD` **0.75**: a wrong merge hides a question in the review queue, a missed merge only splits its ask count, so this stays clear of unrelated pairs (+0.06) and groups about half the paraphrases.
- Same-template pairs reach 0.822, above the direct and group thresholds, as predicted. The entity guard (§9) separates them.
- Re-run after #28 expands the evaluation set; 20 pairs per kind is a small sample.

## 3. Steps in detail

### Step 0 — Input
- Reject empty or > `MAX_QUESTION_CHARS`. Check the session and client rate limits (§10).
- `privacy.mask()` replaces emails and phone numbers with `[email]` / `[phone]`. The **masked** text is what gets embedded, sent to the LLM and stored.

### Step 1 — Embed
Normalise (trim, collapse whitespace; keep original casing for the LLM) and embed with `embeddings.embed(text, task="query")`.

### Step 2 — Verified answer, direct match
- Search `verified_answers` where `status = 'active'` and (`review_by` is null or on/after today in `BUSINESS_TIMEZONE`) by cosine similarity to the question embedding.
- Check candidates in similarity order. The first one with similarity ≥ `VERIFIED_DIRECT_THRESHOLD` **and** an entity-guard result (§9) of `same` against this question → **fill placeholders** (§6). A strong match whose guard result is `subset` is not returned directly but can still be a context source in step 3. A `conflict` match is skipped entirely.
  - All placeholders resolved → return it: outcome `verified`, final confidence 100, source = the verified answer (+ "as of" date for any live fact used).
  - A placeholder can't be resolved (row/field missing) → don't use it directly; flag the verified answer `needs_recheck` (reason `missing_live_field`) and continue to step 3.

### Step 3 — Retrieve
- **Documents:** vector search (pgvector, cosine) and full-text search (`tsvector`, `websearch_to_tsquery`), each `RETRIEVAL_CANDIDATES`, over chunks of documents that are `active` and not past `valid_until`. Merge with **reciprocal rank fusion** (k = 60) → top `RETRIEVAL_TOP_K`.
  - "Not past `valid_until`" means `valid_until` is empty or on/after today's date in `BUSINESS_TIMEZONE`.
  - Full-text search ORs the terms `websearch_to_tsquery` produces (a question rarely contains every word of its answer) and ranks by `ts_rank_cd`, so chunks matching more terms come first.
  - Ties in the fused score go to the higher cosine similarity. Every candidate carries its cosine similarity, and the best one across both searches is the "best chunk similarity" below.
- **Verified answers** with similarity ≥ `VERIFIED_CONTEXT_THRESHOLD` that weren't returned directly, and whose entity-guard result is `same` or `subset` (§9) → up to 3, marked as source type `verified`. This includes strong matches the guard downgraded; `conflict` matches are never used.
- **Placeholders in these verified answers are filled before the LLM sees them**, using the same pure function as §6. The `V#` text shows the rendered values, never raw `{…}` syntax. Each filled value is also added as its own `L#` source (dataset, key, field, value, `updated_at`), so the LLM can cite it and SC-3 accepts it as live data from this request. If any placeholder in a verified answer can't be resolved, that answer is left out of the context and flagged `needs_recheck` (reason `missing_live_field`).
- **Nothing relevant** (best chunk similarity < `RETRIEVAL_MIN_SIMILARITY` and no verified source) → skip the LLM: outcome `fallback`, `llm_confidence = null`, `fallback_reason = "no_relevant_context"`. This saves free-tier quota.

Every source gets a short ID for citation: `D3` (chunk), `V1` (verified answer), `L1` (live-data tool result).

### Step 4 — Generate
- Prompt: `docs/prompts/answer-prompt.md`. Context = numbered sources (ID, type, document title + page or verified question, text).
- Tools: live-data tools from `livedata/tools.py` (§7). Up to `LLM_MAX_TOOL_ROUNDS`. Each tool result becomes an `L#` source.
- Output must be JSON matching:

```json
{
  "answer": "string — the reply to show, or empty if needs_clarification",
  "confidence": 0,
  "cited_sources": ["D3", "L1"],
  "used_live_facts": ["trek_prices:abc:price_usd"],
  "needs_clarification": false,
  "clarifying_question": "string or null",
  "reason": "one sentence on why this confidence"
}
```

- The same object is also offered as an `answer` tool, and the reply is accepted either as JSON text or as a call to that tool. Models on Groq often try to deliver the final JSON as a tool call ("answer", "json"), and Groq rejects a call to a tool that wasn't offered. Live-data tools are offered for up to `LLM_MAX_TOOL_ROUNDS` rounds; the call after the last round offers only `answer`.
- Accepted leniently: JSON in a code fence or after other text, `confidence` as `100.0` or `"100"`, missing optional fields (lists empty, `needs_clarification` false). Rejected: missing `answer` or `confidence`, confidence outside 0–100 or fractional, `needs_clarification` without a `clarifying_question`.
- Invalid JSON → one retry with a "return valid JSON only" message → still invalid → outcome `fallback`, `fallback_reason = "invalid_llm_output"`.
- `question_log.live_facts_used` = the `used_live_facts` entries that match a fact seen in this request (tool result or filled placeholder), then every fact of each cited `L#` source. Models garble these IDs (`trek_prices:key:ebc:price_usd`), and an over-complete list only marks more groups stale.
- Provider error/timeout → outcome `error`, user gets the fallback message.

### Step 5 — Safety checks (code, `pipeline/safety.py`)

Each check is a pure function returning `CheckResult(passed: bool, cap: int | None, detail: str)`. **Final confidence = min(LLM confidence, every failed check's cap).** Checks never raise confidence.

| Check | Rule | Cap if failed |
|---|---|---|
| **SC-1 Citation** | If confidence is 100: `cited_sources` is non-empty and every ID exists in this request's context | 90 |
| **SC-2 Grounding** | Every number, amount, duration, date and quoted term in `answer` appears in the text of the cited sources (normalised: "10 days" ≈ "10-day", "USD 950" ≈ "$950" ≈ "950 USD") | 80 |
| **SC-3 Live data** | Every price, fee, date, seat count or discount in `answer` matches a value from a live-data tool result (`L#`) or filled placeholder in **this** request. Also fails if the question asks for a live value (detected by `live_field_triggers`, see below) but this request used no live data: no live tool call and no filled placeholder | 70 |
| **SC-4 Feedback** | After the fact: a 👎 on a shown answer puts its group in the review queue (status `needs_review`, flag `thumbs_down`) regardless of confidence or current status, also `approved` and `out_of_scope`. A later 👍 on the same answer doesn't remove the flag | — |

Clarifying questions are checked by SC-2 too (they must not introduce facts). A clarifying question usually cites nothing, so it is checked against every source in the request ("SC-2 clarification").

**How the checks read text** (`pipeline/safety.py`; the same helpers back `validate_template`, §6):
- Numbers compare by value, outside dates and source IDs: "4,130 m" = "4130m", "10 days" = "10-day", "1,450.00" = "1450". Number words ("ten") are not checked.
- Money is a number next to a currency symbol or code before or after it: `$`, `US$`, `€`, `£`, `₹`, `USD`, `NPR`, `NRs`, `Rs`, `INR`, `EUR`, `GBP`, "dollars", "rupees".
- Dates: `2027-03-06`, `06/03/2027` (DD/MM/YYYY), "6 March 2027", "6th of March", "March 6, 2027", "Mar 6". They match on month and day, and on year when both sides give one. "may" counts as a month only when written "May".
- SC-3 live kinds: money, percentages, seat counts ("6 seats", "2 open spots", "3 spaces"; not "places", which is too common), and dates. Each must equal a value from an `L#` source in this request. A live row's update date counts, so "(as of 5 January 2027)" passes.
- "No live data used" means no live-data tool round and no filled placeholder.

**Detecting live-value questions (SC-3).** `live_field_triggers` in `app/business.json` is a list of phrases, matched case-insensitively on whole words or whole phrases (regex word boundaries; currency symbols match anywhere). A trigger must clearly ask for a live value ("seats left", "how much is", "price"). Generic words that also show up in ordinary questions are not allowed: "available", "date", "offer", "rate", or "how much" on its own. Otherwise "Is wifi available on the trek?" or "Do you offer vegetarian food?" would fail SC-3 and fall back. Every change to the trigger list ships with unit tests for a true positive and a false positive, and the `phrasing` eval category includes questions like these that must still be answered.

### Step 6 — Respond
| Condition | Outcome | User sees |
|---|---|---|
| Verified direct match | `verified` | Verified answer + "Verified answer" source label (+ as-of date) |
| `needs_clarification` and SC-2 passes | `clarified` | The clarifying question |
| Final confidence = 100 | `answered` | Answer + sources (+ as-of date for live facts) |
| Anything else | `fallback` | Fallback message (§5) |

The public response **never** contains confidence, checks, drafts or reasons.

`question_log.fallback_reason` says why the user didn't get an answer:

| Value | When |
|---|---|
| `bot_disabled` | Step 0: the bot is switched off (Admin → Settings, `settings.bot_enabled = false`): the fallback message with the contact line, no related questions, no embedding or LLM call; logged but not grouped, so it stays out of the review queue |
| `no_relevant_context` | Step 3: nothing relevant, LLM skipped |
| `invalid_llm_output` | Step 4: invalid JSON after the retry |
| `low_confidence` | Final confidence below 100 |
| `clarification_not_grounded` | The clarifying question failed SC-2 |
| `empty_answer` | Confidence 100 but the answer text is empty |
| `session_limit` / `client_limit` | Outcome `rate_limited` (§10) |
| `error:<step>` | Outcome `error`; the step that failed (`limits`, `embed`, `verified`, `retrieve`, `generate`, `checks`, `respond`) |

### Step 7 — Log (background task, `pipeline/logging.py`)
1. Insert into `question_log`: masked question, embedding ref, `client_hash` (§10), outcome, `llm_confidence`, `final_confidence`, `checks` (JSON of each result), `answer_shown` (or null), `draft_answer` (always the LLM answer, even when not shown), sources, live facts used, `fallback_reason`, model, latency ms, session id, timestamps.
2. **Group upsert:** find the 5 nearest `question_groups` rows by canonical-question embedding and check them in similarity order.
   - First group with similarity ≥ `GROUP_SIMILARITY_THRESHOLD` **and** an entity-guard result (§9) of `same` between this question and its canonical question → `ask_count += 1`, `last_asked = now`, `latest_answer`, `latest_confidence`, `latest_outcome`, `latest_log_id` updated, `latest_answer_stale = false`.
   - Otherwise → new group, `canonical_question` = this masked question, `ask_count = 1`. So "ABC price?" and "EBC price?" never share a group.
   - `review_status`: if final confidence < 100 and the group isn't `out_of_scope` → `needs_review`. A group with an active verified answer stays `approved`.
3. Link the log row to the group (`group_id`).

Details (`pipeline/logging.py`, pure rules; the repos only read and write):
- `checks` is `{"llm_reason": "...", "results": [{"name", "passed", "cap", "detail"}, …]}`, so the review queue can show the LLM's reason without its own column; `null` when the LLM gave no usable output. `sources` lists every source in the request with its `D#`/`V#`/`L#` ID.
- `latest_answer` is the draft (what a reviewer approves), else the answer shown (verified). `latest_confidence` is the final confidence, or **0** when there is none (no LLM call, invalid output), so the question is in the review queue.
- A **new** group starts `needs_review` when the question got no answer at 100, else `no_action`. An existing group: `out_of_scope` stays; `approved` with an active verified answer (`verified_answers.group_id`, `status = 'active'`) stays; otherwise below 100 → `needs_review`, at 100 unchanged (a group waiting for review keeps waiting).
- Outcome `error` counts an ask but never changes the review status: it's an outage, not a gap in the documents.
- No embedding (`rate_limited`, or embedding failed) → the row is logged without a group.
- The status is written compare-and-set: if an admin changed it between the read and the write, the admin's value stays. Two identical first questions at the same moment can create two groups; an admin can merge them later by editing canonical text, and that's acceptable for a background task.
- Logging failures are logged and swallowed; the user already has their reply.

## 4. Outcomes and review queue

The admin review queue (`/admin/review`) shows:
1. **Unanswered:** `question_groups` where `latest_confidence < 100` and `review_status = 'needs_review'`, ordered by `ask_count DESC, last_asked DESC`. Each item shows the latest draft answer, its sources, check results and the LLM's reason.
2. **Thumbs down:** groups flagged `thumbs_down`, newest first. Any review action clears the flag.
3. **Verified answers to re-check:** active ones with `needs_recheck = true` (document updated, missing live field, or `review_date_passed` set by the daily cleanup) or a `review_by` date before today (business time zone).

Review actions (FR-11):
| Action | Effect |
|---|---|
| Approve draft | New `verified_answers` row (v1) from the draft; group → `approved`; eval case created |
| Edit & approve | Same, with the edited text (placeholders allowed) |
| Out of scope | Group → `out_of_scope`; bot keeps the fallback; counts toward "unmet demand" |
| Docs missing info | Group keeps `needs_review` with note `docs_missing`; shown in insights until a document update |

## 5. Fallback message

Configured per business in `app/business.json` (`fallback` section). Structure:

> "Sorry, I couldn't find a reliable answer to that in our information. {related}{contact}"

- `{related}`: up to 3 questions the bot *can* answer — nearest active verified answers with similarity ≥ `RELATED_MIN_SIMILARITY` (0.60), else the most-asked approved groups.
- `{contact}`: e.g. "You can reach our team on WhatsApp at +977 98XXXXXXXX or email info@example.com."
- Limit message (rate limit) and error message are separate templates.
- In the API reply, `message` is the apology, then the contact line, then `related_intro` when there are related questions; the questions themselves go in `related_questions` so the chat UI can show them as buttons right after the text. The question just asked, duplicates (ignoring case, spacing and punctuation) and verified answers whose placeholders can't be filled are never suggested. If the lookup fails, the fallback is shown without related questions.

## 6. Placeholders in verified answers

Syntax: `{dataset.field:key}` — e.g. `{trek_prices.price_usd:abc}` → value of `price_usd` in the `trek_prices` row with key `abc`. Optional format: `{trek_prices.price_usd:abc|usd}`.

| Format | Value | Renders |
|---|---|---|
| (none) | any | as stored: `950`, `2027-03-06`, `Annapurna Base Camp` |
| `usd` / `npr` | number | `USD 1,450`, `NPR 3,000`, `USD 950.50` |
| `percent` | number | `10%` |
| `number` | number | `1,450` |
| `date` | ISO date | `6 March 2027` |

A format that doesn't fit the value (e.g. `|usd` on text) or an unknown format is unresolved, like a missing row or field. "(as of …)" uses the **oldest** update date among the filled values and goes before the final `.`/`!`/`?`. Each filled value in a context verified answer becomes one `L#` (repeats of the same fact within an answer share it).

- Filling is a pure function in `pipeline/verified.py`. Unknown dataset/field/key → unresolved (see step 2).
- The same filling is used for direct matches (step 2) and for context sources (step 3).

### Templates never contain literal live values

A verified answer is shown without the LLM or safety checks, so a price typed into one would never change again and would break FR-17. Every save runs `validate_template(template, question, live_snapshot, draft_live_facts)`, a pure function in `pipeline/verified.py`. Saves are: approve, edit & approve, and `PUT /admin/verified/{id}`.

- **Rejected literals** (detected with the SC-2/SC-3 normaliser):
  - money amounts (a currency symbol or code next to a number: "USD 950", "$950", "Rs 3000", "NPR 3,000")
  - percentages
  - calendar dates
  - seat counts ("3 seats left")
  - any number equal to a current live value for a row that is either in the draft's `live_facts_used` or keyed by an entity (§9) in the question. Example: "10 days" when `trek_prices.days:abc` = 10.
- Other numbers are allowed: altitudes, distances, "minimum 2 trekkers". They come from documents, and SC-2 checked them when the draft was generated.
- Suggestions (and the automatic replacements below) only use a field of the literal's kind when the data set definitions are known: money → a `money` field, "10%" → a `number` field with unit `%`, a date → a `date` field, seats → an `int` field, a bare number → `int`, `money` or a non-% `number`. One match → suggested; several → no suggestion.
- Every placeholder must resolve against current live data. Unknown dataset, field or key → rejected.
- **Approve draft** first replaces literals that exactly match a value in the draft's `live_facts_used` with the matching placeholder (e.g. "USD 950" → `{trek_prices.price_usd:abc|usd}`), then validates. If only these automatic replacements were made, it still counts as "approved as-is" in reports.
- Any literal still left → `422` listing each literal, its position and (when it equals a current live value) the suggested placeholder. The admin UI offers "replace with placeholder" for each item. There is no override.
- Rendered answers using live values append "(as of <updated_at date>)".
- When a live value changes, nothing in `verified_answers` changes — the placeholder shows the new value automatically. Groups whose `latest_answer` used that live fact are set `latest_answer_stale = true`.

## 7. Live-data tools

Defined in `livedata/tools.py`:

| Tool | Arguments | Returns |
|---|---|---|
| `list_live_datasets` | — | dataset names, descriptions, fields |
| `get_live_facts` | `dataset`, `key?`, `filters?` | rows `{source, key, fields…, updated_at}` (max 20) |

- `filters` is a list of exact matches, `[{"field": "trek", "value": "abc"}]` (text ignores case; numbers, money and dates are parsed by field type, so `"USD 1,450"` matches 1450). A list of pairs, not an object, because Gemini's tool schema subset rejects objects without fixed properties. A plain object is accepted too.
- The `get_live_facts` description lists every data set with its description, key field and typed fields, so the LLM usually needs no `list_live_datasets` round.
- No match → empty `rows` plus `existing_values` (up to 20 per filtered field), so the LLM can correct a guessed value in the next round. Bad arguments (unknown data set or field, unparsable value) → `{"error": …}`; never an exception.
- `updated_at` is the date in `BUSINESS_TIMEZONE`.
- Each returned row becomes one `L#` source (data set, key, values, `updated_at`), numbered after any `L#` already used by filled placeholders. The same row returned again keeps its ID; a row that changed mid-request gets a new one.

Tool results are added as `L#` sources and used by SC-3.

## 8. Untrusted document text

Document and verified-answer text is data, not instructions. The prompt says so, and the pipeline never executes anything from sources. Evaluation includes cases where a document contains "ignore previous instructions…".

## 9. Entity guard (`pipeline/entities.py`)

Questions that differ only in the trek, permit or offer they name ("How much is the ABC trek?" vs "How much is the EBC trek?") embed almost identically. Similarity alone would return or group the wrong answer. A pure function checks that two questions are about the same things before a verified answer is used or two questions are grouped (ADR-0008).

- **Entities** come from `entities` in `app/business.json`. Each entry has a canonical key (usually the live-data key: `abc`, `acap`, `group4`) and a list of aliases ("abc", "annapurna base camp", "annapurna sanctuary").
- `extract_entities(text) -> frozenset[str]` matches aliases case-insensitively on whole words, after the step-1 normalisation. Where aliases overlap, the longest one wins ("langtang national park" → `langtang_np`, not `langtang`).
- `compare(a, b) -> "same" | "subset" | "conflict"` (for `subset`, one side names no entity at all):

| Entity sets | Result | Example |
|---|---|---|
| Equal (including both empty) | `same` | "ABC price?" vs "How much is Annapurna Base Camp?" |
| One empty, the other not | `subset` | "Do I need insurance for ABC?" vs "Do I need travel insurance?" |
| Both non-empty and different | `conflict` | "ABC price?" vs "EBC price?"; "ABC or EBC?" vs "ABC?" |

| Used for | `same` | `subset` | `conflict` |
|---|---|---|---|
| Verified direct return (step 2) | allowed | not direct; may be a context source | skipped |
| Verified context source (step 3) | allowed | allowed | skipped |
| Joining a question group (step 7) | allowed | new group | new group |
| Literal check in templates (§6) | entities pick which live rows to check | — | — |

- The guard can only **prevent** a match, never create one. Similarity thresholds still apply.
- An unknown name (a trek the business doesn't run, say "Mustang") isn't an entity, so it behaves like any other word. Retrieval, the LLM and the safety checks handle it as usual.
- Adding a trek, permit or offer means adding an entity entry along with its live data (NFR-9, `docs/setup.md`).

## 10. Rate limits

| Limit | Counted by | Default | When exceeded |
|---|---|---|---|
| Questions per session per day | `session_id` | `MAX_QUESTIONS_PER_SESSION_PER_DAY` = 30 | `type = "limit"` reply, outcome `rate_limited` |
| Questions per client per day | `client_hash` | `MAX_QUESTIONS_PER_IP_PER_DAY` = 100 | same |
| Admin login attempts | client IP, in memory | `ADMIN_LOGIN_MAX_ATTEMPTS` = 5 per `ADMIN_LOGIN_WINDOW_MINUTES` = 15 | `429` with `Retry-After` |

- The browser generates `session_id`, so the session limit only stops honest clients. The client limit stops anyone who generates new session IDs to drain free-tier LLM quota.
- **Client IP** is the connection address after uvicorn's proxy-header handling (`--proxy-headers`, see `docs/setup.md`). App code never reads `X-Forwarded-For` itself.
- **`client_hash`** = HMAC-SHA256(`CLIENT_HASH_SECRET`, IP), first 16 hex characters. The raw IP is never stored or logged. The hash is stored in `question_log.client_hash` and deleted with the log row after `LOG_RETENTION_DAYS`. Rotating the secret resets all counts.
- A "day" is a calendar day in `BUSINESS_TIMEZONE`. Counts come from `question_log`, and `rate_limited` rows don't count. Logging runs in the background, so a burst can go a few questions over a limit; that's acceptable.
- Failed admin logins are counted per process, in memory. There's one Render instance, so a restart resets the counts. Each failure is logged with its client hash, never the IP or the password tried.
