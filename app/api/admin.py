"""Admin endpoints under /admin/* (docs/api.md); all require an admin token.

`login_router` holds POST /admin/login, the only admin route without a token. Every other
admin route goes on `router`, whose `require_admin` dependency answers 401 without a valid
`Authorization: Bearer <token>`.
"""

import asyncio
import builtins
import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, ValidationError

from app.auth import LoginThrottle, issue_token, password_matches, verify_token
from app.business import BusinessConfig
from app.config import Settings
from app.embeddings import Embedder, EmbeddingError
from app.ingest import website
from app.ingest.crawl import CrawlError
from app.ingest.index import IngestError, ingest_document
from app.ingest.parse import FrontMatter
from app.pipeline import review
from app.pipeline.verified import TemplateIssue
from app.privacy import client_hash, mask
from app.repo import Repos
from app.repo.documents import DocumentRecord
from app.repo.eval_runs import EvalRun, case_label
from app.repo.question_log import QuestionFilter
from app.repo.review import AlreadyApprovedError, GroupDetail
from app.repo.settings import BOT_ENABLED, bot_enabled
from app.repo.verified import NotActiveError, Revision, VerifiedAnswer
from app.reports import insights, live_report
from app.reports.grading import changes

logger = logging.getLogger(__name__)

NOT_CONFIGURED = "Admin is not configured on this server."
_bearer = HTTPBearer(auto_error=False)


def login_throttle(settings: Settings) -> LoginThrottle:
    return LoginThrottle(
        settings.admin_login_max_attempts,
        timedelta(minutes=settings.admin_login_window_minutes),
    )


def _secrets(settings: Settings) -> tuple[str, str] | None:
    if settings.admin_password is None or settings.admin_token_secret is None:
        return None
    return (
        settings.admin_password.get_secret_value(),
        settings.admin_token_secret.get_secret_value(),
    )


def _client_key(request: Request, settings: Settings) -> str:
    """Throttle key: the HMAC of the client IP when CLIENT_HASH_SECRET is set (as in logs),
    else the IP itself, kept only in memory and never logged."""
    ip = request.client.host if request.client else "unknown"
    if settings.client_hash_secret is None:
        return ip
    return client_hash(ip, settings.client_hash_secret.get_secret_value())


READ_METHODS = frozenset({"GET", "HEAD"})


async def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """The admin token, except for reads when ADMIN_PUBLIC_READ is on (ADR-0011)."""
    settings: Settings = request.app.state.settings
    if settings.admin_public_read and request.method in READ_METHODS:
        return
    secrets = _secrets(settings)
    if secrets is None:
        raise HTTPException(503, NOT_CONFIGURED)
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not verify_token(credentials.credentials, secrets[1], request.app.state.clock.now())
    ):
        raise HTTPException(
            401, "Sign in again.", headers={"WWW-Authenticate": 'Bearer realm="admin"'}
        )


login_router = APIRouter(prefix="/admin", tags=["admin"])
router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class LoginResponse(BaseModel):
    token: str


