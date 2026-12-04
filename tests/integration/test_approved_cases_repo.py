"""Cases from approval, read from production and copied into the test database (#77): the
EvalCasesRepo methods `approved_cases` and `import_approved`, on the fakes and on Postgres."""

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime

import pytest
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

from app.repo import Repos, postgres_repos
from app.repo.db import create_pool
from app.repo.documents import NewChunk, NewDocument
from app.repo.eval_cases import ApprovedCase
from app.repo.eval_runs import EvalRun, PublishedResult
from app.repo.question_groups import LatestAnswer
from app.repo.review import NewEvalCase
from app.repo.verified import NewVerifiedAnswer
from tests.fakes import KATHMANDU, FakeRepo

DIM = 768
NOW = datetime(2027, 1, 9, 10, 0, tzinfo=KATHMANDU)
CHECK = {"dataset": "trek_prices", "key": "abc", "field": "price_usd"}


def axis(i: int) -> list[float]:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


async def approve(
    repos: Repos, question: str, template: str, i: int, related: tuple[uuid.UUID, ...] = ()
) -> uuid.UUID:
    latest = LatestAnswer(None, NOW, "draft", 40, "fallback")
    group_id = await repos.question_groups.create(question, axis(i), latest, "needs_review")
    verified_id = await repos.review.approve(
        group_id,
        NewVerifiedAnswer(
            question, template, (), review_by=date(2027, 6, 1), related_document_ids=related
        ),
        NewEvalCase(question, [CHECK] if "{" in template else []),
        edited=False,
        at=NOW,
    )
    assert verified_id is not None
    return verified_id


class ApprovedCasesContract:
    """Subclasses provide a `repos` fixture."""

    async def test_approved_cases(self, repos: Repos) -> None:
        document = await repos.documents.store_version(
            NewDocument("abc-trek", "ABC", "abc.md", "text/markdown", date(2026, 12, 1), None, "h"),
            [NewChunk(0, "ABC.", None, None, None, axis(9))],
        )
        doc_id = document.document.id
        template = "{trek_prices.price_usd:abc|usd}."
        await approve(repos, "ABC price?", template, 1, (doc_id,))
        await approve(repos, "Retired?", "No.", 2)
        retired = await approve(repos, "Retired?", "No.", 3)
        await repos.verified.retire(retired)
        manual = await repos.verified.create(
            NewVerifiedAnswer("Linked?", "Yes.", axis(4), related_document_ids=(doc_id,))
        )
        assert manual  # a verified answer without a case: not listed

        cases = await repos.eval_cases.approved_cases()
        assert [(c.question, c.answer_template) for c in cases] == [
            ("ABC price?", "{trek_prices.price_usd:abc|usd}."),
            ("Retired?", "No."),
        ]
        first = cases[0]
        assert (first.expected_outcome, first.live_checks) == ("answer", (CHECK,))
        assert (first.answer_question, first.review_by) == ("ABC price?", date(2027, 6, 1))
        assert first.related_documents == ("abc-trek",)
        assert cases[1].related_documents == ()

    async def test_import_approved(self, repos: Repos) -> None:
        verified = await repos.verified.create(NewVerifiedAnswer("Q?", "A.", axis(1)))
        one = ApprovedCase(uuid.uuid4(), "One?", "answer", (CHECK,), "One?", "A.")
        two = ApprovedCase(uuid.uuid4(), "Two?", "fallback", (), "Two?", "B.")

        assert await repos.eval_cases.import_approved([(one, verified.id), (two, verified.id)]) == (
            2,
            0,
        )
        cases = {c.id: c for c in await repos.eval_runs.active_cases()}
        assert cases[one.case_id].origin == "verified_answer"
        assert cases[one.case_id].case.slug == f"verified-{one.case_id.hex[:8]}"
        assert cases[one.case_id].case.category == "verified"
        assert cases[one.case_id].case.live_checks == (CHECK,)
        assert cases[two.case_id].case.expected_outcome == "fallback"

        edited = ApprovedCase(one.case_id, "One again?", "answer", (), "One again?", "C.")
        assert await repos.eval_cases.import_approved([(edited, verified.id)]) == (1, 1)
        cases = {c.id: c for c in await repos.eval_runs.active_cases()}
        assert set(cases) == {one.case_id}  # two is kept for its history, but inactive
        assert cases[one.case_id].case.question == "One again?"

        # A run's result for a case from approval is published by its id.
        run = EvalRun(uuid.uuid4(), NOW, NOW, "m", "e", {}, None, {"cases": 2})
        published = [
            PublishedResult(
                cases[one.case_id].case,
                "answered",
                "correct",
                100,
                100,
                "x",
                None,
                case_id=one.case_id,
            ),
            PublishedResult(
                cases[one.case_id].case,
                "answered",
                "wrong",
                100,
                100,
                "y",
                None,
                case_id=uuid.uuid4(),
            ),  # unknown here: left out
        ]
        assert await repos.eval_runs.publish(run, published) is True
        stored = await repos.eval_runs.results(run.id)
        assert [(r.case_id, r.verdict) for r in stored] == [(one.case_id, "correct")]


class TestFakeApprovedCases(ApprovedCasesContract):
    @pytest.fixture
    def repos(self) -> Repos:
        return FakeRepo()


class TestPgApprovedCases(ApprovedCasesContract):
    @pytest.fixture
    async def pool(
        self, database_url: str, schema: str, db: AsyncConnection[DictRow]
    ) -> AsyncIterator[AsyncConnectionPool[AsyncConnection[DictRow]]]:
        pool = create_pool(database_url, schema=schema)
        await pool.open()
        try:
            yield pool
        finally:
            await pool.close()

    @pytest.fixture
    def repos(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> Repos:
        return postgres_repos(pool)
