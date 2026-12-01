# 0005. Verified answers in a separate, versioned store checked alongside documents

Date: 2026-11-28 · Status: Accepted

## Context
Owners fix unanswered questions by approving answers. These must be reliable, auditable ("what did the bot say in January?"), and must not silently go out of date when documents or prices change.

## Decision
- `verified_answers` is its own table. Edits insert a new version; the old row becomes `superseded`. Nothing is overwritten.
- Every question searches verified answers **and** documents: a strong match (≥ `VERIFIED_DIRECT_THRESHOLD`, 0.80 after calibration) is returned directly; medium matches (from `VERIFIED_CONTEXT_THRESHOLD`, 0.65) are given to the LLM as top-priority sources that win on conflict.
- Changing facts are written as placeholders (`{dataset.field:key}`) filled from live data at answer time.
- Verified answers are flagged for re-check when a linked document is updated, the `review_by` date passes, or a placeholder can't be resolved.

## Consequences
- Fast, free, exact answers for the most common questions (no LLM call on direct matches).
- Full history for audits and disputes.
- Two knowledge sources must stay in sync; the re-check flags and admin queue handle this.

## Alternatives considered
- Only adding answers into documents — slower to take effect and no exact control over wording.
- A single `answer` column on question groups — loses history and can't be versioned or retired.
