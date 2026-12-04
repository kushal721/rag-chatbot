"""The answer pipeline: steps 0-6 of docs/answer-pipeline.md.

`answer_question` turns one chat message into a `PipelineResult`: the public reply (what
`POST /chat` returns, docs/api.md) plus everything step 7 logs (outcome, confidences, checks,
draft, sources, ...). Confidence, checks, drafts and reasons never leave this module through
the public reply (NFR-6).

The user sees a generated answer only when the final confidence is 100 (AGENTS.md rule 1).
Any provider or database error becomes outcome `error` with the error reply (rule 12).
"""

import logging
import time
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.business import BusinessConfig
from app.clock import Clock
from app.config import Settings
from app.embeddings import Embedder
from app.livedata.service import load_snapshot
from app.livedata.tools import LiveSource, LiveTools
from app.llm import LLM
from app.pipeline.fallback import (
    Reply,
    clarification_reply,
    error_reply,
    fallback_reply,
    find_related,
    limit_reply,
)
from app.pipeline.generate import Context, Generation, LLMAnswer, generate, system_prompt
from app.pipeline.limits import check_limits
from app.pipeline.retrieval import DocumentSource, retrieve_documents
from app.pipeline.safety import CheckResult, SafetyResult, collect_sources, run_checks
from app.pipeline.verified import (
    DirectAnswer,
    VerifiedSelection,
    placeholder_datasets,
    select_verified,
)
from app.privacy import mask
from app.repo import Repos
from app.repo.settings import bot_enabled
from app.repo.verified import RECHECK_MISSING_LIVE_FIELD, VerifiedAnswersRepo

logger = logging.getLogger(__name__)

Outcome = Literal["answered", "verified", "clarified", "fallback", "error", "rate_limited"]
SourceKind = Literal["document", "verified", "live"]

# Verified answers fetched for steps 2 and 3; the most similar are checked first.
VERIFIED_CANDIDATES = 10
SNIPPET_CHARS = 200
VERIFIED_LABEL = "Verified answer"

# question_log.fallback_reason values set here (besides "error:<stage>" for errors).
NO_RELEVANT_CONTEXT = "no_relevant_context"
INVALID_LLM_OUTPUT = "invalid_llm_output"
LOW_CONFIDENCE = "low_confidence"
EMPTY_ANSWER = "empty_answer"
CLARIFICATION_NOT_GROUNDED = "clarification_not_grounded"


@dataclass(frozen=True)
class PublicSource:
    """A source as the chat UI shows it (docs/api.md); no IDs, scores or similarities."""

    kind: SourceKind
    label: str
    page: int | None = None
    snippet: str | None = None
    as_of: date | None = None


@dataclass(frozen=True)
class PipelineDeps:
    repos: Repos
    embedder: Embedder
    llm: LLM
    clock: Clock
    settings: Settings
    business: BusinessConfig
    prompt: str  # system prompt template (generate.load_prompt)


@dataclass(frozen=True)
class PipelineResult:
    """The public reply plus what step 7 logs. Only `public_id`, `reply` and `sources` may be
    returned by a public endpoint."""

    public_id: uuid.UUID
    reply: Reply
    outcome: Outcome
    question_masked: str
    session_id: str
    client_hash: str | None
    created_at: datetime
    latency_ms: int
    sources: tuple[PublicSource, ...] = ()
    embedding: list[float] | None = None  # of question_masked; reused by the group upsert
    llm_confidence: int | None = None
    final_confidence: int | None = None
    checks: tuple[CheckResult, ...] = ()
    reason: str | None = None  # the LLM's reason for its confidence
    draft_answer: str | None = None  # always the LLM's answer, even when not shown
    answer_shown: str | None = None
    log_sources: tuple[dict[str, Any], ...] = ()  # every source in this request, JSON-ready
    live_facts_used: tuple[str, ...] = ()
    fallback_reason: str | None = None
    model: str | None = None


def normalise_question(text: str) -> str:
    """Step 1: trim and collapse whitespace; casing is kept for the LLM."""
    return " ".join(text.split())


def snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0] or flat[:limit]
    return cut.rstrip(" ,;:") + "…"


