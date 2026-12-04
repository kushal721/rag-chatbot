# 0010. Public view-only admin demo with sample data

Date: 2026-12-03 · Status: Accepted; partly superseded by [0011](0011-public-read-only-admin-with-real-data.md) (with `ADMIN_PUBLIC_READ` on, signed-out pages show the real data)

## Context
This is a portfolio project: anyone visiting should be able to see how the owner's side works (the review queue, drafts with their confidence and safety checks, verified answers with versions, live data, documents) without a password. AGENTS.md rule 4 says confidence, drafts and logs are never returned by public endpoints, and FR-24 puts every `/admin/*` API route behind the admin token. Visitors' questions can hold personal details that masking doesn't catch (names, health conditions, travel dates), so showing real logs to the public is not acceptable, even for a demo business.

## Decision
- The admin web app at `/admin` is public. Signed out, it is a **view-only demo**: every page is filled with fictional sample data shipped in the web bundle (`web/src/admin/demo.ts`), and every edit control is disabled. A banner says so and links to sign-in.
- Live data and documents in the demo come from the same files the API loads (`data/seed/*.csv`, `data/seed/live_datasets.yaml`, `data/sample-docs/*.md`), so the demo matches what the bot knows. Review-queue items and verified answers are written by hand and are fictional.
- `/admin/login` signs in with `ADMIN_PASSWORD` through `POST /admin/login` (FR-24). Signed in, the edit controls work. The token is kept in `sessionStorage` and dropped at its `exp`.
- No API rule changes: every `/admin/*` API route still needs the token, and no public endpoint returns confidence, drafts or logs. The demo never calls an admin API.
- Until the admin APIs exist (#22–#26), a signed-in admin edits the sample data in the browser tab, following the API's rules (approval creates verified answer v1, an edit adds a version, live values must be placeholders, sheet-linked rows are read-only). Each page switches to the real API when its issue lands; signed out stays on sample data. The review queue and group pages use the API since #22, verified answers since #23, documents since #24 (upload and retire; signed out, the documents list is read from `data/sample-docs/`), live data since #25 (rows, history, CSV import and export) and the Google Sheet link since #26 (test sync, link, sync now, sync log, unlink; signed out, the sheet-linked sample data set shows an illustrative link and sync log).

## Consequences
- Visitors see the whole workflow, including drafts, confidence and failed safety checks, without any real question being exposed.
- The sample data has to keep matching the API's shapes (`web/src/admin/types.ts` follows `docs/api.md`).
- Sample data adds about 10 kB to the web bundle.
- Disabled buttons are a UI convenience only: the API, not the web app, is what refuses edits without a token.

## Alternatives considered
- **Real data, read-only, for everyone:** shows real visitor questions, drafts and confidence publicly; breaks rule 4 and FR-24 and risks leaking personal details.
- **Public read-only API for safe data only** (verified answers and live data, which the bot shows anyway): possible later, but it doesn't show the review queue, which is the most interesting part.
- **Admin behind the password only:** keeps the owner's side invisible to portfolio visitors.
