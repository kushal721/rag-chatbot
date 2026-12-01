# 0008. Entity guard on verified-answer matches and question grouping

Date: 2026-11-28 · Status: Accepted · Supplements 0005 and 0007

## Context
Direct verified answers (ADR-0005) and question groups (ADR-0007) rely only on embedding similarity. For a trekking business, many questions share a template and differ only in the trek, permit or offer: "How much is the ABC trek?" vs "How much is the EBC trek?". These pairs embed almost identically, often above the direct threshold (measured: up to 0.822, threshold 0.80; `answer-pipeline.md` §2.1). A direct match skips the LLM and the safety checks, so the bot could confidently give the ABC answer to an EBC question. Grouping would merge both questions, mixing their ask counts and showing the wrong latest answer in the review queue. Raising the thresholds doesn't fix this, because these pairs score as high as genuine paraphrases.

## Decision
- A pure function (`pipeline/entities.py`) extracts known entities from a question using a configured alias list (`entities` in `app/business.json`) and compares two questions: `same`, `subset` (one side names none) or `conflict`.
- A verified answer is returned directly only on `same`. `subset` can be a context source for the LLM; `conflict` is never used.
- A question joins a group only on `same`.
- The guard can only prevent a match, never create one. Similarity thresholds still apply.
- Full rules: `docs/answer-pipeline.md` §9.

## Consequences
- Removes the most likely confident-but-wrong path, which also bypasses the safety checks.
- Adds an alias list to maintain. A missing alias brings back the old behaviour for that name, so the runbook covers it and eval cases test different-trek pairs.
- Slightly more groups and fewer direct hits for questions that mix a named and an unnamed form. Those still get answered via the LLM path.

## Alternatives considered
- Higher thresholds: don't separate same-template pairs, and lower the answer rate for real paraphrases.
- Asking an LLM whether two questions mean the same thing: extra cost and latency on every direct match, and not deterministic or unit-testable.
- Separate verified answers per entity enforced only by review: depends on admins noticing, and a single wrong direct answer is already harmful.