def _local_date(moment: datetime, tz: tzinfo) -> date:
    return moment.astimezone(tz).date()


# --- Public sources ---------------------------------------------------------------------------


def _live_public(
    sources: Sequence[LiveSource], titles: Mapping[str, str], tz: tzinfo
) -> list[PublicSource]:
    """One entry per data set, dated by its oldest row in this answer."""
    oldest: dict[str, date] = {}
    for s in sources:
        day = _local_date(s.updated_at, tz)
        if s.dataset not in oldest or day < oldest[s.dataset]:
            oldest[s.dataset] = day
    return [PublicSource("live", titles.get(name, name), as_of=day) for name, day in oldest.items()]


def answer_sources(
    cited: Sequence[str],
    context: Context,
    tool_sources: Sequence[LiveSource],
    titles: Mapping[str, str],
    tz: tzinfo,
) -> tuple[PublicSource, ...]:
    """The cited sources of a shown answer, in citation order. A cited verified answer brings
    the live values filled into it, so their "as of" date is shown too."""
    documents = {d.id: d for d in context.documents}
    verified = {v.id for v in context.verified}
    live_all = [*context.live, *tool_sources]
    live_by_id = {s.id: s for s in live_all}

    shown: list[PublicSource] = []
    live: list[LiveSource] = []
    for cid in dict.fromkeys(cited):
        if cid in documents:
            hit = documents[cid].hit
            shown.append(
                PublicSource("document", hit.title, page=hit.page_from, snippet=snippet(hit.text))
            )
        elif cid in verified:
            shown.append(PublicSource("verified", VERIFIED_LABEL))
            live += [s for s in live_all if s.filled_in == cid]
        elif cid in live_by_id:
            live.append(live_by_id[cid])
    return tuple(dict.fromkeys([*shown, *_live_public(live, titles, tz)]))


def direct_sources(
    direct: DirectAnswer, titles: Mapping[str, str], tz: tzinfo
) -> tuple[PublicSource, ...]:
    oldest: dict[str, date] = {}
    for f in direct.rendered.filled:
        name, day = f.placeholder.dataset, _local_date(f.updated_at, tz)
        if name not in oldest or day < oldest[name]:
            oldest[name] = day
    live = [PublicSource("live", titles.get(n, n), as_of=d) for n, d in oldest.items()]
    return (PublicSource("verified", VERIFIED_LABEL), *live)


# --- Logged sources ---------------------------------------------------------------------------


def _document_log(source: DocumentSource) -> dict[str, Any]:
    hit = source.hit
    return {
        "id": source.id,
        "kind": "document",
        "chunk_id": hit.chunk_id,
        "document_id": str(hit.document_id),
        "title": hit.title,
        "page_from": hit.page_from,
        "page_to": hit.page_to,
        "similarity": round(hit.similarity, 4),
    }


def _live_log(source: LiveSource) -> dict[str, Any]:
    return {
        "id": source.id,
        "kind": "live",
        "dataset": source.dataset,
        "key": source.key,
        "values": dict(source.values),
        "updated_at": source.updated_at.isoformat(),
        "filled_in": source.filled_in,
    }


def log_sources(
    documents: Sequence[DocumentSource],
    selection: VerifiedSelection,
    tool_sources: Sequence[LiveSource] = (),
) -> tuple[dict[str, Any], ...]:
    verified = [
        {
            "id": v.id,
            "kind": "verified",
            "verified_answer_id": str(m.answer.id),
            "similarity": round(m.similarity, 4),
        }
        for v, m in zip(selection.context, selection.context_matches, strict=True)
    ]
    live = [_live_log(s) for s in (*selection.live, *tool_sources)]
    return (*(_document_log(d) for d in documents), *verified, *live)


def _direct_log(direct: DirectAnswer) -> tuple[dict[str, Any], ...]:
    return (
        {
            "id": "V1",
            "kind": "verified",
            "verified_answer_id": str(direct.match.answer.id),
            "similarity": round(direct.match.similarity, 4),
        },
    )


# --- Pipeline ---------------------------------------------------------------------------------


async def _dataset_titles(deps: PipelineDeps, names: Collection[str]) -> dict[str, str]:
    """Data set titles for source labels ("Trek prices"); only looked up when needed."""
    if not names:
        return {}
    return {d.name: d.definition.title for d in await deps.repos.live_data.list_datasets()}


