"""Daily question limits per session and per client (docs/answer-pipeline.md section 10)."""

from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from app.clock import Clock
from app.repo.question_log import QuestionLogRepo


@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    exceeded: Literal["session", "client"] | None = None


ALLOWED = LimitDecision(allowed=True)


def day_start(now: datetime, tz: ZoneInfo) -> datetime:
    """Start of the calendar day containing `now` in `tz`, as an aware UTC datetime."""
    if now.tzinfo is None:
        raise ValueError("naive datetime; use timezone-aware times (AGENTS.md rule 11)")
    local = now.astimezone(tz)
    return datetime.combine(local.date(), time.min, tzinfo=tz).astimezone(UTC)


async def check_limits(
    log: QuestionLogRepo,
    clock: Clock,
    *,
    tz: ZoneInfo,
    session_id: str,
    client_hash: str | None,
    max_per_session: int,
    max_per_client: int,
) -> LimitDecision:
    """Whether one more question is allowed today.

    `client_hash` is None when no CLIENT_HASH_SECRET is configured (development); then only
    the session limit applies. Production refuses to start without the secret.
    """
    since = day_start(clock.now(), tz)
    if await log.count_questions(since=since, session_id=session_id) >= max_per_session:
        return LimitDecision(allowed=False, exceeded="session")
    if (
        client_hash is not None
        and await log.count_questions(since=since, client_hash=client_hash) >= max_per_client
    ):
        return LimitDecision(allowed=False, exceeded="client")
    return ALLOWED
