# 0011. Public read-only admin with real data

Date: 2026-12-04 · Status: Accepted (supersedes the sample-data part of 0010)

## Context
ADR-0010 made the signed-out admin a view-only demo filled with sample data, so no visitor's question was ever public. In practice that hides the most convincing part of the portfolio: a visitor asks something in the chat, opens `/admin`, and doesn't find their question. The business is fictional, emails and phone numbers are masked before anything is stored (`app/privacy.py`), and the chat shows a privacy notice. The owner asked for the public admin to show the real data, read-only.

## Decision
- New setting `ADMIN_PUBLIC_READ` (default `false`). When `true`, every admin `GET` route answers without a token: the question log, groups with drafts and confidence, verified answers, live data, documents, reports and insights. Every change (`POST`, `PUT`, `PATCH`, `DELETE`) still needs the admin token, and a test walks every admin route to prove it.
- `GET /admin/access` (no token) → `{public_read}` tells the web app which mode to use. Signed out, it reads the real API when this is on, and falls back to the sample data (ADR-0010) when it's off or the API can't be reached.
- New `GET /admin/questions` and an **All questions** page list every logged question with its guest id (the chat's random per-browser session id; visitors don't sign in), what the visitor saw, the draft kept back and both confidences.
- AGENTS.md rule 4 now reads "never returned by public endpoints, except admin reads when `ADMIN_PUBLIC_READ` is on". FR-23 and FR-24 are updated to match.
- The chat's privacy notice must say questions may be shown publicly when this is on. A deployment for a real business keeps it `false`.

## Consequences
- Anyone with the link can read every visitor's (masked) question, drafts, confidence and safety-check results. Masking doesn't catch names or other personal details typed into the chat; that is accepted for the fictional demo only.
- The admin web app waits for `/admin/access` before showing a signed-out page (a short "Opening admin…").
- No new rate limit on public reads: the routes are paged (20 per page), and the host's limits apply.

## Alternatives considered
- **Keep sample data (ADR-0010):** safe, but visitors can't see their own question arrive.
- **Real questions without drafts or confidence:** hides the part that shows how the confidence gate works.
- **Per-visitor view (only your own guest id):** private, but the reviewer can't see the whole workflow (grouping, ask counts, review queue).
