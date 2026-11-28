# 0006. Live data in the database, admin table first, optional one-way Google Sheet sync

Date: 2026-11-28 · Status: Accepted

## Context
Prices, departures, seats and offers change often. In documents or approved answers they go stale and produce confidently wrong answers. Owners want to edit them easily; some already keep them in a spreadsheet.

## Decision
- `live_facts` in Postgres is the only source the bot reads, via LLM tools and placeholders.
- Each data set is either `manual` (edited on the admin page) or `sheet` (synced one way from a Google Sheet every 15 minutes, read-only in admin).
- Sync validates rows, skips bad ones with a report, keeps last good data on failure, and logs every run and change.
- SC-3 requires every price/date/seat number shown to come from live data in that request.

## Consequences
- One change updates every answer instantly; documents stay descriptive.
- No edit conflicts, because a data set has exactly one editable source.
- The sheet path adds the Google Sheets API and a service account; it stays optional.

## Alternatives considered
- Spreadsheet as the primary store — no constraints, depends on Google availability at answer time.
- Two-way sync — conflict handling is complex for little benefit.
- Prices inside documents — the problem we're avoiding.
