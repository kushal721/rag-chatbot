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
| `booking_terms` | `standard` | `deposit_percent` number, `notes` text: the booking deposit, a percentage that SC-3 treats as live, so documents don't state it (#76) |

Seed: `data/seed/live_datasets.yaml` (definitions: title, description, key field, typed fields with `required` and `unit`) and one `data/seed/<name>.csv` per data set. `python scripts/seed_live_data.py data/seed` validates every row first, creates missing data sets, and adds or updates rows with history (`changed_by = 'seed'`). Existing data sets keep their definition, and rows not in the CSV stay, so it is safe to run again.

### Field types and keys

Every way rows arrive (seed, admin edit, CSV import, sheet sync) uses the same parser (`livedata/service.py`):

| Type | Accepts | Stored as |
|---|---|---|
| `text` | anything (trimmed) | string |
| `int` | `14`, `1,200` | integer |
| `number` | `10`, `12.5`, `1,200.5` | integer when whole, else decimal |
| `money` | `950`, `$950`, `USD 950`, `Rs 3,000`, `950.50 NPR` (USD, NPR, INR, EUR, GBP, Rs, NRs, $ € £ ₹); rounded to 2 decimals | integer when whole, else decimal |
| `date` | `2027-03-06` or `06/03/2027` (DD/MM/YYYY) | ISO date string |

- Blank optional fields are left out of the row; a blank required field, a bad value or an unknown column rejects the row with the column and reason.
- Keys are lowercase letters, digits, `_` and `-` (`abc`, `abc-2027-03-06`), because they appear in placeholders and tool calls. Data set and field names are lowercase identifiers (`trek_prices`, `price_usd`).
- Writing a row with the same values is a no-op: no history entry, `updated_at` unchanged.

## 3. Manual mode (admin page)

- Table view per data set with add / edit / delete; inline validation by field type
- "Updated X days ago" per data set; warning after `LIVE_DATA_STALE_DAYS` (14). A manual data set's age counts from its last row change; a sheet-linked one from its last successful sync, even if nothing changed (`is_stale` in `livedata/service.py`)
- CSV import (validated, preview before apply) and CSV export: the whole file is checked first and every bad row reported with its line and column; applying writes nothing unless every row is valid. Import adds and updates rows by key and keeps rows that aren't in the file (delete those in the table)
- Every change writes `live_fact_history` (who, old, new, when)

## 4. Linked Google Sheet mode

**Linking:** admin pastes the sheet URL and range (e.g. `Prices!A1:E50`), maps sheet columns to fields (first row = headers), runs a test sync, then confirms. The data set's `source` becomes `sheet`.
- The test sync reads the sheet and reports what a sync would add, change, keep and remove, and which rows it would skip, without writing anything. Sheet columns named like the data set's columns are mapped automatically; others are picked per column. When the map doesn't cover the key and every required field, or names a column the sheet doesn't have, the test sync still returns the sheet's columns so the map can be fixed.
- Confirming re-reads the sheet, links it and runs the first sync. A sheet that can't be read or can't be synced as mapped is never linked.
- Links must be `https://docs.google.com/…`: a sheet URL or ID, or a "Publish to web" CSV link.

**Sync** (`livedata/sheets.py`):
- One way: sheet → database. Never writes to the sheet.
- Runs every 15 minutes (`scheduled.yml` → `POST /internal/sync-sheets`) and on "Sync now".
- For each row: required fields present, types valid (`number`, `int`, `date` ISO or `DD/MM/YYYY`, `money` with optional currency symbol), key unique. Bad rows are **skipped** and reported with row number and reason.
- If the sheet can't be read at all (permission, network) → nothing changes; status `failed`; last good data stays. The same when no row in the sheet is valid while the data set has rows (most likely a wrong range or an emptied tab): nothing is removed.
- Cells are read unformatted, so numbers and money arrive as numbers and date cells as Sheets serial dates (converted to ISO), whatever the sheet's locale; text dates still follow the parser rules above.
- A row that is in the sheet but invalid keeps its last good values; only rows missing from the sheet are removed.
- `last_synced_at` moves only when the sheet was read (`ok`, `partial`), so a run of failures shows the data getting stale.
- Diff against current rows → apply adds / changes / removals (removal only for rows missing from a successfully read sheet). Each change → `live_fact_history` with `changed_by = 'sheet_sync'`.
- `sheet_sync_log` row per run: time, counts, errors, status (`ok`, `partial`, `failed`).

**Access:** share the sheet with the service account email (`GOOGLE_SERVICE_ACCOUNT_JSON`), Viewer is enough. Publish-to-web CSV is supported as a fallback (`sheet_id` = CSV URL) but not recommended because anyone with the link can read it.

**Unlink:** source → `manual`; rows stay and become editable.

## 5. Change propagation

When any live value changes (admin edit, CSV import, sheet sync):
1. Placeholders in verified answers render the new value on the next request — no edit needed.
2. `question_groups` whose `latest_log_id` used that fact (`question_log.live_facts_used`) → `latest_answer_stale = true` (admin shows a "stale" badge). Only the fields whose value changed count (`dataset:key:field`; every field of an added or deleted row), and it happens in the same transaction as the row change (`app/repo/live_data.py`), so every write path does it. The next ask of the group clears it.
3. Eval cases with `live_checks` read the current value at run time, so price changes don't break the evaluation.

## 6. Placeholders and tools

- Placeholder syntax and filling: `answer-pipeline.md` §6.
- LLM tools `list_live_datasets`, `get_live_facts`: `answer-pipeline.md` §7.
- SC-3 ensures every price/date/seat number shown came from live data in that request (a tool result, or a placeholder filled in a verified answer).
- Verified-answer templates can't contain literal live values; saving rejects them and suggests placeholders (`answer-pipeline.md` §6).
