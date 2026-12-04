"""Test doubles (docs/testing.md section 1).

`FakeRepo` is an in-memory implementation of every repo protocol; each area is added
alongside its Postgres implementation. FakeSheets arrives with the module it stands in for.
"""

import copy
import dataclasses
import hashlib
import math
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from app.embeddings import EmbeddingTask
from app.livedata.sheets import Cell, SheetReadError
from app.llm import LLMError, LLMResponse, Message, Tool
from app.repo import Repos
from app.repo.cleanup import REVIEW_DATE_PASSED
from app.repo.documents import (
    RECHECK_DOCUMENT_RETIRED,
    RECHECK_DOCUMENT_UPDATED,
    DocumentRecord,
    DocumentSummary,
    NewChunk,
    NewDocument,
    StoredVersion,
)
from app.repo.eval_cases import ApprovedCase, EvalCaseDef, SeedCounts
from app.repo.eval_runs import (
    EvalRun,
    NewResult,
    NewRun,
    PublishedResult,
    RunResult,
    StoredCase,
    case_label,
)
from app.repo.live_data import (
    DatasetDef,
    DatasetExistsError,
    FactChange,
    HistoryEntry,
    LiveDataset,
    LiveFact,
    Scalar,
    SheetLink,
    SyncRun,
    UnknownDatasetError,
    changed_fact_ids,
)
from app.repo.question_groups import GroupCandidate, LatestAnswer, QuestionGroup, ReviewStatus
from app.repo.question_log import (
    SHOWN_OUTCOMES,
    FeedbackTarget,
    LoggedQuestion,
    NewLogEntry,
    QuestionFilter,
)
from app.repo.reports import ActionRow, FreshnessCounts, GroupRow, LogRow
from app.repo.retrieval import ChunkHit
from app.repo.review import (
    AlreadyApprovedError,
    AskedQuestion,
    GroupDetail,
    GroupList,
    LogDetail,
    NewEvalCase,
    QueueItem,
    RecheckItem,
)
from app.repo.settings import Json
from app.repo.verified import (
    NewVerifiedAnswer,
    NotActiveError,
    Revision,
    VerifiedAnswer,
    VerifiedMatch,
)
from app.repo.verified import Status as VerifiedStatus

KATHMANDU = timezone(timedelta(hours=5, minutes=45))
NOW_UTC = datetime(2027, 1, 9, 4, 15, tzinfo=UTC)  # FixedClock's default, in UTC


class FixedClock:
    """Defaults to 2027-01-09 10:00 in Kathmandu (docs/testing.md)."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
        if self._now.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware datetime")

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


class FakeEmbedder:
    """Deterministic embeddings: a hashed bag of words, unit length.

    Texts sharing words get a higher cosine similarity, so retrieval and grouping tests
    behave sensibly; the same text always gives the same vector. Task is ignored.
    """

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim
        self.calls: list[tuple[list[str], EmbeddingTask]] = []

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        if any(not t.strip() for t in texts):
            raise ValueError("cannot embed blank text")
        self.calls.append((list(texts), task))
        return [self.vector(text) for text in texts]

    def vector(self, text: str) -> list[float]:
        values = [0.0] * self.dim
        for token in re.findall(r"[a-z0-9]+", text.lower()) or ["<none>"]:
            digest = hashlib.sha256(token.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            values[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values]


class FakeLLM:
    """Returns scripted replies in order: a string (answer content), an LLMResponse (e.g. with
    tool calls) or an LLMError to raise. Records every call."""

    def __init__(self, *replies: str | LLMResponse | LLMError, model: str = "fake:fake") -> None:
        self.replies = list(replies)
        self.model = model
        self.calls: list[tuple[list[Message], list[Tool], bool]] = []

    async def chat(
        self, messages: Sequence[Message], tools: Sequence[Tool] = (), *, json: bool = True
    ) -> LLMResponse:
        self.calls.append((list(messages), list(tools), json))
        if not self.replies:
            raise AssertionError("FakeLLM has no scripted reply left")
        reply = self.replies.pop(0)
        if isinstance(reply, LLMError):
            raise reply
        if isinstance(reply, str):
            return LLMResponse(content=reply, model=self.model)
        return reply


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class FakeSettingsRepo:
    def __init__(self) -> None:
        self.values: dict[str, Json] = {}

    async def get(self, key: str) -> Json:
        return copy.deepcopy(self.values.get(key))

    async def set(self, key: str, value: Json) -> None:
        self.values[key] = copy.deepcopy(value)


@dataclass(frozen=True)
class FakeLogRow:
    created_at: datetime
    outcome: str = "answered"
    session_id: str | None = None
    client_hash: str | None = None


class FakeQuestionLogRepo:
    def __init__(self) -> None:
        self.rows: list[FakeLogRow] = []  # what count_questions sees
        self.entries: dict[int, NewLogEntry] = {}  # inserted rows by internal id
        self.group_ids: dict[int, uuid.UUID] = {}
        self.feedback: dict[int, int] = {}

    def add(self, row: FakeLogRow) -> None:
        """Test helper: a row that only counts toward the limits."""
        self.rows.append(row)

    async def insert(self, entry: NewLogEntry) -> int:
        if any(e.public_id == entry.public_id for e in self.entries.values()):
            raise ValueError("duplicate public_id")
        log_id = len(self.entries) + 1
        self.entries[log_id] = entry
        self.rows.append(
            FakeLogRow(entry.created_at, entry.outcome, entry.session_id, entry.client_hash)
        )
        return log_id

    async def set_group(self, log_id: int, group_id: uuid.UUID) -> None:
        if log_id in self.entries:
            self.group_ids[log_id] = group_id

    async def set_feedback(
        self, public_id: uuid.UUID, value: int, *, since: datetime
    ) -> FeedbackTarget | None:
        for log_id, e in self.entries.items():
            if e.public_id == public_id and e.created_at >= since and e.outcome in SHOWN_OUTCOMES:
                self.feedback[log_id] = value
                return FeedbackTarget(log_id, self.group_ids.get(log_id))
        return None

    async def list_questions(
        self, where: QuestionFilter, *, limit: int, offset: int
    ) -> tuple[list[LoggedQuestion], int]:
        rows = [
            LoggedQuestion(
                e.public_id,
                e.created_at,
                e.session_id,
                e.question_masked,
                e.outcome,
                e.llm_confidence,
                e.final_confidence,
                e.answer_shown,
                e.draft_answer,
                e.fallback_reason,
                self.group_ids.get(log_id),
                self.feedback.get(log_id),
            )
            for log_id, e in sorted(
                self.entries.items(), key=lambda kv: (kv[1].created_at, kv[0]), reverse=True
            )
            if (where.outcome is None or e.outcome == where.outcome)
            and (where.session_id is None or e.session_id == where.session_id)
            and (where.text is None or where.text.lower() in e.question_masked.lower())
        ]
        return rows[offset : offset + limit], len(rows)

    async def count_questions(
        self, *, since: datetime, session_id: str | None = None, client_hash: str | None = None
    ) -> int:
        if (session_id is None) == (client_hash is None):
            raise ValueError("give exactly one of session_id or client_hash")
        return sum(
            1
            for r in self.rows
            if r.created_at >= since
            and r.outcome != "rate_limited"
            and (r.session_id == session_id if session_id is not None else True)
            and (r.client_hash == client_hash if client_hash is not None else True)
        )


@dataclass
class FakeVerifiedAnswer:
    """Just the columns document versioning touches (FakeDocumentsRepo's own store)."""

    related_document_ids: list[uuid.UUID]
    status: str = "active"
    needs_recheck: bool = False
    recheck_reason: str | None = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)


