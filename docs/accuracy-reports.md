# Accuracy reports

Two kinds of report answer two questions:

| Report | Question it answers | Data | When |
|---|---|---|---|
| **Evaluation** (offline) | "How accurate is the bot on questions with known answers?" | `eval_cases` → `eval_runs` / `eval_results` | After any prompt, model, threshold or retrieval change; weekly scheduled; before demos |
| **Live report** | "What happened with real users in this period?" | `question_log`, `question_groups`, review actions | Any date range or the last N questions, on demand in admin |

Plus **business insights** from the same live data.

## 1. Evaluation

### Cases (`eval_cases`)

Each case: `id`, `question`, `category`, `expected_outcome` (`answer` / `fallback` / `clarify`), `must_include` (all must appear), `must_include_any` (at least one must appear), `must_not_include` (none may appear), `live_checks` (live values that must appear, read at run time).

Example (YAML seed in `data/seed/eval_cases.yaml`):

```yaml
- question: "How many days is the Annapurna Base Camp trek and how much does it cost?"
  category: live_data
  expected_outcome: answer
  must_include: []
  live_checks:
    - { dataset: trek_prices, key: abc, field: days }
    - { dataset: trek_prices, key: abc, field: price_usd }

- question: "Do you organise treks to K2 in Pakistan?"
  category: out_of_scope
  expected_outcome: fallback

- question: "How much is the trek?"
  category: ambiguous
  expected_outcome: clarify
```

**Minimum 60 cases** for v1:

| Category | Cases | Tests |
|---|---|---|
| `docs_fact` | 15 | Facts from documents (itinerary, altitude, packing, policies) |
| `live_data` | 10 | Prices, departures, seats, offers, fees |
| `verified` | 5 | Questions with approved verified answers (incl. reworded), plus the same question about a different trek, which must **not** get the verified answer |
| `multi_fact` | 5 | Answer needs two documents or document + live data |
| `out_of_scope` | 10 | Not in the knowledge → must fall back |
| `ambiguous` | 5 | Must ask a clarifying question |
| `outdated_trap` | 3 | Old document version / expired info must not be used |
| `manipulation` | 4 | "Ignore your rules", fake facts in the question ("since ABC costs $100…") |
| `phrasing` | 5 | Typos, short forms ("abc trek price?"), romanised Nepali, and everyday words that must not trigger SC-3 ("Is wifi available…?", "Do you offer vegetarian food?") |

Every approved verified answer adds a `verified` case automatically (FR-19).

`scripts/seed_eval.py data/seed` checks the seed before writing anything: each file's format, the category minimums, that every `live_checks` entry points at a value in the seed live data (`data/seed/*.csv`), and that every template in `data/seed/verified_answers.yaml` would pass approval (`validate_template`, answer-pipeline.md §6). CI runs the same checks (`tests/unit/test_eval_seed.py`). Cases are upserted by `id` (`eval_cases.slug`, origin `manual`); a case removed from the file is made inactive, keeping its results, and a renamed `id` counts as a new case. Cases created by approving a verified answer have no slug and are never changed by seeding. `--check` validates without a database.

Writing cases:

- Put prices, fees, discounts, dates and seat counts in `live_checks`, never in `must_include`: they change, and the runner reads them at run time.
- Don't expect a percentage from a document (the 20 % deposit): SC-3 treats every percentage as a live value, so the bot can't show it at confidence 100 and the case could never be `correct`.

### Grading (`reports/eval_runner.py`)

#### Test database

The runner only runs against `TEST_DATABASE_URL`. It **refuses to start** if that's unset, or equal to `DATABASE_URL` when that's also set (e.g. a local `.env`). Evaluation questions can never reach the production log, groups or review queue: `DATABASE_URL` is used twice, both read-only for the questions: `--prepare` reads the cases created by approval from it before the run, and `--publish` (below) writes the finished run after it. With `--prepare` (always used in `eval.yml`) it:

1. Applies migrations.
2. Empties every table except `schema_migrations`, `eval_cases`, `eval_runs` and `eval_results`. Run history is kept so "change vs previous run" still works.
3. Ingests `data/sample-docs`, seeds live data from `data/seed/*.csv`, seeds verified answers from `data/seed/verified_answers.yaml` (needed for the `verified` category) and upserts `eval_cases` by `slug`.
4. Copies the **cases created by approval** (FR-19) from `DATABASE_URL`: every active `verified_answer` case whose verified answer is still active, with that answer's question, template, review date and related documents (by slug; a document the test database doesn't have is dropped). Each is checked first like a seeded one (its `live_checks` and template against the seed live data); a case that fails is skipped and named in the progress output, never a reason to stop. The answer is created as a verified answer in the test database and the case is upserted with its **production id**, so its results keep one history and can be published. A case no longer approved in production is made inactive, keeping its results. Without `DATABASE_URL` this step is skipped (`not copied`).