@login_router.post("/login")
async def login(body: LoginRequest, request: Request) -> LoginResponse:
    settings: Settings = request.app.state.settings
    secrets = _secrets(settings)
    if secrets is None:
        raise HTTPException(503, NOT_CONFIGURED)
    password, token_secret = secrets
    throttle: LoginThrottle = request.app.state.login_throttle
    now = request.app.state.clock.now()
    key = _client_key(request, settings)

    wait = throttle.retry_after(key, now)
    if wait is not None:
        raise HTTPException(
            429,
            "Too many failed sign-in attempts. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    if not password_matches(body.password, password):
        throttle.record_failure(key, now)
        # The client hash only: never the IP or the password tried.
        logger.warning(
            "admin login failed",
            extra={"client_hash": key if settings.client_hash_secret is not None else None},
        )
        raise HTTPException(401, "Wrong password.")
    throttle.reset(key)
    issued = issue_token(token_secret, now, settings.admin_token_hours)
    logger.info("admin login", extra={"expires_at": issued.expires_at.isoformat()})
    return LoginResponse(token=issued.token)


class AccessOut(BaseModel):
    public_read: bool


@login_router.get("/access")
async def access(request: Request) -> AccessOut:
    """Whether admin pages can be read without signing in (ADR-0011)."""
    settings: Settings = request.app.state.settings
    return AccessOut(public_read=settings.admin_public_read)


# --- Review queue and actions (#22; FR-10, FR-11) ------------------------------------------

PAGE_SIZE = 20
RECENT_QUESTIONS = 20


def _repos(request: Request) -> Repos:
    repos: Repos | None = request.app.state.repos
    if repos is None:
        raise HTTPException(503, "No database is configured on this server (DATABASE_URL).")
    return repos


class QueueItemOut(BaseModel):
    id: uuid.UUID
    canonical_question: str
    topic: str | None
    ask_count: int
    first_asked: datetime
    last_asked: datetime
    review_status: str
    flags: list[str]
    admin_note: str | None
    latest_confidence: int | None
    latest_outcome: str | None
    fallback_reason: str | None


class RecheckItemOut(BaseModel):
    verified_answer_id: uuid.UUID
    question: str
    version: int
    group_id: uuid.UUID | None
    reason: str  # recheck_reason, or "review_by passed"
    review_by: date | None


ReviewListName = Literal["unanswered", "thumbs_down", "recheck"]


class ReviewPage(BaseModel):
    list: ReviewListName
    page: int
    page_size: int
    total: int
    items: builtins.list[QueueItemOut] | builtins.list[RecheckItemOut]  # `list` is a field


def _today(request: Request) -> date:
    business: BusinessConfig = request.app.state.business
    now: datetime = request.app.state.clock.now()
    return now.astimezone(ZoneInfo(business.timezone)).date()


@router.get("/review")
async def review_queue(
    request: Request,
    list_: Annotated[ReviewListName, Query(alias="list")] = "unanswered",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> ReviewPage:
    repos = _repos(request)
    offset = (page - 1) * PAGE_SIZE
    if list_ == "recheck":
        rechecks, total = await repos.review.recheck(
            today=_today(request), limit=PAGE_SIZE, offset=offset
        )
        items: list[QueueItemOut] | list[RecheckItemOut] = [
            RecheckItemOut(
                verified_answer_id=r.verified_answer_id,
                question=r.question,
                version=r.version,
                group_id=r.group_id,
                reason=r.recheck_reason
                or ("needs re-check" if r.needs_recheck else "review_by passed"),
                review_by=r.review_by,
            )
            for r in rechecks
        ]
    else:
        groups, total = await repos.review.groups(list_, limit=PAGE_SIZE, offset=offset)
        items = [QueueItemOut(**{**g.__dict__, "flags": list(g.flags)}) for g in groups]
    return ReviewPage(list=list_, page=page, page_size=PAGE_SIZE, total=total, items=items)


class CheckOut(BaseModel):
    name: str
    passed: bool
    cap: int | None
    detail: str | None


class LatestOut(BaseModel):
    asked_at: datetime
    answer: str | None  # the draft (always saved), else the answer shown
    outcome: str
    llm_confidence: int | None
    confidence: int | None  # final, after the safety checks
    reason: str | None  # the LLM's reason for its confidence
    checks: list[CheckOut]
    sources: list[dict[str, Any]]
    live_facts_used: list[str]
    fallback_reason: str | None
    model: str | None
    stale: bool  # a live value it used has changed since


class AskedOut(BaseModel):
    asked_at: datetime
    question: str
    outcome: str
    confidence: int | None


class GroupOut(BaseModel):
    id: uuid.UUID
    canonical_question: str
    topic: str | None
    ask_count: int
    first_asked: datetime
    last_asked: datetime
    review_status: str
    flags: list[str]
    admin_note: str | None
    verified_answer_id: uuid.UUID | None
    latest: LatestOut | None
    recent_questions: list[AskedOut]


def _checks(raw: Mapping[str, Any] | None) -> tuple[str | None, list[CheckOut]]:
    if not raw:
        return None, []
    results = [CheckOut.model_validate(r) for r in raw.get("results", [])]
    reason = raw.get("llm_reason")
    return (reason if isinstance(reason, str) else None), results


def _group_out(detail: GroupDetail) -> GroupOut:
    g, log = detail.group, detail.latest
    latest = None
    if log is not None:
        reason, checks = _checks(log.checks)
        latest = LatestOut(
            asked_at=log.created_at,
            answer=log.draft_answer or log.answer_shown,
            outcome=log.outcome,
            llm_confidence=log.llm_confidence,
            confidence=log.final_confidence,
            reason=reason,
            checks=checks,
            sources=[dict(s) for s in log.sources],
            live_facts_used=list(log.live_facts_used),
            fallback_reason=log.fallback_reason,
            model=log.model,
            stale=g.latest_answer_stale,
        )
    return GroupOut(
        id=g.id,
        canonical_question=g.canonical_question,
        topic=g.topic,
        ask_count=g.ask_count,
        first_asked=g.first_asked,
        last_asked=g.last_asked,
        review_status=g.review_status,
        flags=list(g.flags),
        admin_note=g.admin_note,
        verified_answer_id=g.verified_answer_id,
        latest=latest,
        recent_questions=[AskedOut(**a.__dict__) for a in detail.recent],
    )


async def _detail(repos: Repos, group_id: uuid.UUID) -> GroupDetail:
    detail = await repos.review.group_detail(group_id, recent=RECENT_QUESTIONS)
    if detail is None:
        raise HTTPException(404, "No such question group.")
    return detail


@router.get("/groups/{group_id}")
async def group_detail(group_id: uuid.UUID, request: Request) -> GroupOut:
    return _group_out(await _detail(_repos(request), group_id))


class ApproveRequest(BaseModel):
    answer_template: str | None = Field(default=None, max_length=4000)
    review_by: date | None = None


class ApproveResponse(BaseModel):
    verified_answer_id: uuid.UUID
    version: int
    answer_template: str
    converted: list[dict[str, str]]  # [{literal, placeholder}] replaced automatically


def literal_values_error(issues: Sequence[TemplateIssue]) -> JSONResponse:
    """The 422 body docs/api.md describes for templates with literal live values."""
    return JSONResponse(
        status_code=422,
        content={
            "error": "literal_live_values",
            "items": [
                {
                    "text": i.text,
                    "start": i.start,
                    "end": i.end,
                    "kind": i.kind,
                    "suggestion": i.suggestion,
                    "message": i.message,
                }
                for i in issues
            ],
        },
    )


MAX_CANONICAL_CHARS = 500
MAX_TOPIC_CHARS = 40


class GroupEdit(BaseModel):
    canonical_question: str | None = Field(default=None, max_length=MAX_CANONICAL_CHARS)
    topic: str | None = Field(default=None, max_length=MAX_TOPIC_CHARS)  # empty or null clears


@router.patch("/groups/{group_id}")
async def edit_group(group_id: uuid.UUID, body: GroupEdit, request: Request) -> GroupOut:
    """Edit the canonical question (masked, re-embedded so new questions group by it) and the
    topic (for insights). Fields left out are kept."""
    repos = _repos(request)
    current = await repos.question_groups.get(group_id)
    if current is None:
        raise HTTPException(404, "No such question group.")
    question = current.canonical_question
    embedding = None
    if "canonical_question" in body.model_fields_set:
        question = mask(" ".join((body.canonical_question or "").split()))
        if not question:
            raise HTTPException(422, "The question can't be empty.")
    if question != current.canonical_question:
        embedder: Embedder | None = request.app.state.embedder
        if embedder is None:
            raise HTTPException(503, "Changing the question needs embeddings (GEMINI_API_KEY).")
        try:
            [embedding] = await embedder.embed([question], "query")
        except EmbeddingError:
            logger.exception("embedding an edited canonical question failed")
            raise HTTPException(503, "Embedding the new question failed; try again.") from None
    topic = current.topic
    if "topic" in body.model_fields_set:
        topic = " ".join((body.topic or "").split()).lower() or None
    edited = await repos.question_groups.edit(
        group_id, canonical_question=question, embedding=embedding, topic=topic
    )
    if edited is None:
        raise HTTPException(404, "No such question group.")
    logger.info("question group edited", extra={"group_id": str(group_id)})
    return _group_out(await _detail(repos, group_id))


@router.post("/groups/{group_id}/approve", response_model=ApproveResponse)
async def approve_group(
    group_id: uuid.UUID, body: ApproveRequest, request: Request
) -> ApproveResponse | JSONResponse:
    repos = _repos(request)
    detail = await _detail(repos, group_id)
    business: BusinessConfig = request.app.state.business
    try:
        prepared = await review.prepare_template(
            draft=detail.group.latest_answer,
            edited=body.answer_template,
            question=detail.group.canonical_question,
            draft_live_facts=detail.latest.live_facts_used if detail.latest else (),
            entities=business.entities,
            repos=repos,
        )
    except review.NothingToApproveError:
        raise HTTPException(422, "There is no draft to approve; write the answer.") from None
    if prepared.issues:
        return literal_values_error(prepared.issues)
    try:
        approved = await review.approve(
            group_id,
            prepared,
            question=detail.group.canonical_question,
            review_by=body.review_by,
            repos=repos,
            at=request.app.state.clock.now(),
        )
    except AlreadyApprovedError:
        raise HTTPException(
            409, "This question already has a verified answer; edit that instead."
        ) from None
    if approved is None:
        raise HTTPException(404, "No such question group.")
    logger.info(
        "group approved",
        extra={"group_id": str(group_id), "verified_answer_id": str(approved.verified_answer_id)},
    )
    return ApproveResponse(
        verified_answer_id=approved.verified_answer_id,
        version=1,
        answer_template=approved.template,
        converted=[{"literal": a, "placeholder": b} for a, b in approved.converted],
    )


class OutOfScopeRequest(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


class DocsMissingRequest(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


@router.post("/groups/{group_id}/out-of-scope")
async def out_of_scope(group_id: uuid.UUID, body: OutOfScopeRequest, request: Request) -> GroupOut:
    repos = _repos(request)
    note = body.note.strip() if body.note and body.note.strip() else None
    if not await repos.review.mark_out_of_scope(group_id, note, at=request.app.state.clock.now()):
        raise HTTPException(404, "No such question group.")
    return _group_out(await _detail(repos, group_id))


@router.post("/groups/{group_id}/docs-missing")
async def docs_missing(group_id: uuid.UUID, body: DocsMissingRequest, request: Request) -> GroupOut:
    repos = _repos(request)
    if not body.note.strip():
        raise HTTPException(422, "Say what the documents are missing.")
    at = request.app.state.clock.now()
    if not await repos.review.mark_docs_missing(group_id, body.note.strip(), at=at):
        raise HTTPException(404, "No such question group.")
    return _group_out(await _detail(repos, group_id))


# --- All questions (#80) ----------------------------------------------------------------------


class QuestionOut(BaseModel):
    id: uuid.UUID  # the public id (the chat reply's log_id)
    asked_at: datetime
    guest: str | None  # the chat's per-browser session id
    question: str
    outcome: str
    llm_confidence: int | None
    confidence: int | None
    answer: str | None  # what the visitor saw
    draft: str | None  # saved even when the visitor got the fallback
    fallback_reason: str | None
    group_id: uuid.UUID | None
    feedback: int | None


class QuestionPage(BaseModel):
    page: int
    page_size: int
    total: int
    items: builtins.list[QuestionOut]


Outcome = Literal["answered", "verified", "clarified", "fallback", "error", "rate_limited"]


@router.get("/questions")
async def all_questions(
    request: Request,
    outcome: Outcome | None = None,
    guest: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> QuestionPage:
    text = (q or "").strip() or None
    rows, total = await _repos(request).question_log.list_questions(
        QuestionFilter(outcome=outcome, session_id=guest, text=text),
        limit=PAGE_SIZE,
        offset=(page - 1) * PAGE_SIZE,
    )
    return QuestionPage(
        page=page,
        page_size=PAGE_SIZE,
        total=total,
        items=[
            QuestionOut(
                id=r.public_id,
                asked_at=r.created_at,
                guest=r.session_id,
                question=r.question,
                outcome=r.outcome,
                llm_confidence=r.llm_confidence,
                confidence=r.final_confidence,
                answer=r.answer_shown,
                draft=r.draft_answer,
                fallback_reason=r.fallback_reason,
                group_id=r.group_id,
                feedback=r.feedback,
            )
            for r in rows
        ],
    )


# --- Verified answers (#23, FR-14) ----------------------------------------------------------

VerifiedFilter = Literal["active", "superseded", "retired", "all"]


class VerifiedOut(BaseModel):
    id: uuid.UUID
    question: str
    answer_template: str
    version: int
    status: str
    group_id: uuid.UUID | None
    review_by: date | None
    needs_recheck: bool
    recheck_reason: str | None
    approved_by: str | None
    approved_at: datetime

    @classmethod
    def of(cls, a: VerifiedAnswer) -> "VerifiedOut":
        return cls(
            id=a.id,
            question=a.question,
            answer_template=a.answer_template,
            version=a.version,
            status=a.status,
            group_id=a.group_id,
            review_by=a.review_by,
            needs_recheck=a.needs_recheck,
            recheck_reason=a.recheck_reason,
            approved_by=a.approved_by,
            approved_at=a.approved_at,
        )


class VerifiedPage(BaseModel):
    status: VerifiedFilter
    page: int
    page_size: int
    total: int
    items: builtins.list[VerifiedOut]


class PreviewOut(BaseModel):
    text: str  # as a visitor sees it now, with "(as of ...)"
    unresolved: builtins.list[str]  # placeholders that can't be filled (shown as-is)


class VerifiedDetail(BaseModel):
    current: VerifiedOut  # the newest version
    versions: builtins.list[VerifiedOut]  # oldest first
    preview: PreviewOut


def _tz(request: Request) -> ZoneInfo:
    business: BusinessConfig = request.app.state.business
    return ZoneInfo(business.timezone)


async def _preview(template: str, request: Request, repos: Repos) -> PreviewOut:
    rendered = await review.preview(template, repos=repos, tz=_tz(request))
    return PreviewOut(text=rendered.text, unresolved=[p.text for p in rendered.unresolved])


async def _verified_detail(answer_id: uuid.UUID, request: Request, repos: Repos) -> VerifiedDetail:
    versions = await repos.verified.history(answer_id)
    if not versions:
        raise HTTPException(404, "No such verified answer.")
    newest = versions[-1]
    return VerifiedDetail(
        current=VerifiedOut.of(newest),
        versions=[VerifiedOut.of(v) for v in versions],
        preview=await _preview(newest.answer_template, request, repos),
    )


NOT_ACTIVE = "Only the active version can be changed; open the newest version."


@router.get("/verified")
async def list_verified(
    request: Request,
    status: VerifiedFilter = "active",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
) -> VerifiedPage:
    repos = _repos(request)
    answers, total = await repos.verified.list_answers(
        None if status == "all" else status, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE
    )
    return VerifiedPage(
        status=status,
        page=page,
        page_size=PAGE_SIZE,
        total=total,
        items=[VerifiedOut.of(a) for a in answers],
    )


@router.get("/verified/{answer_id}/history")
async def verified_history(answer_id: uuid.UUID, request: Request) -> VerifiedDetail:
    return await _verified_detail(answer_id, request, _repos(request))


class VerifiedEdit(BaseModel):
    answer_template: str = Field(min_length=1, max_length=4000)
    question: str | None = Field(default=None, min_length=1, max_length=500)
    review_by: date | None = None  # omitted = keep; null = no date


@router.put("/verified/{answer_id}", response_model=VerifiedDetail)
async def edit_verified(
    answer_id: uuid.UUID, body: VerifiedEdit, request: Request
) -> VerifiedDetail | JSONResponse:
    repos = _repos(request)
    current = await repos.verified.get(answer_id)
    if current is None:
        raise HTTPException(404, "No such verified answer.")
    if current.status != "active":
        raise HTTPException(409, NOT_ACTIVE)
    template = body.answer_template.strip()
    question = (body.question or current.question).strip()
    if not template or not question:
        raise HTTPException(422, "The answer and the question can't be empty.")
    business: BusinessConfig = request.app.state.business
    issues = await review.template_issues(
        template, question, entities=business.entities, repos=repos
    )
    if issues:
        return literal_values_error(issues)
    embedding = None
    if question != current.question:
        embedder: Embedder | None = request.app.state.embedder
        if embedder is None:
            raise HTTPException(503, "Changing the question needs embeddings (GEMINI_API_KEY).")
        try:
            [embedding] = await embedder.embed([question], "query")
        except EmbeddingError:
            logger.exception("embedding an edited verified question failed")
            raise HTTPException(503, "Embedding the new question failed; try again.") from None
    review_by = body.review_by if "review_by" in body.model_fields_set else current.review_by
    try:
        new = await repos.verified.revise(
            answer_id,
            Revision(
                question=question,
                answer_template=template,
                review_by=review_by,
                embedding=embedding,
                live_checks=review.live_checks(template),
                approved_by=review.APPROVED_BY,
            ),
        )
    except NotActiveError:
        raise HTTPException(409, NOT_ACTIVE) from None
    logger.info(
        "verified answer edited",
        extra={"previous_id": str(answer_id), "verified_answer_id": str(new.id)},
    )
    return await _verified_detail(new.id, request, repos)


@router.post("/verified/{answer_id}/retire")
async def retire_verified(answer_id: uuid.UUID, request: Request) -> VerifiedDetail:
    repos = _repos(request)
    if await repos.verified.get(answer_id) is None:
        raise HTTPException(404, "No such verified answer.")
    try:
        await repos.verified.retire(answer_id)
    except NotActiveError:
        raise HTTPException(409, NOT_ACTIVE) from None
    logger.info("verified answer retired", extra={"verified_answer_id": str(answer_id)})
    return await _verified_detail(answer_id, request, repos)


class RecheckedRequest(BaseModel):
    review_by: date | None = None  # omitted = keep a future date, drop a passed one


@router.post("/verified/{answer_id}/rechecked", response_model=VerifiedDetail)
async def verified_rechecked(
    answer_id: uuid.UUID, request: Request, body: RecheckedRequest | None = None
) -> VerifiedDetail | JSONResponse:
    repos = _repos(request)
    current = await repos.verified.get(answer_id)
    if current is None:
        raise HTTPException(404, "No such verified answer.")
    if current.status != "active":
        raise HTTPException(409, NOT_ACTIVE)
    preview = await _preview(current.answer_template, request, repos)
    if preview.unresolved:
        return JSONResponse(
            status_code=422,
            content={
                "error": "unresolved_placeholders",
                "items": preview.unresolved,
                "detail": "Some live values can't be filled; edit the answer instead.",
            },
        )
    today = _today(request)
    if body is not None and "review_by" in body.model_fields_set:
        review_by = body.review_by
    else:
        review_by = current.review_by if current.review_by and current.review_by >= today else None
    try:
        await repos.verified.mark_rechecked(answer_id, review_by=review_by)
    except NotActiveError:
        raise HTTPException(409, NOT_ACTIVE) from None
    return await _verified_detail(answer_id, request, repos)


# --- Documents (#24, FR-13) -----------------------------------------------------------------


class DocumentOut(BaseModel):
    id: uuid.UUID
    slug: str
    title: str
    filename: str | None
    version: int
    status: str
    effective_date: date
    valid_until: date | None
    expired: bool  # past valid_until: kept, but no longer searched
    uploaded_at: datetime | None
    chunks: int


class DocumentList(BaseModel):
    items: builtins.list[DocumentOut]


class UploadOut(BaseModel):
    outcome: str  # created | updated | unchanged
    version: int
    chunks: int
    rechecked: int  # verified answers flagged for re-check
    document: DocumentOut


def _document_out(
    d: DocumentRecord, today: date, *, uploaded_at: datetime | None, chunks: int
) -> DocumentOut:
    return DocumentOut(
        id=d.id,
        slug=d.slug,
        title=d.title,
        filename=d.filename,
        version=d.version,
        status=d.status,
        effective_date=d.effective_date,
        valid_until=d.valid_until,
        expired=d.valid_until is not None and d.valid_until < today,
        uploaded_at=uploaded_at,
        chunks=chunks,
    )


async def _summary(repos: Repos, slug: str, today: date) -> DocumentOut:
    found = next(
        (s for s in await repos.documents.list_documents() if s.document.slug == slug), None
    )
    if found is None:  # pragma: no cover - the document was just stored
        raise HTTPException(500, "The document was stored but can't be read back.")
    return _document_out(found.document, today, uploaded_at=found.uploaded_at, chunks=found.chunks)


@router.get("/documents")
async def list_documents(request: Request) -> DocumentList:
    repos = _repos(request)
    today = _today(request)
    return DocumentList(
        items=[
            _document_out(s.document, today, uploaded_at=s.uploaded_at, chunks=s.chunks)
            for s in await repos.documents.list_documents()
        ]
    )


def _form_meta(
    slug: str | None, title: str | None, effective_date: str | None, valid_until: str | None
) -> FrontMatter | None:
    """The upload form's metadata, or None when all of it is left to Markdown front matter."""
    given = {
        "slug": slug,
        "title": title,
        "effective_date": effective_date,
        "valid_until": valid_until,
    }
    given = {k: v.strip() for k, v in given.items() if v is not None and v.strip()}
    if not given:
        return None
    try:
        return FrontMatter.model_validate(given)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'form'}: {e['msg']}" for e in exc.errors()
        )
        raise HTTPException(422, f"Check the form: {problems}") from None


@router.post("/documents")
async def upload_document(
    request: Request,
    file: Annotated[UploadFile, File()],
    slug: Annotated[str | None, Form()] = None,
    title: Annotated[str | None, Form()] = None,
    effective_date: Annotated[str | None, Form()] = None,
    valid_until: Annotated[str | None, Form()] = None,
) -> UploadOut:
    repos = _repos(request)
    settings: Settings = request.app.state.settings
    embedder: Embedder | None = request.app.state.embedder
    if embedder is None:
        raise HTTPException(503, "Uploading needs embeddings (GEMINI_API_KEY).")
    meta = _form_meta(slug, title, effective_date, valid_until)
    max_bytes = settings.max_upload_mb * 1_048_576
    data = await file.read(max_bytes + 1)  # one byte over is enough to refuse it
    filename = (file.filename or "upload").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    try:
        result = await ingest_document(
            filename,
            data,
            documents=repos.documents,
            embedder=embedder,
            max_bytes=max_bytes,
            meta=meta,
        )
    except IngestError as exc:
        raise HTTPException(422, str(exc)) from None
    except EmbeddingError:
        logger.exception("embedding an uploaded document failed", extra={"file": filename})
        raise HTTPException(503, "Embedding the document failed; nothing was stored.") from None
    return UploadOut(
        outcome=result.outcome,
        version=result.version,
        chunks=result.chunks,
        rechecked=result.rechecked,
        document=await _summary(repos, result.slug, _today(request)),
    )


class RetireOut(BaseModel):
    rechecked: int
    document: DocumentOut


@router.post("/documents/{document_id}/retire")
async def retire_document(document_id: uuid.UUID, request: Request) -> RetireOut:
    repos = _repos(request)
    existing = await repos.documents.get(document_id)
    if existing is None:
        raise HTTPException(404, "No such document.")
    retired = await repos.documents.retire(document_id)
    if retired is None:
        raise HTTPException(409, "Only the active version of a document can be retired.")
    record, flagged = retired
    logger.info(
        "document retired",
        extra={"slug": record.slug, "version": record.version, "rechecked": flagged},
    )
    return RetireOut(
        rechecked=flagged,
        document=_document_out(record, _today(request), uploaded_at=None, chunks=0),
    )


# --- Settings (#27) ---------------------------------------------------------------------------


class SettingsOut(BaseModel):
    bot_enabled: bool
    # Read-only: set as environment variables on the server (docs/setup.md).
    config: dict[str, int | str]


class SettingsIn(BaseModel):
    bot_enabled: bool


def _settings_out(enabled: bool, request: Request) -> SettingsOut:
    settings: Settings = request.app.state.settings
    return SettingsOut(
        bot_enabled=enabled,
        config={
            "LLM_PROVIDER": settings.llm_provider,
            "LLM_MODEL": settings.llm_model,
            "EMBEDDING_MODEL": settings.embedding_model,
            "MAX_QUESTIONS_PER_SESSION_PER_DAY": settings.max_questions_per_session_per_day,
            "MAX_QUESTIONS_PER_IP_PER_DAY": settings.max_questions_per_ip_per_day,
            "LIVE_DATA_STALE_DAYS": settings.live_data_stale_days,
            "LOG_RETENTION_DAYS": settings.log_retention_days,
            "MAX_UPLOAD_MB": settings.max_upload_mb,
        },
    )


@router.get("/settings")
async def get_settings(request: Request) -> SettingsOut:
    return _settings_out(await bot_enabled(_repos(request).settings), request)


@router.put("/settings")
async def put_settings(body: SettingsIn, request: Request) -> SettingsOut:
    repos = _repos(request)
    await repos.settings.set(BOT_ENABLED, body.bot_enabled)
    logger.info("admin settings changed", extra={"bot_enabled": body.bot_enabled})
    return _settings_out(body.bot_enabled, request)


# --- Website crawler (#86) ----------------------------------------------------------------------


class WebsiteIn(BaseModel):
    address: str | None = Field(default=None, max_length=500)
    excluded: builtins.list[Annotated[str, Field(max_length=300)]] = Field(
        default_factory=builtins.list, max_length=100
    )


class WebsiteOut(BaseModel):
    address: str | None
    excluded: builtins.list[str]
    max_pages: int
    last_crawl: dict[str, Any] | None


async def _website_out(request: Request) -> WebsiteOut:
    repos = _repos(request)
    config = await website.load_config(repos.settings)
    last = await website.last_crawl(repos.settings)
    settings: Settings = request.app.state.settings
    return WebsiteOut(
        address=config.address,
        excluded=list(config.excluded),
        max_pages=settings.crawl_max_pages,
        last_crawl=last if isinstance(last, dict) else None,
    )


@router.get("/website")
async def get_website(request: Request) -> WebsiteOut:
    return await _website_out(request)


@router.put("/website")
async def put_website(body: WebsiteIn, request: Request) -> WebsiteOut:
    try:
        await website.save_config(_repos(request).settings, body.address, body.excluded)
    except CrawlError as exc:
        raise HTTPException(422, str(exc)) from exc
    logger.info("website settings changed", extra={"excluded": len(body.excluded)})
    return await _website_out(request)


async def run_website_crawl(request: Request) -> dict[str, Any]:
    """Crawl now (admin button and the daily job). 409 while another crawl runs."""
    repos = _repos(request)
    embedder: Embedder | None = request.app.state.embedder
    if embedder is None:
        raise HTTPException(503, "Embeddings aren't configured on this server (GEMINI_API_KEY).")
    lock: asyncio.Lock | None = getattr(request.app.state, "crawl_lock", None)
    if lock is None:
        lock = request.app.state.crawl_lock = asyncio.Lock()
    if lock.locked():
        raise HTTPException(409, "A crawl is already running.")
    settings: Settings = request.app.state.settings
    async with lock:
        try:
            return await website.crawl_website(
                settings=repos.settings,
                documents=repos.documents,
                embedder=embedder,
                http=request.app.state.http,
                clock=request.app.state.clock,
                today=_today(request),
                max_pages=settings.crawl_max_pages,
                max_bytes=settings.max_upload_mb * 1_048_576,
                allow_private=settings.crawl_allow_private_hosts,
            )
        except CrawlError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.post("/website/crawl")
async def crawl_now(request: Request) -> dict[str, Any]:
    return await run_website_crawl(request)


# --- Evaluation runs (#29) --------------------------------------------------------------------
# Runs happen in the test database; `eval_runner --publish` copies each finished run here.


class EvalRunSummary(BaseModel):
    id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None
    model: str | None
    embedding_model: str | None
    git_sha: str | None
    cases: int | None
    correct: int | None
    safe_fallback: int | None
    wrong: int | None
    correct_rate: float | None
    safe_fallback_rate: float | None
    wrong_rate: float | None
    answer_rate: float | None
    calibration_final: float | None
    calibration_llm: float | None
    checks_saved: int | None

    @classmethod
    def of(cls, run: EvalRun) -> "EvalRunSummary":
        totals = run.totals or {}
        return cls(
            id=run.id,
            started_at=run.started_at,
            finished_at=run.finished_at,
            model=run.model,
            embedding_model=run.embedding_model,
            git_sha=run.git_sha,
            **{name: totals.get(name) for name in EVAL_HEADLINE_FIELDS},
        )


EVAL_HEADLINE_FIELDS = (
    "cases",
    "correct",
    "safe_fallback",
    "wrong",
    "correct_rate",
    "safe_fallback_rate",
    "wrong_rate",
    "answer_rate",
    "calibration_final",
    "calibration_llm",
    "checks_saved",
)


class EvalRunPage(BaseModel):
    page: int
    page_size: int
    total: int
    items: list[EvalRunSummary]


class EvalChangeOut(BaseModel):
    key: str
    label: str
    current: float | None
    previous: float | None
    delta: float | None  # percentage points for rates


class EvalResultOut(BaseModel):
    case_id: uuid.UUID
    case: str  # the case id from YAML, or "verified-…" for a case from approval
    question: str
    category: str | None
    expected_outcome: str
    outcome: str | None
    verdict: str
    llm_confidence: int | None
    final_confidence: int | None
    answer: str | None
    notes: str | None


class EvalRunDetail(BaseModel):
    run: EvalRunSummary
    settings: dict[str, Any]  # thresholds, models and the clock the run used
    totals: dict[str, Any] | None  # everything, incl. by_category, outcomes, models
    previous: EvalRunSummary | None
    changes: list[EvalChangeOut]  # vs the previous run; empty without one
    results: list[EvalResultOut]  # wrong first, then safe fallbacks, then correct


@router.get("/reports/eval")
async def list_eval_runs(
    request: Request, page: Annotated[int, Query(ge=1, le=10_000)] = 1
) -> EvalRunPage:
    runs, total = await _repos(request).eval_runs.list_runs(
        limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE
    )
    return EvalRunPage(
        page=page,
        page_size=PAGE_SIZE,
        total=total,
        items=[EvalRunSummary.of(r) for r in runs],
    )


@router.get("/reports/eval/{run_id}")
async def get_eval_run(run_id: uuid.UUID, request: Request) -> EvalRunDetail:
    repo = _repos(request).eval_runs
    run = await repo.get_run(run_id)
    if run is None:
        raise HTTPException(404, "No such evaluation run.")
    previous = await repo.previous_run(run_id)
    compared = (
        changes(run.totals, previous.totals)
        if run.totals is not None and previous is not None and previous.totals is not None
        else []
    )
    return EvalRunDetail(
        run=EvalRunSummary.of(run),
        settings=dict(run.settings),
        totals=None if run.totals is None else dict(run.totals),
        previous=None if previous is None else EvalRunSummary.of(previous),
        changes=[
            EvalChangeOut(
                key=c.key, label=c.label, current=c.current, previous=c.previous, delta=c.delta
            )
            for c in compared
        ],
        results=[
            EvalResultOut(
                case_id=r.case_id,
                case=case_label(r.case_id, r.slug),
                question=r.question,
                category=r.category,
                expected_outcome=r.expected_outcome,
                outcome=r.outcome,
                verdict=r.verdict,
                llm_confidence=r.llm_confidence,
                final_confidence=r.final_confidence,
                answer=r.answer,
                notes=r.notes,
            )
            for r in await repo.results(run_id)
        ],
    )


# --- live report (docs/accuracy-reports.md §2) -------------------------------------------------

LIVE_DEFAULT_DAYS = 30
LIVE_MAX_DAYS = 366
LIVE_MAX_LAST_N = 10_000
ReportFormat = Literal["json", "md", "csv"]


@router.get("/reports/live", response_model=None)
async def get_live_report(
    request: Request,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
    last_n: Annotated[int | None, Query(ge=1, le=LIVE_MAX_LAST_N)] = None,
    format_: Annotated[ReportFormat, Query(alias="format")] = "json",
) -> Response:
    """A date range (inclusive days in the business timezone), the last N questions, or by
    default the last 30 days. `format=md|csv` downloads the report as a file."""
    repos = _repos(request)
    settings: Settings = request.app.state.settings
    business: BusinessConfig = request.app.state.business
    tz = ZoneInfo(business.timezone)
    now: datetime = request.app.state.clock.now()
    if last_n is not None:
        if from_ is not None or to is not None:
            raise HTTPException(422, "Give either from and to, or last_n, not both.")
        rows = await repos.reports.last_log(last_n)
        period = live_report.last_questions(last_n, rows, now)
    else:
        if (from_ is None) != (to is None):
            raise HTTPException(422, "Give both from and to.")
        if from_ is None or to is None:
            to = now.astimezone(tz).date()
            from_ = to - timedelta(days=LIVE_DEFAULT_DAYS - 1)
        if from_ > to:
            raise HTTPException(422, "from must not be after to.")
        if (to - from_).days + 1 > LIVE_MAX_DAYS:
            raise HTTPException(422, f"A report covers at most {LIVE_MAX_DAYS} days.")
        period = live_report.day_range(from_, to, tz)
        rows = await repos.reports.log_between(period.start, period.end)

    report = live_report.build(
        period=period,
        rows=rows,
        groups=await repos.reports.groups(live_report.asked_groups(rows)),
        unanswered=await repos.reports.unanswered(live_report.TOP),
        actions=await repos.reports.review_actions(period.start, period.end),
        datasets=await repos.live_data.list_datasets(),
        counts=await repos.reports.freshness(now.astimezone(tz).date()),
        now=now,
        tz=tz,
        stale_days=settings.live_data_stale_days,
    )
    if format_ == "json":
        return JSONResponse(jsonable_encoder(report))
    name = _report_name(period, now.astimezone(tz).date())
    if format_ == "md":
        content, media, ext = live_report.render_markdown(report), "text/markdown", "md"
    else:
        content, media, ext = live_report.render_csv(report), "text/csv", "csv"
    return Response(
        content=content,
        media_type=f"{media}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.{ext}"'},
    )


def _report_name(period: live_report.Period, today: date) -> str:
    if period.from_day is not None and period.to_day is not None:
        return f"live-report-{period.from_day.isoformat()}-to-{period.to_day.isoformat()}"
    return f"live-report-last-{period.last_n}-{today.isoformat()}"


# --- business insights (docs/accuracy-reports.md §3) ------------------------------------------

INSIGHTS_DEFAULT_DAYS = 30
INSIGHTS_MAX_DAYS = 365


@router.get("/insights", response_model=None)
async def get_insights(
    request: Request,
    days: Annotated[int, Query(ge=1, le=INSIGHTS_MAX_DAYS)] = INSIGHTS_DEFAULT_DAYS,
) -> JSONResponse:
    """Top questions and their trend, unmet demand, topics, weekly volume and fallback rate,
    busiest hours: the last `days` days compared with the `days` before."""
    repos = _repos(request)
    settings: Settings = request.app.state.settings
    business: BusinessConfig = request.app.state.business
    tz = ZoneInfo(business.timezone)
    now: datetime = request.app.state.clock.now()
    w = insights.window(days, now, tz)
    rows = await repos.reports.log_between(w.previous_start, w.end)
    result = insights.build(
        w=w,
        rows=rows,
        groups=await repos.reports.groups(insights.group_ids(rows)),
        top=await repos.reports.top_groups(insights.TOP),
        unmet=await repos.reports.unmet_demand(insights.UNMET),
        topic_counts=await repos.reports.topic_counts(),
        now=now,
        tz=tz,
        log_retention_days=settings.log_retention_days,
    )
    return JSONResponse(jsonable_encoder(result))
