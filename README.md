# RAG Chatbot with Accuracy Report

A document Q&A chatbot that **only answers when it's sure** — and tells the business what its customers are really asking.

> Demo business: *Yeti Ridge Treks* (fictional Kathmandu trekking agency).
> 🎥 Demo video: _coming soon_ ([script](docs/demo-video.md)) · 💬 Try it: _coming soon_ · 🔧 Admin demo: `/admin` on the site, view-only without signing in · 📊 Latest evaluation: _coming soon_

[![CI](https://github.com/kushal721/rag-chatbot/actions/workflows/ci.yml/badge.svg)](https://github.com/kushal721/rag-chatbot/actions/workflows/ci.yml)

## What makes it different

- **Answers only at confidence 100.** The LLM rates every answer; code-level safety checks can only lower that score (sources must be cited, every number must appear in a source, prices and dates must come from live data). Anything less → a helpful fallback, never a guess.
- **Every answer shows its source** — document, page and passage.
- **Learns from what it can't answer.** Every question is logged (privately), grouped by meaning with an **ask count**, and the owner reviews unanswered ones most-asked first. Approved answers become **verified answers** that the bot checks alongside the documents.
- **Live data that's always current.** Prices, departure dates and seats live in an admin table — or a linked Google Sheet — so changing a price once updates every answer.
- **Measured accuracy.** An evaluation set scores *correct / safe fallback / wrong*, plus calibration (how often a "100" was actually right). Live reports by period or per N questions.
- **Business insights:** top questions, trends, and unmet demand ("40 people asked about Mustang treks").

## How it works

```
Question ─► verified answer strong match? ── yes ─► fill live placeholders ─► answer
              │ no
              ▼
   hybrid search (documents) + medium verified matches + live-data tools
              ▼
   LLM ─► JSON {answer, confidence, cited_sources, used_live_facts}
              ▼
   safety checks SC-1..SC-4 (can only lower confidence)
              ▼
   confidence 100 ─► answer + sources         below 100 ─► fallback / clarifying question
              │                                        │
              └──────────► hidden log + question groups (ask_count, latest answer & confidence)
                                         ▼
                          admin review queue ─► verified answers ─► evaluation set
```

Full spec: [docs/answer-pipeline.md](docs/answer-pipeline.md).

![Architecture: the React site and admin on Vercel call the FastAPI service on Render, which uses Supabase Postgres with pgvector, Gemini embeddings, a Groq or Gemini LLM and an optional Google Sheet; GitHub Actions runs the scheduled jobs and the evaluation](docs/architecture.svg)

## What's in the admin

`/admin` is a public, **view-only demo** with fictional sample data; signing in with `ADMIN_PASSWORD` turns editing on.

| Page | What the owner does there |
|---|---|
| Review queue | Unanswered questions most asked first, 👎 answers, verified answers to re-check; see the draft, its confidence, the model's reason and every safety check; approve (live values become placeholders), mark out of scope or docs missing, set a topic |
| Verified answers | Version history, live preview, edit (a new version), retire |
| Live data | Prices, departures, fees and offers with typed validation and change history; CSV import/export; link a Google Sheet (synced every 15 minutes) |
| Documents | Upload a new version (re-indexed; linked verified answers flagged for re-check), retire |
| Reports | Live report for a date range or the last N questions (Markdown/CSV export) and the evaluation runs |
| Insights | Top questions and trends, unmet demand, topics, busiest hours, weekly fallback rate |
| Settings | Switch the bot off (everyone gets the contact details) |

## Accuracy evaluation

71 test questions with known answers (`data/seed/eval_cases.yaml`) run through the real pipeline against a **separate test database** with a fixed clock, graded *correct / safe fallback / wrong*:

```bash
python -m app.reports.eval_runner --prepare     # migrate, empty and reseed the test database
python -m app.reports.eval_runner --publish     # run, write reports/eval-YYYY-MM-DD.md, show it in the admin
```

GitHub Actions runs it weekly (`eval.yml`). See [docs/accuracy-reports.md](docs/accuracy-reports.md).

## Tech stack

Python 3.12 · FastAPI · Supabase Postgres + pgvector + full-text search · Gemini embeddings · Groq / Gemini LLM · Google Sheets API · React + Vite + TypeScript · Render · Vercel · GitHub Actions · pytest · ruff · mypy

## Quick start

```bash
git clone https://github.com/kushal721/rag-chatbot.git && cd rag-chatbot
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # fill in keys — docs/setup.md
python scripts/migrate.py
python scripts/ingest.py data/sample-docs              # index the demo documents
python scripts/seed_live_data.py data/seed             # load demo prices/departures
uvicorn app.main:app --reload
pytest                                                 # database tests need TEST_DATABASE_URL
cd web && npm install && npm run dev                   # site on :5173, admin on :5173/admin
```

## Documentation

| Doc | Inside |
|---|---|
| [Requirements](docs/requirements.md) | FR/NFR with acceptance criteria |
| [Answer pipeline](docs/answer-pipeline.md) | Confidence, safety checks, fallback, logging — the core |
| [Architecture](docs/architecture.md) | Components and data model |
| [Live data](docs/live-data.md) | Admin table + linked Google Sheet |
| [Accuracy reports](docs/accuracy-reports.md) | Evaluation and live reports |
| [API](docs/api.md) | Public, admin and internal endpoints |
| [Setup](docs/setup.md) · [Testing](docs/testing.md) · [Runbook](docs/runbook.md) | Operations |
| [Decisions](docs/adr/) | Architecture decision records |

## Status

[Backlog](docs/backlog.md) · [Changelog](CHANGELOG.md)

## License

MIT — built by [Kushal Bhatta](https://github.com/kushal721).
