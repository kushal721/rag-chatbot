# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) · Versioning: [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Project skeleton per `AGENTS.md` layout, typed settings for every `.env.example` variable (production start fails on missing secrets), `GET /health`, pinned dependencies (#1)
- Project documentation: requirements, answer pipeline, architecture and data model, live data, accuracy reports, API, setup, testing, runbook, answer prompt, ADRs 0001–0007
- AI agent rules (`AGENTS.md`), contributing guide, issue and PR templates
- CI, scheduled jobs and evaluation workflows
- Demo business config, live-data seed CSVs, sample-document plan, example evaluation cases
- ADR-0008 entity guard: verified answers are returned directly, and questions grouped, only when they name the same trek/permit/offer (`answer-pipeline.md` §9; `entities` in `business.json`)
- Per-client rate limit (`MAX_QUESTIONS_PER_IP_PER_DAY`, HMAC-hashed IP in `question_log.client_hash`) and admin login throttle (`answer-pipeline.md` §10)
- Threshold calibration procedure (`answer-pipeline.md` §2.1, issue #10)

- Database schema `001_init.sql` (all tables, HNSW + GIN indexes, constraints), `scripts/migrate.py` with checksum-protected `schema_migrations`, async connection pool (Supabase pooler safe), repo pattern with `SettingsRepo` and `FakeRepo`; CI runs database tests against a Postgres + pgvector service (#2)
- Business config loader (`app/business.py`): validates `business.json` at startup incl. entity aliases (no alias on two entities), SC-3 triggers (no generic words), template placeholders and time zone (#3)
- Privacy masking (`privacy.mask()`: emails, Nepali and international phones; prices, dates and altitudes untouched), client hashing (HMAC of IP), daily question limits per session and per client counted from `question_log` in Kathmandu days, injectable clock (#4)

### Changed
- Ruff now enforces no `print()` (`T20`); CI `web` job detects `web/` in a step (job-level `hashFiles` is not supported) (#1)
- Verified-answer templates can't contain literal prices, fees, dates, seat counts, discounts or current live values; approve auto-converts them to placeholders, anything left → 422
- Placeholders in verified answers used as LLM context are filled first and each value becomes an `L#` source accepted by SC-3
- SC-3 live-question detection uses specific `live_field_triggers` phrases instead of generic `live_field_keywords` ("available", "date", "offer" removed)
- Evaluation runs only against `TEST_DATABASE_URL` (no fallback to production) with `--prepare` to migrate, wipe and reseed; one run at a time; workflow input no longer interpolated into the shell script

<!--
Categories: Added, Changed, Deprecated, Removed, Fixed, Security.

## [0.1.0] - YYYY-MM-DD
### Added
- Project skeleton with green CI (#1)
-->
