"""Admin endpoints under /admin/* (docs/api.md); all require an admin token.

`login_router` holds POST /admin/login, the only admin route without a token. Every other
admin route goes on `router`, whose `require_admin` dependency answers 401 without a valid
`Authorization: Bearer <token>`.
"""

import builtins
import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.auth import LoginThrottle, issue_token, password_matches, verify_token
from app.business import BusinessConfig
from app.config import Settings
from app.pipeline import review
from app.pipeline.verified import TemplateIssue
from app.privacy import client_hash
from app.repo import Repos
from app.repo.review import AlreadyApprovedError, GroupDetail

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


async def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    settings: Settings = request.app.state.settings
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
    if not await repos.review.mark_out_of_scope(group_id, note):
        raise HTTPException(404, "No such question group.")
    return _group_out(await _detail(repos, group_id))


@router.post("/groups/{group_id}/docs-missing")
async def docs_missing(group_id: uuid.UUID, body: DocsMissingRequest, request: Request) -> GroupOut:
    repos = _repos(request)
    if not body.note.strip():
        raise HTTPException(422, "Say what the documents are missing.")
    if not await repos.review.mark_docs_missing(group_id, body.note.strip()):
        raise HTTPException(404, "No such question group.")
    return _group_out(await _detail(repos, group_id))