async def _flag_recheck(repo: VerifiedAnswersRepo, ids: Sequence[uuid.UUID]) -> None:
    for answer_id in dict.fromkeys(ids):
        await repo.flag_recheck(answer_id, RECHECK_MISSING_LIVE_FIELD)


@dataclass
class _Run:
    """One request: shared fields of the result and the step reached (for error logs)."""

    deps: PipelineDeps
    question: str  # masked and normalised
    session_id: str
    client_hash: str | None
    now: datetime
    started: float
    tz: ZoneInfo
    stage: str = "limits"
    embedding: list[float] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def today(self) -> date:
        return _local_date(self.now, self.tz)

    def finish(self, outcome: Outcome, reply: Reply, **fields: Any) -> PipelineResult:
        return PipelineResult(
            public_id=uuid.uuid4(),
            reply=reply,
            outcome=outcome,
            question_masked=self.question,
            session_id=self.session_id,
            client_hash=self.client_hash,
            created_at=self.now,
            latency_ms=max(0, round((time.perf_counter() - self.started) * 1000)),
            embedding=self.embedding,
            **{**self.extra, **fields},
        )

    async def fallback(
        self, reason: str, *, exclude: Collection[uuid.UUID] = (), **fields: Any
    ) -> PipelineResult:
        deps = self.deps
        if self.embedding is None:  # a fallback always comes after step 1
            raise RuntimeError("fallback before the question was embedded")
        related = await find_related(
            self.question,
            self.embedding,
            verified=deps.repos.verified,
            groups=deps.repos.question_groups,
            today=self.today,
            min_similarity=deps.settings.related_min_similarity,
            exclude=exclude,
        )
        reply = fallback_reply(deps.business, related)
        return self.finish("fallback", reply, fallback_reason=reason, **fields)


async def answer_question(
    question: str, *, session_id: str, client_hash: str | None, deps: PipelineDeps
) -> PipelineResult:
    """Steps 0-6 for one chat message. The caller validates length (422) before this."""
    tz = ZoneInfo(deps.business.timezone)
    run = _Run(
        deps=deps,
        question=normalise_question(mask(question)),
        session_id=session_id,
        client_hash=client_hash,
        now=deps.clock.now(),
        started=time.perf_counter(),
        tz=tz,
    )
    try:
        return await _steps(run)
    except Exception as exc:
        logger.error(
            "answer pipeline failed",
            exc_info=True,
            extra={"stage": run.stage, "error": type(exc).__name__},
        )
        return run.finish("error", error_reply(deps.business), fallback_reason=f"error:{run.stage}")