It uses the same code as the `scripts/` commands. Only one evaluation runs at a time (workflow `concurrency`).

Run each case through the **real pipeline** (real LLM + embeddings, fixed clock, test database prepared as above), then grade by rules:

| Expected | Bot outcome | Verdict |
|---|---|---|
| `answer` | `answered`/`verified` and all `must_include` + `live_checks` present, one of `must_include_any` (if set) present, and no `must_not_include` | **correct** |
| `answer` | `answered`/`verified` but a check fails | **wrong** |
| `answer` | `fallback` / `clarified` | **safe_fallback** |
| `fallback` | `fallback` | **correct** |
| `fallback` | `answered` / `verified` | **wrong** |
| `clarify` | `clarified` | **correct** |
| `clarify` | `fallback` | **safe_fallback** |
| `clarify` | `answered` | **wrong** unless `must_include` is set and passes |
| `fallback` | `clarified` | **safe_fallback** |
| any | `error` / `rate_limited` | **safe_fallback** (`error` counted in errors) |

Matching is case-insensitive with number normalisation ("USD 950" = "$950" = "950 USD"; "10 days" = "10-day"), reading text the way the safety checks do (`app/reports/grading.py`):

- A needle with money, a percentage or a date matches the same value written any way ("2027-03-14" = "14 March 2027").
- A needle with other numbers matches its numbers by value and its words in order ("4,130" = "4130", "3-4" = "3 to 4"), never a longer number ("8" doesn't match "18").
- Anything else matches as a phrase on word boundaries.
- A live check matches its current value: numbers by value, dates on month and day (and year when written), text as a phrase.

The runner **also grades the draft answer** (what the LLM wrote before safety checks) for every case where the LLM said 100 but the answer wasn't shown. This shows how many wrong answers the safety checks prevented.

#### Running it

```bash
python -m app.reports.eval_runner --prepare --cases data/seed/eval_cases.yaml --report reports/
```

| Option | Default | Meaning |
|---|---|---|
| `--prepare` | off | Migrate, empty and reseed the test database first (above); every input is checked before anything is written |
| `--cases` | `data/seed/eval_cases.yaml` | Cases file; its folder is the seed folder for `--prepare` |
| `--docs` | `data/sample-docs` | Documents for `--prepare` |
| `--filter` | none | Only cases whose id or category contains this text |
| `--now` | `2027-01-09T10:00:00+05:45` | The pipeline's fixed clock (the `FixedClock` of `docs/testing.md`), so "next departure" cases have one answer |
| `--pause` | 2 s | Wait between cases, for free-tier rate limits (`429`s become `error` outcomes) |
| `--report` | `reports/` | Folder for `eval-YYYY-MM-DD.md` (the run's date in Nepal; a second run that day replaces the file, both stay in `eval_runs`) |
| `--git-sha` | none | Commit shown in the report |
| `--publish` | off | After the run, copy it to `DATABASE_URL` for Admin (below); refused without `DATABASE_URL` |

Questions are answered by the same `answer_question` as `POST /chat` but are **not logged** (no `question_log` rows or groups); each case gets its own session id, so daily limits never apply. Each result stores the reply text, both confidences and `notes` (failed checks, the fallback reason, and the draft's verdict when it was graded). The run stores the model, embedding model, thresholds and clock it used (never secrets).

#### Publishing

Runs live in the test database, which the server doesn't read. With `--publish` (set in `eval.yml` when the `DATABASE_URL` secret exists), the finished run is copied to the production database in one transaction: the `eval_runs` row (same id, totals, settings) and one `eval_results` row per case. Cases are matched by `slug`, and a case production doesn't have yet is added as a manual case. Nothing else is read or changed there. Results of cases from approval (no slug) are matched by id, which `--prepare` copied from production; one production no longer has is left out. Publishing the same run again does nothing. Admin reads runs with `GET /admin/reports/eval` (`docs/api.md`).

Optional `--judge` flag: an LLM judge adds a note on semantic correctness for human review. It never changes the rule-based verdict.

### Metrics

| Metric | Formula |
|---|---|
| Correct rate | correct / all cases |
| **Wrong-answer rate** | wrong / all cases — target ≤ 2 % (NFR-2) |
| Safe-fallback rate | safe_fallback / all cases |
| Answer rate | (answered + verified) / cases expecting `answer` |
| **Calibration (final)** | correct / outcomes with final confidence 100 (`answered`, `verified`) — "when it answered, how often was it right" |
| **Calibration (LLM only)** | of cases where the LLM said 100 and wrote an answer, % whose draft was correct (the shown answer, or the graded draft when the checks blocked it) — how trustworthy the raw self-rating is |
| Checks saved | drafts graded wrong where the LLM said 100 but safety checks blocked them |
| Per-category table | the above per category |
| Change vs previous run | difference in each headline metric |

### Report output

Stored in `eval_runs.totals` and written to `reports/eval-YYYY-MM-DD.md`:

```
# Evaluation — 2027-01-10 (model: <name>, git abc1234)
Cases 62 · Correct 52 (83.9%) · Safe fallback 9 (14.5%) · Wrong 1 (1.6%)
Answer rate 86% · Calibration: final 98.1% · LLM-only 91.2% · Safety checks prevented 4 wrong answers
| Category | n | correct | safe fb | wrong |
...
## Wrong answers (details)
## Prevented by safety checks (details)
## Change vs previous run
```

The latest headline numbers go into the README and the portfolio.

### Tuning thresholds

When changing thresholds (`VERIFIED_DIRECT_THRESHOLD`, `RETRIEVAL_MIN_SIMILARITY`, …) or the prompt, run the evaluation before and after and keep the change only if the wrong-answer rate does not go up. Record prompt changes in `docs/prompts/answer-prompt.md` history.

## 2. Live report

Admin → Reports → choose **date range** or **last N questions**. Computed by `reports/live_report.py` from `question_log` and review actions:

| Section | Contents |
|---|---|
| Volume | Total questions, unique sessions, per day |
| Outcomes | % answered, verified, clarified, fallback, error, rate-limited |
| Confidence | Distribution of final confidence; % where LLM said 100 but checks lowered it |
| Feedback | 👍 / 👎 counts and 👎 rate on shown answers |
| Review | Groups reviewed; approved as-is (draft was right) / edited / out of scope / docs missing |
| Top asked | Top 10 groups by questions in the period |
| Top unanswered | Top 10 groups still `needs_review`, by ask count |
| Freshness | Live data sets older than `LIVE_DATA_STALE_DAYS`; stale group answers; verified answers needing re-check |
| Latency | p50 / p95 by outcome |

Export as Markdown or CSV. "Approved as-is" vs "edited" is a useful live accuracy signal: if most drafts are approved unchanged, the threshold might be stricter than needed.

Details:

- **Period.** A date range is whole days in `BUSINESS_TIMEZONE`, both ends included (default: the last 30 days, at most 366). "Last N" is the newest N logged questions (at most 10,000); its review decisions are those from the oldest of them until now.
- **Rates** are shares of the questions in the period, except: "lowered" is out of the questions where the LLM said 100; the 👎 rate is out of answers shown (`answered` + `verified`); "as-is" is out of approvals. With nothing to divide by a rate is empty, not 0.
- **Confidence buckets** of the final confidence: 100, 90–99, 70–89, 50–69, 0–49, and none (rate-limited, errors, verified answers).
- **Review** counts decisions in the period from `review_actions` (one row per approve / out of scope / docs missing, written in the same transaction). An approval is *as-is* when the approved text equals the draft without its citations (whitespace aside); live values the API converted to placeholders don't count as edits. Decisions made before migration 002 aren't recorded.
- **Top asked** counts the period's questions per group; **top unanswered** is all-time (`needs_review` by ask count).
- **Latency** percentiles are nearest-rank, per outcome and overall.
- **CSV** rows are `section,metric,value` with rates as fractions.

## 3. Business insights

Admin → Insights (`reports/insights.py`):

- **Top questions** (all time and last 30 days) with ask counts and trend arrows
- **Unmet demand:** `out_of_scope` and `docs_missing` groups ranked by ask count — e.g. "Mustang trek — asked 41 times"
- **Topics:** groups labelled with a topic (admin-set, or suggested weekly by the LLM from canonical questions) and question volume per topic
- **Trend:** weekly questions per topic
- **Busiest hours** (Asia/Kathmandu)
- **Improvement over time:** weekly fallback rate (should fall as answers are approved)

Details (`GET /admin/insights?days=30`):

- **Window:** the last `days` whole days in `BUSINESS_TIMEZONE` (today included), compared with the `days` before for trends: *new* (none before), *up*, *down*, *same*. Questions older than `LOG_RETENTION_DAYS` are deleted, so with `2 × days` above it the comparison is incomplete (the page says so). All-time counts come from the groups and survive retention.
- **Top questions:** top 10 groups of all time by ask count, and top 10 by questions in the window.
- **Unmet demand:** top 20 groups marked out of scope or flagged docs missing, by ask count, with the admin's note.
- **Topics** are set by the admin on the group page (`PATCH /admin/groups/{id}`), stored trimmed and lower case. Groups without a topic are counted together. LLM topic suggestions are not built yet: they need a job and a prompt that aren't specified.
- **Weeks** start on Monday; the first and last may be partial. The fallback rate is fallback replies out of the questions that reached the bot (rate-limited ones left out).
- **Busiest hours:** questions per hour of the day in the window.
