"""Review actions (FR-11, docs/answer-pipeline.md sections 4 and 6).

Approving turns a group's draft (or the admin's edited text) into verified answer v1:
citation markers are removed, an unedited draft gets its live values converted to
placeholders (`auto_convert`), and the result must pass `validate_template` with no issue.
Anything left is returned as issues for a 422; there is no override.
"""

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo

from app.livedata.service import LiveSnapshot, load_snapshot
from app.pipeline.verified import (
    Definitions,
    Rendered,
    TemplateIssue,
    auto_convert,
    placeholders,
    render,
    validate_template,
)
from app.repo import Repos
from app.repo.review import NewEvalCase
from app.repo.verified import NewVerifiedAnswer

CITATION = re.compile(r"\s*\[[DVL]\d+\]")
APPROVED_BY = "admin"  # one admin password (FR-24); no user accounts


def strip_citations(text: str) -> str:
    """'Ten days [D1].' -> 'Ten days.' (the source IDs mean nothing outside the request)."""
    return CITATION.sub("", text).strip()


def live_checks(template: str) -> list[dict[str, str]]:
    """The live values an evaluation run must find in the answer, one per placeholder fact."""
    seen: dict[str, dict[str, str]] = {}
    for p in placeholders(template):
        seen.setdefault(p.fact_id, {"dataset": p.dataset, "key": p.key, "field": p.field})
    return list(seen.values())


async def live_state(repos: Repos) -> tuple[Definitions, LiveSnapshot]:
    """Every data set's definition and current rows (templates may use any of them)."""
    datasets = await repos.live_data.list_datasets()
    definitions = {d.name: d.definition for d in datasets}
    return definitions, await load_snapshot(repos.live_data, definitions)


async def template_issues(
    template: str, question: str, *, entities: Mapping[str, Sequence[str]], repos: Repos
) -> list[TemplateIssue]:
    """What stops an edited template being saved (no automatic conversion: the admin wrote
    it). Empty = it can be saved."""
    definitions, snapshot = await live_state(repos)
    return validate_template(template, question, snapshot, (), entities, definitions)


async def preview(template: str, *, repos: Repos, tz: tzinfo) -> Rendered:
    """The template as a visitor would see it now."""
    _, snapshot = await live_state(repos)
    return render(template, snapshot, tz)


class NothingToApproveError(Exception):
    """No draft and no edited text."""


@dataclass(frozen=True)
class Prepared:
    template: str
    converted: list[tuple[str, str]] = field(default_factory=list)  # (literal, placeholder)
    issues: list[TemplateIssue] = field(default_factory=list)
    edited: bool = False  # the admin changed the draft's text (live report: approved as-is)


@dataclass(frozen=True)
class Approved:
    verified_answer_id: uuid.UUID
    template: str
    converted: list[tuple[str, str]]


async def prepare_template(
    *,
    draft: str | None,
    edited: str | None,
    question: str,
    draft_live_facts: Sequence[str],
    entities: Mapping[str, Sequence[str]],
    repos: Repos,
) -> Prepared:
    converted: list[tuple[str, str]] = []
    changed = False
    if edited is not None and edited.strip():
        template = edited.strip()
        changed = " ".join(template.split()) != " ".join(strip_citations(draft or "").split())
    elif draft:
        template = strip_citations(draft)
    else:
        raise NothingToApproveError
    definitions, snapshot = await live_state(repos)
    if edited is None or not edited.strip():
        conversion = auto_convert(template, snapshot, draft_live_facts, definitions)
        template, converted = conversion.template, conversion.replaced
    issues = validate_template(
        template, question, snapshot, draft_live_facts, entities, definitions
    )
    return Prepared(template, converted, issues, edited=changed)


async def approve(
    group_id: uuid.UUID,
    prepared: Prepared,
    *,
    question: str,
    review_by: date | None,
    repos: Repos,
    at: datetime,
) -> Approved | None:
    """Store an issue-free template. None if the group is gone. Raises AlreadyApprovedError."""
    if prepared.issues:
        raise ValueError("template has issues; return them to the admin instead")
    verified_id = await repos.review.approve(
        group_id,
        NewVerifiedAnswer(
            question=question,
            answer_template=prepared.template,
            embedding=(),
            review_by=review_by,
            approved_by=APPROVED_BY,
        ),
        NewEvalCase(question=question, live_checks=live_checks(prepared.template)),
        edited=prepared.edited,
        at=at,
    )
    return (
        None
        if verified_id is None
        else Approved(verified_id, prepared.template, prepared.converted)
    )