async def _steps(run: _Run) -> PipelineResult:
    deps, settings, business, repos = run.deps, run.deps.settings, run.deps.business, run.deps.repos

    # Step 0: the bot switched off in Admin → Settings → the fallback with contact details, no
    # provider calls. Not embedded, so it joins no group and the review queue stays clean.
    if not await bot_enabled(repos.settings):
        return run.finish("fallback", fallback_reply(business), fallback_reason="bot_disabled")

    # Step 0: daily limits (validation and masking happened before).
    decision = await check_limits(
        repos.question_log,
        deps.clock,
        tz=run.tz,
        session_id=run.session_id,
        client_hash=run.client_hash,
        max_per_session=settings.max_questions_per_session_per_day,
        max_per_client=settings.max_questions_per_ip_per_day,
    )
    if not decision.allowed:
        return run.finish(
            "rate_limited", limit_reply(business), fallback_reason=f"{decision.exceeded}_limit"
        )

    # Step 1: embed.
    run.stage = "embed"
    [embedding] = await deps.embedder.embed([run.question], "query")
    run.embedding = list(embedding)

    # Step 2: verified answer, direct match (and the verified part of step 3).
    run.stage = "verified"
    matches = await repos.verified.search(run.embedding, today=run.today, limit=VERIFIED_CANDIDATES)
    snapshot = await load_snapshot(
        repos.live_data, placeholder_datasets([m.answer.answer_template for m in matches])
    )
    selection = select_verified(
        run.question,
        matches,
        snapshot,
        entities=business.entities,
        direct_threshold=settings.verified_direct_threshold,
        context_threshold=settings.verified_context_threshold,
        tz=run.tz,
    )
    await _flag_recheck(repos.verified, selection.recheck)
    if selection.direct is not None:
        direct = selection.direct
        text = direct.rendered.text
        filled = direct.rendered.filled
        titles = await _dataset_titles(deps, [f.placeholder.dataset for f in filled])
        return run.finish(
            "verified",
            Reply("verified", text),
            sources=direct_sources(direct, titles, run.tz),
            final_confidence=100,
            answer_shown=text,
            log_sources=_direct_log(direct),
            live_facts_used=tuple(
                dict.fromkeys(f.placeholder.fact_id for f in direct.rendered.filled)
            ),
        )

    # Step 3: retrieve documents; skip the LLM when nothing is relevant.
    run.stage = "retrieve"
    retrieval = await retrieve_documents(
        run.question,
        run.embedding,
        repo=repos.retrieval,
        today=run.today,
        candidates=settings.retrieval_candidates,
        top_k=settings.retrieval_top_k,
    )
    run.extra["log_sources"] = log_sources(retrieval.sources, selection)
    best = retrieval.best_similarity
    if (best is None or best < settings.retrieval_min_similarity) and not selection.context:
        return await run.fallback(NO_RELEVANT_CONTEXT, exclude=selection.recheck)

    # Step 4: generate.
    run.stage = "generate"
    context = Context(retrieval.sources, selection.context, selection.live)
    tools = LiveTools(repos.live_data, run.tz, first_id=len(selection.live) + 1)
    generation = await generate(
        run.question,
        context,
        llm=deps.llm,
        tools=tools,
        system=system_prompt(deps.prompt, business, run.now),
        business=business,
        max_tool_rounds=settings.llm_max_tool_rounds,
    )
    run.extra["model"] = generation.model
    run.extra["log_sources"] = log_sources(retrieval.sources, selection, generation.live_sources)
    output = generation.output
    if output is None:
        return await run.fallback(
            INVALID_LLM_OUTPUT, exclude=selection.recheck, draft_answer=generation.raw
        )

    # Step 5: safety checks.
    run.stage = "checks"
    safety = _check(run, output, context, generation, live_used=bool(selection.live))
    run.extra |= {
        "llm_confidence": output.confidence,
        "final_confidence": safety.final_confidence,
        "checks": safety.checks,
        "reason": output.reason or None,
        "draft_answer": output.answer or output.clarifying_question,
        "live_facts_used": tuple(generation.live_facts_used),
    }

    # Step 6: respond.
    run.stage = "respond"
    if output.needs_clarification:
        question = output.clarifying_question or ""
        if safety.clarification_ok:
            reply = clarification_reply(question)
            return run.finish("clarified", reply, answer_shown=reply.message)
        return await run.fallback(CLARIFICATION_NOT_GROUNDED, exclude=selection.recheck)
    if safety.final_confidence < 100:
        return await run.fallback(LOW_CONFIDENCE, exclude=selection.recheck)
    if not output.answer.strip():
        return await run.fallback(EMPTY_ANSWER, exclude=selection.recheck)

    live = [*context.live, *generation.live_sources]
    cited_live = {s.dataset for s in live if s.filled_in is not None}
    titles = await _dataset_titles(deps, cited_live)
    sources = answer_sources(output.cited_sources, context, generation.live_sources, titles, run.tz)
    return run.finish(
        "answered",
        Reply("answer", output.answer.strip()),
        sources=sources,
        answer_shown=output.answer.strip(),
    )


def _check(
    run: _Run, output: LLMAnswer, context: Context, generation: Generation, *, live_used: bool
) -> SafetyResult:
    texts, live = collect_sources(context, generation.live_sources, run.tz)
    return run_checks(
        question=run.question,
        answer=output.answer,
        confidence=output.confidence,
        cited_sources=output.cited_sources,
        clarifying_question=output.clarifying_question if output.needs_clarification else None,
        source_texts=texts,
        live=live,
        live_used=live_used or generation.tool_rounds > 0,
        triggers=run.deps.business.live_field_triggers,
    )
