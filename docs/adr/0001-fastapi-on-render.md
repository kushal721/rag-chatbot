# 0001. FastAPI backend hosted on Render's free tier

Date: 2026-11-28 · Status: Accepted

## Context
We need an HTTPS API for the chat and admin apps, async calls to LLM and embedding APIs, document parsing in Python, and $0 hosting (NFR-1). The developer knows Python.

## Decision
Python 3.12 + FastAPI, deployed as a Render free web service.

## Consequences
- Async I/O and pydantic validation out of the box; automatic OpenAPI docs at `/docs`.
- Render free instances sleep after 15 minutes idle; first request after sleep is slow. Mitigation: scheduled jobs include a wake-up call; logging runs in a background task so answers return fast.
- Filesystem is ephemeral: uploaded documents are parsed in memory and stored in the database, never on disk.
- Background tasks die if the instance restarts mid-task; acceptable for a demo. A paying client should get a paid instance or a job queue.

## Alternatives considered
- Node/Express — fine, but Python suits the data/AI work and the developer's strengths.
- Serverless functions (Vercel) — short timeouts make ingestion and the tool-calling loop fragile.
- Railway / Fly.io — free allowances change often; Render's free web service is simpler to explain.