class FakeDocumentsRepo:
    def __init__(self) -> None:
        self.documents: dict[uuid.UUID, DocumentRecord] = {}
        self.chunks: dict[uuid.UUID, list[NewChunk]] = {}
        self.verified_answers: list[FakeVerifiedAnswer] = []
        self.uploaded_at: dict[uuid.UUID, datetime] = {}

    async def get_active(self, slug: str) -> DocumentRecord | None:
        return next(
            (d for d in self.documents.values() if d.slug == slug and d.status == "active"),
            None,
        )

    async def store_version(
        self, document: NewDocument, chunks: Sequence[NewChunk]
    ) -> StoredVersion:
        older = [d for d in self.documents.values() if d.slug == document.slug]
        old = await self.get_active(document.slug)
        if old is not None:
            self.documents[old.id] = dataclasses.replace(old, status="superseded")
        record = DocumentRecord(
            id=uuid.uuid4(),
            slug=document.slug,
            title=document.title,
            filename=document.filename,
            version=max((d.version for d in older), default=0) + 1,
            status="active",
            effective_date=document.effective_date,
            valid_until=document.valid_until,
            content_hash=document.content_hash,
        )
        for d in older:
            self.chunks.pop(d.id, None)
        self.documents[record.id] = record
        self.uploaded_at[record.id] = NOW_UTC + timedelta(seconds=len(self.documents))
        self.chunks[record.id] = list(chunks)
        older_ids = {d.id for d in older}
        rechecked = 0
        for answer in self.verified_answers:
            if answer.status == "active" and older_ids & set(answer.related_document_ids):
                answer.needs_recheck = True
                answer.recheck_reason = RECHECK_DOCUMENT_UPDATED
                rechecked += 1
        return StoredVersion(
            record, superseded_id=None if old is None else old.id, rechecked=rechecked
        )

    async def count_chunks(self, document_id: uuid.UUID) -> int:
        return len(self.chunks.get(document_id, []))

    async def get(self, document_id: uuid.UUID) -> DocumentRecord | None:
        return self.documents.get(document_id)

    async def list_documents(self) -> list[DocumentSummary]:
        newest: dict[str, DocumentRecord] = {}
        for d in self.documents.values():
            if d.slug not in newest or d.version > newest[d.slug].version:
                newest[d.slug] = d
        return [
            DocumentSummary(d, self.uploaded_at.get(d.id, NOW_UTC), len(self.chunks.get(d.id, [])))
            for d in sorted(newest.values(), key=lambda d: (d.title, d.slug))
        ]

    async def retire(self, document_id: uuid.UUID) -> tuple[DocumentRecord, int] | None:
        d = self.documents.get(document_id)
        if d is None or d.status != "active":
            return None
        retired = self.documents[document_id] = dataclasses.replace(d, status="retired")
        self.chunks.pop(document_id, None)
        flagged = 0
        for answer in self.verified_answers:
            if answer.status == "active" and document_id in answer.related_document_ids:
                answer.needs_recheck = True
                answer.recheck_reason = RECHECK_DOCUMENT_RETIRED
                flagged += 1
        return retired, flagged


_STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "the",
        "to",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
    ]
)


def _terms(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in _STOP_WORDS}


