# 0007. Question groups (ask count + latest answer) plus an append-only raw log

Date: 2026-11-28 · Status: Accepted

## Context
The owner wants to see which questions are asked most, with the latest answer and confidence for each, to prioritise review. Reports also need history by period, which a "latest only" row can't provide.

## Decision
- `question_groups`: one row per question meaning — joined when embedding similarity ≥ `GROUP_SIMILARITY_THRESHOLD` (0.75 after calibration) — with `ask_count`, first/last asked, and **latest** answer, confidence and outcome. Review status and flags live here.
- `question_log`: every question, append-only (masked), with full detail; deleted after `LOG_RETENTION_DAYS` while groups keep their counts.
- Review queue = groups with latest confidence < 100, sorted by `ask_count`.

## Consequences
- Prioritisation is a single indexed query; reports for any period come from the log.
- Grouping by similarity can occasionally merge two different questions or split one; admins can edit canonical text, and the threshold is tunable.
- Groups are compared against their canonical question's embedding, so a group's meaning doesn't drift.

## Alternatives considered
- Exact-text counting — misses rewordings ("ABC price?" vs "how much is annapurna base camp").
- Clustering in batch jobs — better clusters, but counts wouldn't be live.
