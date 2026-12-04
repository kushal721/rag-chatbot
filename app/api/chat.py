"""Public endpoints: POST /chat, POST /feedback, GET /suggestions (docs/api.md).

Responses carry only the fields docs/api.md lists: never confidence, checks, drafts, reasons
or internal IDs (NFR-6, AGENTS.md rule 4). The response models are the allow-list.
"""

import logging
import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, field_validator

from app.config import Settings
from app.pipeline.answer import PipelineDeps, PipelineResult, answer_question
from app.pipeline.fallback import MAX_SUGGESTIONS, ReplyType, suggestions
from app.pipeline.logging import log_result, record_feedback
from app.privacy import client_hash

logger = logging.getLogger(__name__)

router = APIRouter()


class ChatRequest(BaseModel):
    session_id: uuid.UUID
    message: str


class SourceOut(BaseModel):
    kind: Literal["document", "verified", "live"]
    label: str
    page: int | None = None
    snippet: str | None = None
    as_of: date | None = None


class ChatResponse(BaseModel):
    log_id: uuid.UUID
    type: ReplyType
    message: str
    sources: list[SourceOut]
    related_questions: list[str]

    @classmethod
    def of(cls, result: PipelineResult) -> "ChatResponse":
        return cls(
            log_id=result.public_id,
            type=result.reply.type,
            message=result.reply.message,
            sources=[
                SourceOut(kind=s.kind, label=s.label, page=s.page, snippet=s.snippet, as_of=s.as_of)
                for s in result.sources
            ],
            related_questions=list(result.reply.related_questions),
        )


class FeedbackRequest(BaseModel):
    log_id: uuid.UUID
    value: Literal[1, -1]  # 1 = 👍, -1 = 👎

    @field_validator("value", mode="before")
    @classmethod
    def _integer(cls, value: object) -> object:
        # Literal alone accepts true and 1.0 as 1.
        if type(value) is not int:
            raise ValueError("value must be 1 or -1")
        return value


class FeedbackResponse(BaseModel):
    ok: bool


class SuggestionsResponse(BaseModel):
    questions: list[str]


def _deps(request: Request) -> PipelineDeps:
    """The pipeline's dependencies, or 503 when the server isn't configured for chat
    (no database, embeddings or LLM key; production refuses to start without them)."""
    state = request.app.state
    if state.repos is None or state.embedder is None or state.llm is None:
        raise HTTPException(503, "Chat is not available right now.")
    return PipelineDeps(
        repos=state.repos,
        embedder=state.embedder,
        llm=state.llm,
        clock=state.clock,
        settings=state.settings,
        business=state.business,
        prompt=state.prompt,
    )


def _client_hash(request: Request, settings: Settings) -> str | None:
    """HMAC of the connection address (uvicorn's proxy-header handling sets it); the raw IP
    is never stored or logged (answer-pipeline.md section 10)."""
    if request.client is None or settings.client_hash_secret is None:
        return None
    return client_hash(request.client.host, settings.client_hash_secret.get_secret_value())


@router.post("/chat", response_model_exclude_none=True)
async def chat(body: ChatRequest, request: Request, background: BackgroundTasks) -> ChatResponse:
    settings: Settings = request.app.state.settings
    message = body.message.strip()
    if not message:
        raise HTTPException(422, "message is empty")
    if len(message) > settings.max_question_chars:
        raise HTTPException(422, f"message is longer than {settings.max_question_chars} characters")
    deps = _deps(request)
    result = await answer_question(
        message,
        session_id=str(body.session_id),
        client_hash=_client_hash(request, settings),
        deps=deps,
    )
    # Step 7 runs after the reply is sent; it never raises.
    background.add_task(
        log_result,
        result,
        repos=deps.repos,
        settings=settings,
        entities=deps.business.entities,
    )
    logger.info(
        "chat answered",
        extra={"outcome": result.outcome, "latency_ms": result.latency_ms},
    )
    return ChatResponse.of(result)


@router.post("/feedback")
async def feedback(body: FeedbackRequest, request: Request) -> FeedbackResponse:
    """One vote per answer, the last one wins. Unknown, expired and not-shown answers get the
    same 404, so the reply says nothing about which log ids exist."""
    state = request.app.state
    if state.repos is None:
        raise HTTPException(503, "Feedback is not available right now.")
    try:
        found = await record_feedback(body.log_id, body.value, repos=state.repos, clock=state.clock)
    except Exception as exc:
        logger.error("feedback failed", exc_info=True, extra={"error": type(exc).__name__})
        raise HTTPException(503, "Feedback is not available right now.") from None
    if not found:
        raise HTTPException(404, "No recent answer to rate.")
    return FeedbackResponse(ok=True)


@router.get("/suggestions")
async def get_suggestions(request: Request) -> SuggestionsResponse:
    """Most-asked approved questions, then the configured starters. A failed lookup only
    drops the approved ones."""
    state = request.app.state
    approved: list[str] = []
    if state.repos is not None:
        try:
            approved = await state.repos.question_groups.top_approved_questions(
                limit=MAX_SUGGESTIONS
            )
        except Exception:
            logger.warning("approved questions lookup failed", exc_info=True)
    return SuggestionsResponse(
        questions=list(suggestions(approved, state.business.starter_questions))
    )
