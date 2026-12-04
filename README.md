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

`/admin` is public and **read-only** when signed out: the real questions and data with `ADMIN_PUBLIC_READ=true` (ADR-0011), otherwise fictional sample data. Signing in with `ADMIN_PASSWORD` turns editing on. It opens on **Start here**, which explains the workflow and each tab; every page starts with what it is and what to do there.

| Menu | Page (API name) | What the owner does there |
|---|---|---|
| Questions | All questions | Every question asked, newest first, with the guest id, what the visitor saw, the draft held back and the confidence; one guest's conversation |
| Questions | To review (review queue) | Unanswered questions most asked first, 👎 answers, approved answers to re-check; see the draft, its confidence, the model's reason and every safety check; approve (live values become placeholders), mark out of scope or docs missing, set a topic |
| What the bot knows | Approved answers (verified answers) | Version history, live preview, edit (a new version), retire |
| What the bot knows | Live data | Prices, departures, fees, offers and the deposit with typed validation and change history; CSV import/export; link a Google Sheet (synced every 15 minutes) |
| What the bot knows | Website | The site's address and paths to skip (e.g. `/finance`); crawl now or nightly; pages read, skipped (with the reason) and removed |
| What the bot knows | Documents | Upload a new version (re-indexed; linked approved answers flagged for re-check), retire |
| Results | Reports | Real questions for a date range or the last N questions (Markdown/CSV export), and the accuracy test runs |
| Results | Insights | Top questions and trends, unmet demand, topics, busiest hours, weekly fallback rate |
| Setup | Settings | Switch the bot off (everyone gets the contact details) |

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