class FakeRetrievalRepo:
    """Searches the chunks stored in a FakeDocumentsRepo.

    Full-text search is a simple any-term match (no stemming), ranked by matching terms.
    """

    def __init__(self, documents: FakeDocumentsRepo) -> None:
        self._documents = documents

    def _hits(self, embedding: Sequence[float], today: date) -> list[tuple[ChunkHit, str]]:
        hits = []
        for doc_id, chunks in self._documents.chunks.items():
            doc = self._documents.documents[doc_id]
            if doc.status != "active" or (doc.valid_until is not None and doc.valid_until < today):
                continue
            for i, c in enumerate(chunks):
                hit = ChunkHit(
                    chunk_id=hash((doc_id, i)) & 0x7FFFFFFF,
                    document_id=doc_id,
                    slug=doc.slug,
                    title=doc.title,
                    chunk_index=c.index,
                    heading_path=c.heading_path,
                    text=c.text,
                    page_from=c.page_from,
                    page_to=c.page_to,
                    similarity=cosine(embedding, c.embedding),
                )
                hits.append((hit, f"{c.heading_path or ''} {c.text}"))
        return hits

    async def vector_search(
        self, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[ChunkHit]:
        hits = [h for h, _ in self._hits(embedding, today)]
        return sorted(hits, key=lambda h: (-h.similarity, h.chunk_id))[:limit]

    async def text_search(
        self, query: str, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[ChunkHit]:
        wanted = _terms(query)
        scored = [(len(wanted & _terms(text)), hit) for hit, text in self._hits(embedding, today)]
        matching = [(n, h) for n, h in scored if n > 0]
        return [h for _, h in sorted(matching, key=lambda x: (-x[0], x[1].chunk_id))][:limit]


class FakeLiveDataRepo:
    """In-memory live data; timestamps come from `clock`. FakeRepo links `groups` and `log`
    so a change marks the groups whose latest answer used it stale."""

    def __init__(self, clock: FixedClock | None = None) -> None:
        self.clock = clock or FixedClock()
        self.groups: FakeQuestionGroupsRepo | None = None
        self.log: FakeQuestionLogRepo | None = None
        self.datasets: dict[str, LiveDataset] = {}
        self.facts: dict[str, dict[str, LiveFact]] = {}
        self.changes: dict[str, list[HistoryEntry]] = {}
        self.runs: dict[str, list[SyncRun]] = {}

    async def list_datasets(self) -> list[LiveDataset]:
        return [self.datasets[n] for n in sorted(self.datasets)]

    async def get_dataset(self, name: str) -> LiveDataset | None:
        return self.datasets.get(name)

    async def create_dataset(self, definition: DatasetDef) -> LiveDataset:
        if definition.name in self.datasets:
            raise DatasetExistsError(definition.name)
        dataset = LiveDataset(uuid.uuid4(), definition, "manual", self.clock.now())
        self.datasets[definition.name] = dataset
        self.facts[definition.name] = {}
        self.changes[definition.name] = []
        return dataset

    def _rows(self, dataset: str) -> dict[str, LiveFact]:
        if dataset not in self.datasets:
            raise UnknownDatasetError(dataset)
        return self.facts[dataset]

    async def list_facts(self, dataset: str) -> list[LiveFact]:
        rows = self._rows(dataset)
        return [rows[k] for k in sorted(rows)]

    async def upsert_fact(
        self, dataset: str, key: str, values: Mapping[str, Scalar], changed_by: str
    ) -> FactChange:
        rows = self._rows(dataset)
        old = rows.get(key)
        if old is not None and dict(old.values) == dict(values):
            return "unchanged"
        rows[key] = LiveFact(key, copy.deepcopy(dict(values)), self.clock.now(), changed_by)
        self._record(dataset, key, None if old is None else old.values, values, changed_by)
        return "added" if old is None else "changed"

    async def delete_fact(self, dataset: str, key: str, changed_by: str) -> bool:
        old = self._rows(dataset).pop(key, None)
        if old is None:
            return False
        self._record(dataset, key, old.values, None, changed_by)
        return True

    async def history(self, dataset: str, *, limit: int = 100) -> list[HistoryEntry]:
        self._rows(dataset)
        return list(reversed(self.changes[dataset]))[:limit]

    async def count_rows(self) -> dict[str, int]:
        return {name: len(rows) for name, rows in self.facts.items()}

    async def link_sheet(self, dataset: str, link: SheetLink) -> LiveDataset:
        self._rows(dataset)
        linked = dataclasses.replace(self.datasets[dataset], source="sheet", sheet=link)
        self.datasets[dataset] = linked
        return linked

    async def unlink_sheet(self, dataset: str) -> LiveDataset:
        self._rows(dataset)
        unlinked = dataclasses.replace(self.datasets[dataset], source="manual", sheet=None)
        self.datasets[dataset] = unlinked
        return unlinked

    async def start_sync(self, dataset: str) -> int:
        self._rows(dataset)
        run_id = sum(len(r) for r in self.runs.values()) + 1
        run = SyncRun(run_id, self.clock.now(), None, None, None, None, None, [])
        self.runs.setdefault(dataset, []).append(run)
        return run_id

    async def finish_sync(
        self,
        run_id: int,
        status: str,
        added: int,
        changed: int,
        removed: int,
        errors: list[dict[str, Any]],
    ) -> None:
        for name, runs in self.runs.items():
            for i, run in enumerate(runs):
                if run.id != run_id:
                    continue
                now = self.clock.now()
                runs[i] = dataclasses.replace(
                    run,
                    finished_at=now,
                    status=status,
                    added=added,
                    changed=changed,
                    removed=removed,
                    errors=copy.deepcopy(errors),
                )
                data = self.datasets[name]
                synced = data.last_synced_at if status == "failed" else now
                self.datasets[name] = dataclasses.replace(
                    data, last_sync_status=status, last_synced_at=synced
                )

    async def sync_runs(self, dataset: str, *, limit: int = 20) -> list[SyncRun]:
        self._rows(dataset)
        return list(reversed(self.runs.get(dataset, [])))[:limit]

    def _record(
        self,
        dataset: str,
        key: str,
        old: Mapping[str, Scalar] | None,
        new: Mapping[str, Scalar] | None,
        changed_by: str,
    ) -> None:
        now = self.clock.now()
        self.changes[dataset].append(
            HistoryEntry(
                key,
                None if old is None else dict(old),
                None if new is None else dict(new),
                changed_by,
                now,
            )
        )
        self.datasets[dataset] = dataclasses.replace(self.datasets[dataset], updated_at=now)
        changed = set(changed_fact_ids(dataset, key, old, new))
        if self.groups is None or self.log is None:
            return
        for group in list(self.groups.groups.values()):
            entry = self.log.entries.get(group.latest_log_id or 0)
            if entry is not None and changed & set(entry.live_facts_used):
                self.groups.groups[group.id] = dataclasses.replace(group, latest_answer_stale=True)


@dataclass
class FakeEvalCase:
    question: str
    category: str
    live_checks: list[dict[str, str]]
    verified_answer_id: uuid.UUID
    expected_outcome: str = "answer"
    active: bool = True
    id: uuid.UUID = field(default_factory=uuid.uuid4)


class FakeVerifiedAnswersRepo:
    """In-memory verified answers with embeddings; similarity is exact cosine. FakeRepo links
    `groups` and `eval_cases` for the side effects of revise and retire."""

    def __init__(self, clock: FixedClock | None = None) -> None:
        self.clock = clock or FixedClock()
        self.answers: dict[uuid.UUID, VerifiedAnswer] = {}
        self.embeddings: dict[uuid.UUID, list[float]] = {}
        self.groups: dict[uuid.UUID, QuestionGroup] = {}
        self.eval_cases: list[FakeEvalCase] = []

    async def list_answers(
        self, status: VerifiedStatus | None, *, limit: int, offset: int
    ) -> tuple[list[VerifiedAnswer], int]:
        chosen = [a for a in self.answers.values() if status is None or a.status == status]
        chosen.sort(key=lambda a: str(a.id))
        chosen.sort(key=lambda a: a.approved_at, reverse=True)
        chosen.sort(key=lambda a: not a.needs_recheck)
        return chosen[offset : offset + limit], len(chosen)

    async def revise(self, previous_id: uuid.UUID, edit: Revision) -> VerifiedAnswer:
        previous = self.answers.get(previous_id)
        if previous is None or previous.status != "active":
            raise NotActiveError(str(previous_id))
        self.answers[previous_id] = dataclasses.replace(previous, status="superseded")
        new = self._insert(
            NewVerifiedAnswer(
                question=edit.question,
                answer_template=edit.answer_template,
                embedding=self.embeddings[previous_id]
                if edit.embedding is None
                else list(edit.embedding),
                group_id=previous.group_id,
                related_document_ids=previous.related_document_ids,
                review_by=edit.review_by,
                approved_by=edit.approved_by,
            ),
            previous.version + 1,
            previous_id,
        )
        for gid, g in self.groups.items():
            if g.verified_answer_id == previous_id:
                self.groups[gid] = dataclasses.replace(g, verified_answer_id=new.id)
        for case in self.eval_cases:
            if case.verified_answer_id == previous_id:
                case.verified_answer_id = new.id
                case.question = edit.question
                case.live_checks = [dict(c) for c in edit.live_checks]
        return new

    async def retire(self, answer_id: uuid.UUID) -> VerifiedAnswer:
        answer = self.answers.get(answer_id)
        if answer is None or answer.status != "active":
            raise NotActiveError(str(answer_id))
        retired = self.answers[answer_id] = dataclasses.replace(answer, status="retired")
        g = self.groups.get(answer.group_id) if answer.group_id else None
        if g is not None and g.review_status == "approved":
            self.groups[g.id] = dataclasses.replace(g, review_status="needs_review")
        for case in self.eval_cases:
            if case.verified_answer_id == answer_id:
                case.active = False
        return retired

    async def mark_rechecked(
        self, answer_id: uuid.UUID, *, review_by: date | None
    ) -> VerifiedAnswer:
        answer = self.answers.get(answer_id)
        if answer is None or answer.status != "active":
            raise NotActiveError(str(answer_id))
        self.answers[answer_id] = dataclasses.replace(
            answer, needs_recheck=False, recheck_reason=None, review_by=review_by
        )
        return self.answers[answer_id]

    async def search(
        self, embedding: Sequence[float], *, today: date, limit: int
    ) -> list[VerifiedMatch]:
        matches = [
            VerifiedMatch(a, cosine(embedding, self.embeddings[a.id]))
            for a in self.answers.values()
            if a.status == "active" and (a.review_by is None or a.review_by >= today)
        ]
        return sorted(matches, key=lambda m: (-m.similarity, str(m.answer.id)))[:limit]

    async def create(self, answer: NewVerifiedAnswer) -> VerifiedAnswer:
        return self._insert(answer, 1, None)

    async def new_version(
        self, previous_id: uuid.UUID, answer: NewVerifiedAnswer
    ) -> VerifiedAnswer:
        previous = self.answers.get(previous_id)
        if previous is None or previous.status != "active":
            raise NotActiveError(str(previous_id))
        self.answers[previous_id] = dataclasses.replace(previous, status="superseded")
        return self._insert(answer, previous.version + 1, previous_id)

    async def get(self, answer_id: uuid.UUID) -> VerifiedAnswer | None:
        return self.answers.get(answer_id)

    async def history(self, answer_id: uuid.UUID) -> list[VerifiedAnswer]:
        if answer_id not in self.answers:
            return []
        first = self.answers[answer_id]
        while first.supersedes_id is not None:
            first = self.answers[first.supersedes_id]
        chain = [first]
        while nxt := next(
            (a for a in self.answers.values() if a.supersedes_id == chain[-1].id), None
        ):
            chain.append(nxt)
        return chain

    async def flag_recheck(self, answer_id: uuid.UUID, reason: str) -> None:
        if answer_id in self.answers:
            self.answers[answer_id] = dataclasses.replace(
                self.answers[answer_id], needs_recheck=True, recheck_reason=reason
            )

    def _insert(
        self, answer: NewVerifiedAnswer, version: int, supersedes_id: uuid.UUID | None
    ) -> VerifiedAnswer:
        record = VerifiedAnswer(
            id=uuid.uuid4(),
            question=answer.question,
            answer_template=answer.answer_template,
            version=version,
            status="active",
            supersedes_id=supersedes_id,
            group_id=answer.group_id,
            related_document_ids=tuple(answer.related_document_ids),
            review_by=answer.review_by,
            needs_recheck=False,
            recheck_reason=None,
            approved_by=answer.approved_by,
            approved_at=self.clock.now(),
        )
        self.answers[record.id] = record
        self.embeddings[record.id] = list(answer.embedding)
        return record


@dataclass(frozen=True)
class FakeQuestionGroup:
    """Test input for `FakeQuestionGroupsRepo.add`; groups without an embedding are never
    near anything."""

    canonical_question: str
    ask_count: int = 1
    review_status: ReviewStatus = "needs_review"
    last_asked: datetime = datetime(2027, 1, 9, 4, 15, tzinfo=UTC)
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    embedding: Sequence[float] | None = None


class FakeQuestionGroupsRepo:
    """In-memory groups. `verified` (for has_active_verified) is set by FakeRepo."""

    def __init__(self, verified: "FakeVerifiedAnswersRepo | None" = None) -> None:
        self.verified = verified
        self.groups: dict[uuid.UUID, QuestionGroup] = {}
        self.embeddings: dict[uuid.UUID, list[float] | None] = {}

    def add(self, group: FakeQuestionGroup) -> None:
        self.groups[group.id] = QuestionGroup(
            id=group.id,
            canonical_question=group.canonical_question,
            ask_count=group.ask_count,
            first_asked=group.last_asked,
            last_asked=group.last_asked,
            latest_log_id=None,
            latest_answer=None,
            latest_confidence=None,
            latest_outcome=None,
            latest_answer_stale=False,
            review_status=group.review_status,
            flags=(),
            admin_note=None,
            verified_answer_id=None,
            topic=None,
        )
        self.embeddings[group.id] = None if group.embedding is None else list(group.embedding)

    async def top_approved_questions(self, *, limit: int) -> list[str]:
        approved = [g for g in self.groups.values() if g.review_status == "approved"]
        approved.sort(key=lambda g: (-g.ask_count, -g.last_asked.timestamp(), str(g.id)))
        return [g.canonical_question for g in approved[:limit]]

    def _has_active_verified(self, group_id: uuid.UUID) -> bool:
        if self.verified is None:
            return False
        return any(
            a.group_id == group_id and a.status == "active" for a in self.verified.answers.values()
        )

    async def nearest(self, embedding: Sequence[float], *, limit: int) -> list[GroupCandidate]:
        scored = []
        for g in self.groups.values():
            vector = self.embeddings[g.id]
            similarity = 0.0 if vector is None else cosine(embedding, vector)
            scored.append(
                GroupCandidate(
                    g.id,
                    g.canonical_question,
                    g.review_status,
                    self._has_active_verified(g.id),
                    similarity,
                )
            )
        return sorted(scored, key=lambda c: (-c.similarity, str(c.id)))[:limit]

    async def create(
        self,
        canonical_question: str,
        embedding: Sequence[float],
        latest: LatestAnswer,
        review_status: ReviewStatus,
    ) -> uuid.UUID:
        group = QuestionGroup(
            id=uuid.uuid4(),
            canonical_question=canonical_question,
            ask_count=1,
            first_asked=latest.asked_at,
            last_asked=latest.asked_at,
            latest_log_id=latest.log_id,
            latest_answer=latest.answer,
            latest_confidence=latest.confidence,
            latest_outcome=latest.outcome,
            latest_answer_stale=False,
            review_status=review_status,
            flags=(),
            admin_note=None,
            verified_answer_id=None,
            topic=None,
        )
        self.groups[group.id] = group
        self.embeddings[group.id] = list(embedding)
        return group.id

    async def record_ask(
        self,
        group_id: uuid.UUID,
        latest: LatestAnswer,
        *,
        seen_status: ReviewStatus,
        new_status: ReviewStatus,
    ) -> None:
        g = self.groups.get(group_id)
        if g is None:
            return
        self.groups[group_id] = dataclasses.replace(
            g,
            ask_count=g.ask_count + 1,
            last_asked=max(g.last_asked, latest.asked_at),
            latest_log_id=latest.log_id,
            latest_answer=latest.answer,
            latest_confidence=latest.confidence,
            latest_outcome=latest.outcome,
            latest_answer_stale=False,
            review_status=new_status if g.review_status == seen_status else g.review_status,
        )

    async def get(self, group_id: uuid.UUID) -> QuestionGroup | None:
        return self.groups.get(group_id)

    async def edit(
        self,
        group_id: uuid.UUID,
        *,
        canonical_question: str,
        embedding: Sequence[float] | None,
        topic: str | None,
    ) -> QuestionGroup | None:
        g = self.groups.get(group_id)
        if g is None:
            return None
        self.groups[group_id] = dataclasses.replace(
            g, canonical_question=canonical_question, topic=topic
        )
        if embedding is not None:
            self.embeddings[group_id] = list(embedding)
        return self.groups[group_id]

    async def flag_thumbs_down(self, group_id: uuid.UUID) -> None:
        g = self.groups.get(group_id)
        if g is None:
            return
        flags = g.flags if "thumbs_down" in g.flags else (*g.flags, "thumbs_down")
        self.groups[group_id] = dataclasses.replace(g, review_status="needs_review", flags=flags)


@dataclass(frozen=True)
class FakeReviewAction:
    group_id: uuid.UUID | None
    action: str
    edited: bool | None
    created_at: datetime


class FakeReviewRepo:
    """Review lists and actions over the fake groups, log and verified answers (FakeRepo
    links them). `eval_cases` records what approval creates."""

    def __init__(self) -> None:
        self.groups_repo: FakeQuestionGroupsRepo | None = None
        self.log: FakeQuestionLogRepo | None = None
        self.verified: FakeVerifiedAnswersRepo | None = None
        self.eval_cases: list[FakeEvalCase] = []
        self.actions: list[FakeReviewAction] = []  # review_actions rows

    def _groups(self) -> dict[uuid.UUID, QuestionGroup]:
        assert self.groups_repo is not None
        return self.groups_repo.groups

    def _log(self, log_id: int | None) -> NewLogEntry | None:
        assert self.log is not None
        return None if log_id is None else self.log.entries.get(log_id)

    def _item(self, g: QuestionGroup) -> QueueItem:
        entry = self._log(g.latest_log_id)
        return QueueItem(
            g.id,
            g.canonical_question,
            g.topic,
            g.ask_count,
            g.first_asked,
            g.last_asked,
            g.review_status,
            g.flags,
            g.admin_note,
            g.latest_confidence,
            g.latest_outcome,
            None if entry is None else entry.fallback_reason,
        )

    async def groups(
        self, which: GroupList, *, limit: int, offset: int
    ) -> tuple[list[QueueItem], int]:
        groups = list(self._groups().values())
        if which == "unanswered":
            chosen = [
                g
                for g in groups
                if g.review_status == "needs_review"
                and g.latest_confidence is not None
                and g.latest_confidence < 100
            ]
            chosen.sort(key=lambda g: (-g.ask_count, -g.last_asked.timestamp(), str(g.id)))
        else:
            chosen = [g for g in groups if "thumbs_down" in g.flags]
            chosen.sort(key=lambda g: (-g.last_asked.timestamp(), str(g.id)))
        return [self._item(g) for g in chosen[offset : offset + limit]], len(chosen)

    async def recheck(
        self, *, today: date, limit: int, offset: int
    ) -> tuple[list[RecheckItem], int]:
        assert self.verified is not None
        chosen = [
            a
            for a in self.verified.answers.values()
            if a.status == "active"
            and (a.needs_recheck or (a.review_by is not None and a.review_by < today))
        ]
        chosen.sort(key=lambda a: (not a.needs_recheck, a.review_by or date.max, a.approved_at))
        items = [
            RecheckItem(
                a.id,
                a.question,
                a.version,
                a.group_id,
                a.needs_recheck,
                a.recheck_reason,
                a.review_by,
            )
            for a in chosen[offset : offset + limit]
        ]
        return items, len(chosen)

    async def group_detail(self, group_id: uuid.UUID, *, recent: int) -> GroupDetail | None:
        assert self.log is not None
        g = self._groups().get(group_id)
        if g is None:
            return None
        entry = self._log(g.latest_log_id)
        latest = None
        if entry is not None:
            latest = LogDetail(
                entry.created_at,
                entry.outcome,
                entry.llm_confidence,
                entry.final_confidence,
                entry.checks if isinstance(entry.checks, dict) else None,
                entry.draft_answer,
                entry.answer_shown,
                [s for s in entry.sources if isinstance(s, dict)]
                if isinstance(entry.sources, list)
                else [],
                tuple(entry.live_facts_used),
                entry.fallback_reason,
                entry.model,
            )
        asked = sorted(
            (
                (e.created_at, log_id, e)
                for log_id, e in self.log.entries.items()
                if self.log.group_ids.get(log_id) == group_id
            ),
            key=lambda t: (t[0], t[1]),
            reverse=True,
        )[:recent]
        recent_questions = [
            AskedQuestion(e.created_at, e.question_masked, e.outcome, e.final_confidence)
            for _, _, e in asked
        ]
        return GroupDetail(g, latest, recent_questions)

    async def approve(
        self,
        group_id: uuid.UUID,
        answer: NewVerifiedAnswer,
        case: NewEvalCase,
        *,
        edited: bool,
        at: datetime,
    ) -> uuid.UUID | None:
        assert self.groups_repo is not None and self.verified is not None
        g = self._groups().get(group_id)
        if g is None:
            return None
        if self.groups_repo._has_active_verified(group_id):
            raise AlreadyApprovedError(str(group_id))
        embedding = self.groups_repo.embeddings.get(group_id) or [0.0]
        created = await self.verified.create(
            dataclasses.replace(answer, group_id=group_id, embedding=embedding)
        )
        flags = tuple(f for f in g.flags if f not in ("thumbs_down", "docs_missing"))
        self._groups()[group_id] = dataclasses.replace(
            g, review_status="approved", verified_answer_id=created.id, flags=flags
        )
        self.eval_cases.append(
            FakeEvalCase(
                case.question,
                case.category,
                [dict(c) for c in case.live_checks],
                created.id,
                case.expected_outcome,
            )
        )
        self.actions.append(FakeReviewAction(group_id, "approved", edited, at))
        return created.id

    async def mark_out_of_scope(
        self, group_id: uuid.UUID, note: str | None, *, at: datetime
    ) -> bool:
        g = self._groups().get(group_id)
        if g is None:
            return False
        flags = tuple(f for f in g.flags if f != "thumbs_down")
        self._groups()[group_id] = dataclasses.replace(
            g, review_status="out_of_scope", admin_note=note, flags=flags
        )
        self.actions.append(FakeReviewAction(group_id, "out_of_scope", None, at))
        return True

    async def mark_docs_missing(self, group_id: uuid.UUID, note: str, *, at: datetime) -> bool:
        g = self._groups().get(group_id)
        if g is None:
            return False
        flags = tuple(f for f in g.flags if f not in ("thumbs_down", "docs_missing"))
        self._groups()[group_id] = dataclasses.replace(
            g, review_status="needs_review", admin_note=note, flags=(*flags, "docs_missing")
        )
        self.actions.append(FakeReviewAction(group_id, "docs_missing", None, at))
        return True


class FakeReportsRepo:
    """Report reads over the other fakes (FakeRepo links them)."""

    def __init__(
        self,
        log: FakeQuestionLogRepo,
        groups: FakeQuestionGroupsRepo,
        review: FakeReviewRepo,
        verified: FakeVerifiedAnswersRepo,
    ) -> None:
        self.log, self.groups_repo, self.review, self.verified = log, groups, review, verified

    def _rows(self) -> list[LogRow]:
        ordered = sorted(self.log.entries.items(), key=lambda item: (item[1].created_at, item[0]))
        return [
            LogRow(
                e.created_at,
                e.session_id,
                e.outcome,
                e.llm_confidence,
                e.final_confidence,
                self.log.feedback.get(log_id),
                e.latency_ms,
                self.log.group_ids.get(log_id),
            )
            for log_id, e in ordered
        ]

    async def log_between(self, start: datetime, end: datetime) -> list[LogRow]:
        return [r for r in self._rows() if start <= r.created_at < end]

    async def last_log(self, n: int) -> list[LogRow]:
        return self._rows()[-n:] if n > 0 else []

    def _group_row(self, g: QuestionGroup) -> GroupRow:
        return GroupRow(
            g.id,
            g.canonical_question,
            g.ask_count,
            g.last_asked,
            g.review_status,
            tuple(g.flags),
            g.topic,
            g.admin_note,
        )

    def _most_asked(self, groups: Iterable[QuestionGroup]) -> list[QuestionGroup]:
        chosen = sorted(groups, key=lambda g: str(g.id))
        chosen.sort(key=lambda g: (g.ask_count, g.last_asked), reverse=True)
        return chosen

    async def top_groups(self, limit: int) -> list[GroupRow]:
        return [self._group_row(g) for g in self._most_asked(self.groups_repo.groups.values())][
            :limit
        ]

    async def unmet_demand(self, limit: int) -> list[GroupRow]:
        unmet = [
            g
            for g in self.groups_repo.groups.values()
            if g.review_status == "out_of_scope" or "docs_missing" in g.flags
        ]
        return [self._group_row(g) for g in self._most_asked(unmet)][:limit]

    async def topic_counts(self) -> dict[str | None, int]:
        return dict(Counter(g.topic for g in self.groups_repo.groups.values()))

    async def groups(self, ids: Sequence[uuid.UUID]) -> list[GroupRow]:
        return [self._group_row(g) for g in self.groups_repo.groups.values() if g.id in ids]

    async def unanswered(self, limit: int) -> list[GroupRow]:
        waiting = [g for g in self.groups_repo.groups.values() if g.review_status == "needs_review"]
        waiting.sort(key=lambda g: str(g.id))
        waiting.sort(key=lambda g: (g.ask_count, g.last_asked), reverse=True)
        return [self._group_row(g) for g in waiting[:limit]]

    async def review_actions(self, start: datetime, end: datetime) -> list[ActionRow]:
        return [
            ActionRow(a.group_id, a.action, a.edited, a.created_at)
            for a in self.review.actions
            if start <= a.created_at < end
        ]

    async def freshness(self, today: date) -> FreshnessCounts:
        stale = sum(g.latest_answer_stale for g in self.groups_repo.groups.values())
        recheck = sum(
            a.status == "active"
            and (a.needs_recheck or (a.review_by is not None and a.review_by < today))
            for a in self.verified.answers.values()
        )
        return FreshnessCounts(stale, recheck)


class FakeCleanupRepo:
    """Cleanup over the fake log, groups and verified answers (FakeRepo links them)."""

    def __init__(
        self,
        log: FakeQuestionLogRepo,
        groups: FakeQuestionGroupsRepo,
        verified: FakeVerifiedAnswersRepo,
    ) -> None:
        self.log, self.groups, self.verified = log, groups, verified

    async def delete_logs_before(self, cutoff: datetime) -> int:
        old = [i for i, e in self.log.entries.items() if e.created_at < cutoff]
        for log_id in old:
            del self.log.entries[log_id]
            self.log.group_ids.pop(log_id, None)
            self.log.feedback.pop(log_id, None)
        self.log.rows = [r for r in self.log.rows if r.created_at >= cutoff]
        for g in list(self.groups.groups.values()):
            if g.latest_log_id in old:
                self.groups.groups[g.id] = dataclasses.replace(g, latest_log_id=None)
        return len(old)

    async def flag_review_passed(self, today: date) -> int:
        due = [
            a
            for a in self.verified.answers.values()
            if a.status == "active"
            and not a.needs_recheck
            and a.review_by is not None
            and a.review_by < today
        ]
        for a in due:
            self.verified.answers[a.id] = dataclasses.replace(
                a, needs_recheck=True, recheck_reason=REVIEW_DATE_PASSED
            )
        return len(due)


class FakeEvalCasesRepo:
    """Manual evaluation cases by slug, with their `active` flag and row id."""

    def __init__(self) -> None:
        self.cases: dict[str, tuple[EvalCaseDef, bool]] = {}
        self.ids: dict[str, uuid.UUID] = {}
        # Cases from approval: `production` is what approved_cases() reads (the production
        # database), `approved` what import_approved() wrote: id -> (case, verified id, active).
        self.production: list[ApprovedCase] = []
        self.approved: dict[uuid.UUID, tuple[ApprovedCase, uuid.UUID, bool]] = {}
        self.approvals: list[FakeEvalCase] | None = None
        self.verified: FakeVerifiedAnswersRepo | None = None
        self.documents: FakeDocumentsRepo | None = None

    async def seed_manual(self, cases: Sequence[EvalCaseDef]) -> SeedCounts:
        added = changed = unchanged = 0
        for case in cases:
            current = self.cases.get(case.slug)
            if current is None:
                added += 1
                self.ids[case.slug] = uuid.uuid4()
            elif current == (case, True):
                unchanged += 1
            else:
                changed += 1
            self.cases[case.slug] = (case, True)
        wanted = {c.slug for c in cases}
        gone = [s for s, (c, active) in self.cases.items() if active and s not in wanted]
        for slug in gone:
            self.cases[slug] = (self.cases[slug][0], False)
        return SeedCounts(added, changed, unchanged, len(gone))

    async def manual_cases(self) -> list[tuple[EvalCaseDef, bool]]:
        return [self.cases[s] for s in sorted(self.cases)]

    async def approved_cases(self) -> list[ApprovedCase]:
        """`production`, then the cases approval wrote (FakeRepo links `approvals`)."""
        derived = []
        for c in self.approvals if self.approvals is not None else []:
            answer = (
                None if self.verified is None else self.verified.answers.get(c.verified_answer_id)
            )
            if not c.active or answer is None or answer.status != "active":
                continue
            slugs = set()
            if self.documents is not None:
                slugs = {
                    self.documents.documents[d].slug
                    for d in answer.related_document_ids
                    if d in self.documents.documents
                }
            derived.append(
                ApprovedCase(
                    c.id,
                    c.question,
                    c.expected_outcome,  # type: ignore[arg-type]
                    tuple(dict(x) for x in c.live_checks),
                    answer.question,
                    answer.answer_template,
                    answer.review_by,
                    tuple(sorted(slugs)),
                )
            )
        return [*self.production, *derived]

    async def import_approved(
        self, items: Sequence[tuple[ApprovedCase, uuid.UUID]]
    ) -> tuple[int, int]:
        wanted = {case.case_id for case, _ in items}
        deactivated = 0
        for case_id, (case, verified_id, active) in list(self.approved.items()):
            if active and case_id not in wanted:
                self.approved[case_id] = (case, verified_id, False)
                deactivated += 1
        for case, verified_id in items:
            self.approved[case.case_id] = (case, verified_id, True)
        return len(items), deactivated

    def approved_def(self, case: ApprovedCase) -> EvalCaseDef:
        return EvalCaseDef(
            case_label(case.case_id, None),
            case.question,
            "verified",
            case.expected_outcome,
            live_checks=case.live_checks,
        )


_VERDICT_ORDER = {"wrong": 0, "safe_fallback": 1, "correct": 2}


class FakeEvalRunsRepo:
    """Runs and results over FakeEvalCasesRepo's cases (FakeRepo links them)."""

    def __init__(self, cases: FakeEvalCasesRepo | None = None) -> None:
        self.cases = cases or FakeEvalCasesRepo()
        self.runs: dict[uuid.UUID, EvalRun] = {}
        self.result_rows: dict[uuid.UUID, list[NewResult]] = {}

    async def active_cases(self) -> list[StoredCase]:
        manual = [
            StoredCase(self.cases.ids[slug], "manual", case)
            for slug, (case, active) in sorted(self.cases.cases.items())
            if active
        ]
        approved = [
            StoredCase(case_id, "verified_answer", self.cases.approved_def(case))
            for case_id, (case, _, active) in self.cases.approved.items()
            if active
        ]
        return manual + approved

    async def start_run(self, run: NewRun) -> EvalRun:
        stored = EvalRun(
            uuid.uuid4(),
            run.started_at,
            None,
            run.model,
            run.embedding_model,
            copy.deepcopy(dict(run.settings)),
            run.git_sha,
            None,
        )
        self.runs[stored.id] = stored
        self.result_rows[stored.id] = []
        return stored

    async def add_result(self, run_id: uuid.UUID, result: NewResult) -> None:
        if any(r.case_id == result.case_id for r in self.result_rows[run_id]):
            raise ValueError("duplicate result for a case in one run")
        self.result_rows[run_id].append(result)

    async def finish_run(
        self, run_id: uuid.UUID, finished_at: datetime, totals: Mapping[str, Any]
    ) -> None:
        self.runs[run_id] = dataclasses.replace(
            self.runs[run_id], finished_at=finished_at, totals=copy.deepcopy(dict(totals))
        )

    async def list_runs(self, *, limit: int, offset: int) -> tuple[list[EvalRun], int]:
        ordered = sorted(self.runs.values(), key=lambda r: str(r.id))
        ordered.sort(key=lambda r: r.started_at, reverse=True)
        return ordered[offset : offset + limit], len(ordered)

    async def get_run(self, run_id: uuid.UUID) -> EvalRun | None:
        return self.runs.get(run_id)

    async def previous_run(self, run_id: uuid.UUID) -> EvalRun | None:
        run = self.runs.get(run_id)
        if run is None:
            return None
        earlier = [
            r
            for r in self.runs.values()
            if r.id != run_id and r.finished_at is not None and r.started_at < run.started_at
        ]
        return max(earlier, key=lambda r: r.started_at, default=None)

    async def results(self, run_id: uuid.UUID) -> list[RunResult]:
        by_id = {self.cases.ids[slug]: case for slug, (case, _) in self.cases.cases.items()}
        approved = {i: self.cases.approved_def(c) for i, (c, _, _) in self.cases.approved.items()}
        out = []
        for r in self.result_rows.get(run_id, []):
            case = by_id.get(r.case_id) or approved[r.case_id]
            out.append(
                RunResult(
                    r.case_id,
                    None if r.case_id in approved else case.slug,
                    case.question,
                    case.category,
                    case.expected_outcome,
                    r.outcome,
                    r.verdict,
                    r.llm_confidence,
                    r.final_confidence,
                    r.answer,
                    r.notes,
                )
            )
        out.sort(
            key=lambda r: (
                _VERDICT_ORDER[r.verdict],
                r.category or "",
                case_label(r.case_id, r.slug),
            )
        )
        return out

    async def publish(self, run: EvalRun, results: Sequence[PublishedResult]) -> bool:
        if run.id in self.runs:
            return False
        self.runs[run.id] = copy.deepcopy(run)
        self.result_rows[run.id] = []
        for r in results:
            if r.case_id is not None:
                if r.case_id not in self.cases.approved:
                    continue
            elif r.case.slug not in self.cases.ids:
                self.cases.ids[r.case.slug] = uuid.uuid4()
                self.cases.cases[r.case.slug] = (r.case, True)
            self.result_rows[run.id].append(
                NewResult(
                    r.case_id if r.case_id is not None else self.cases.ids[r.case.slug],
                    r.outcome,
                    r.verdict,
                    r.llm_confidence,
                    r.final_confidence,
                    r.answer,
                    r.notes,
                )
            )
        return True


@dataclass(frozen=True)
class FakeRepo(Repos):
    settings: FakeSettingsRepo = field(default_factory=FakeSettingsRepo)
    question_log: FakeQuestionLogRepo = field(default_factory=FakeQuestionLogRepo)
    documents: FakeDocumentsRepo = field(default_factory=FakeDocumentsRepo)
    retrieval: FakeRetrievalRepo = field(init=False)
    live_data: FakeLiveDataRepo = field(default_factory=FakeLiveDataRepo)
    verified: FakeVerifiedAnswersRepo = field(default_factory=FakeVerifiedAnswersRepo)
    question_groups: FakeQuestionGroupsRepo = field(default_factory=FakeQuestionGroupsRepo)
    review: FakeReviewRepo = field(default_factory=FakeReviewRepo)
    eval_cases: FakeEvalCasesRepo = field(default_factory=FakeEvalCasesRepo)
    eval_runs: FakeEvalRunsRepo = field(init=False)
    reports: FakeReportsRepo = field(init=False)
    cleanup: FakeCleanupRepo = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "eval_runs", FakeEvalRunsRepo(self.eval_cases))
        object.__setattr__(
            self,
            "reports",
            FakeReportsRepo(self.question_log, self.question_groups, self.review, self.verified),
        )
        object.__setattr__(
            self, "cleanup", FakeCleanupRepo(self.question_log, self.question_groups, self.verified)
        )
        object.__setattr__(self, "retrieval", FakeRetrievalRepo(self.documents))
        if self.question_groups.verified is None:
            self.question_groups.verified = self.verified
        self.live_data.groups = self.question_groups
        self.live_data.log = self.question_log
        self.review.groups_repo = self.question_groups
        self.review.log = self.question_log
        self.review.verified = self.verified
        self.verified.groups = self.question_groups.groups
        self.verified.eval_cases = self.review.eval_cases
        self.eval_cases.approvals = self.review.eval_cases
        self.eval_cases.verified = self.verified
        self.eval_cases.documents = self.documents


class FakeSheets:
    """Scripted sheets for the sync: `sheets[sheet_id]` is the rows of every range, or an
    exception to raise. Records each read."""

    def __init__(self, email: str | None = "sync@demo-project.iam.gserviceaccount.com") -> None:
        self.sheets: dict[str, list[list[Cell]] | Exception] = {}
        self.reads: list[tuple[str, str]] = []
        self.email = email

    @property
    def service_account_email(self) -> str | None:
        return self.email

    async def read(self, sheet_id: str, sheet_range: str) -> list[list[Cell]]:
        self.reads.append((sheet_id, sheet_range))
        found = self.sheets.get(sheet_id)
        if found is None:
            raise SheetReadError("No sheet with that link.")
        if isinstance(found, Exception):
            raise found
        return copy.deepcopy(found)
