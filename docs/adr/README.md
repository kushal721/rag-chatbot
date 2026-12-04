# Architecture Decision Records

One short file per significant decision. Never rewrite an accepted decision; add a new ADR that supersedes it.

| # | Decision | Status |
|---|---|---|
| [0001](0001-fastapi-on-render.md) | FastAPI backend on Render's free tier | Accepted |
| [0002](0002-llm-behind-one-module.md) | LLM behind one module; Groq default, Gemini fallback | Accepted |
| [0003](0003-gemini-embeddings-pgvector-hybrid.md) | Gemini embeddings + pgvector hybrid search in Supabase | Accepted |
| [0004](0004-confidence-gate-with-safety-checks.md) | LLM confidence gated at 100, enforced by code safety checks | Accepted |
| [0005](0005-verified-answers-separate-versioned.md) | Verified answers: separate, versioned, checked alongside documents | Accepted |
| [0006](0006-live-data-table-with-optional-sheet.md) | Live data in DB; admin table first; optional one-way sheet sync | Accepted |
| [0007](0007-question-groups-and-raw-log.md) | Question groups with ask count + append-only raw log | Accepted |
| [0008](0008-entity-guard-for-similarity-matches.md) | Entity guard on verified-answer matches and question grouping | Accepted |
| [0009](0009-automatic-llm-fallback.md) | Automatic fallback to a second LLM provider (extends 0002) | Accepted |
| [0010](0010-public-view-only-admin-demo.md) | Public view-only admin demo with sample data; editing needs sign-in | Accepted; sample data now only when 0011 is off |
| [0011](0011-public-read-only-admin-with-real-data.md) | `ADMIN_PUBLIC_READ`: signed-out admin reads the real data; changes need sign-in | Accepted |

Plain parameterised SQL with psycopg (no ORM) is a project convention stated in `AGENTS.md`.

## Template

```markdown
# NNNN. Title
Date: YYYY-MM-DD · Status: Proposed | Accepted | Superseded by NNNN
## Context
## Decision
## Consequences
## Alternatives considered
```
