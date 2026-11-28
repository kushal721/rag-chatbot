# 0004. LLM self-rated confidence gated at 100, enforced by code safety checks

Date: 2026-11-28 · Status: Accepted

## Context
The product promise is "only answers when it's sure". The owner wants a single, understandable confidence number per answer, set by the LLM, and wants to review everything below 100. LLM self-ratings are not reliably calibrated: a model can say 100 and be wrong, and those answers would never be reviewed.

## Decision
- The LLM returns an integer confidence (0–100) with a strict rubric, plus cited source IDs and the live facts it used.
- Code-level safety checks can only **lower** it: SC-1 citations must exist, SC-2 every number/date/quoted term must appear in cited sources, SC-3 prices/dates/seats must come from live data in this request. SC-4 (user 👎) sends shown answers to review regardless of score.
- Only final confidence = 100 is shown; everything else gets a fallback, and the draft is kept for review.
- The evaluation reports calibration (final and LLM-only) and how many wrong drafts the checks blocked.

## Consequences
- Simple mental model for owners (100 = shown, < 100 = reviewed) with protection against confident-but-wrong answers.
- Lower answer rate than a lenient bot; the review loop and verified answers raise it over time.
- SC-2's text matching needs good normalisation to avoid false failures; tuned with the evaluation.

## Alternatives considered
- Computed confidence from retrieval/reranker scores — more calibrated, but the owner preferred an LLM rating; retrieval scores are still used to skip hopeless questions (`RETRIEVAL_MIN_SIMILARITY`).
- Trusting the LLM rating alone — leaves confident-but-wrong answers unreviewed.
- Separate LLM judge for every answer — doubles cost and latency on a free tier.
