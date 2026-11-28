# Live data — admin table + linked Google Sheet

Frequently changing details (prices, departure dates, seats left, offers, fees) never live in documents or verified answers. They live in `live_facts`, are read by LLM tools or placeholders at answer time, and are edited on the admin page or synced from a Google Sheet.

## 1. What goes where

| Changes | Examples | Lives in |
|---|---|---|
| Rarely | Trek descriptions, itineraries, packing, altitude advice | Documents |
| Sometimes | Refund policy, permit rules | Documents with `effective_date` / `valid_until` + verified-answer `review_by` |
| Often | Prices, departures, seats, offers, permit fees | **Live data** |
| Real-time / unpredictable | Weather, trail closures | Not answered — fallback with contact |

## 2. The database is the source of truth

The bot only ever reads `live_facts`. Each **data set** (e.g. `trek_prices`, `departures`, `offers`) has typed fields and one **source mode**:

| Mode | How rows change |
|---|---|
| `manual` (default) | Admin adds / edits / deletes rows on the admin page |
| `sheet` | Rows are pulled from a linked Google Sheet; read-only in admin ("Managed in Google Sheet") |

### Demo data sets

| Data set | Key | Fields |
|---|---|---|
| `trek_prices` | trek slug (`abc`, `ebc`, `langtang`, `poon_hill`, `manaslu`) | `trek_name` text, `price_usd` money, `days` int, `includes` text |
| `departures` | `<trek>-<date>` | `trek` text, `date` date, `seats_left` int, `guide_language` text |
| `offers` | offer slug | `title` text, `discount_percent` number, `valid_until` date, `conditions` text |
| `permit_fees` | permit slug | `permit_name` text, `fee_npr` money, `fee_usd` money |

Seed CSVs: `data/seed/*.csv`.

## 3. Manual mode (admin page)

- Table view per data set with add / edit / delete; inline validation by field type
- "Updated X days ago" per data set; warning after `LIVE_DATA_STALE_DAYS` (14)
- CSV import (validated, preview before apply) and CSV export
- Every change writes `live_fact_history` (who, old, new, when)

## 4. Linked Google Sheet mode

**Linking:** admin pastes the sheet URL and range (e.g. `Prices!A1:E50`), maps sheet columns to fields (first row = headers), runs a test sync, then confirms. The data set's `source` becomes `sheet`.

**Sync** (`livedata/sheets.py`):
- One way: sheet → database. Never writes to the sheet.
- Runs every 15 minutes (`scheduled.yml` → `POST /internal/sync-sheets`) and on "Sync now".
- For each row: required fields present, types valid (`number`, `int`, `date` ISO or `DD/MM/YYYY`, `money` with optional currency symbol), key unique. Bad rows are **skipped** and reported with row number and reason.
- If the sheet can't be read at all (permission, network) → nothing changes; status `failed`; last good data stays.
- Diff against current rows → apply adds / changes / removals (removal only for rows missing from a successfully read sheet). Each change → `live_fact_history` with `changed_by = 'sheet_sync'`.
- `sheet_sync_log` row per run: time, counts, errors, status (`ok`, `partial`, `failed`).

**Access:** share the sheet with the service account email (`GOOGLE_SERVICE_ACCOUNT_JSON`), Viewer is enough. Publish-to-web CSV is supported as a fallback (`sheet_id` = CSV URL) but not recommended because anyone with the link can read it.

**Unlink:** source → `manual`; rows stay and become editable.

## 5. Change propagation

When any live value changes (admin edit, CSV import, sheet sync):
1. Placeholders in verified answers render the new value on the next request — no edit needed.
2. `question_groups` whose `latest_log_id` used that fact (`question_log.live_facts_used`) → `latest_answer_stale = true` (admin shows a "stale" badge).
3. Eval cases with `live_checks` read the current value at run time, so price changes don't break the evaluation.

## 6. Placeholders and tools

- Placeholder syntax and filling: `answer-pipeline.md` §6.
- LLM tools `list_live_datasets`, `get_live_facts`: `answer-pipeline.md` §7.
- SC-3 ensures every price/date/seat number shown came from live data in that request (a tool result, or a placeholder filled in a verified answer).
- Verified-answer templates can't contain literal live values; saving rejects them and suggests placeholders (`answer-pipeline.md` §6).
