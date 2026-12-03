"""All SQL lives here: parameterised queries, one module per area.

Code outside `app/repo/` depends only on `Repos` and the area protocols, never on psycopg,
so tests can pass `tests.fakes.FakeRepo` instead. Each area is added by the issue that
first needs it (documents #9, retrieval #10, live data #12, logging and groups #18, ...).
"""

from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool

from app.repo.documents import DocumentsRepo, PgDocumentsRepo
from app.repo.live_data import LiveDataRepo, PgLiveDataRepo
from app.repo.question_groups import PgQuestionGroupsRepo, QuestionGroupsRepo
from app.repo.question_log import PgQuestionLogRepo, QuestionLogRepo
from app.repo.retrieval import PgRetrievalRepo, RetrievalRepo
from app.repo.review import PgReviewRepo, ReviewRepo
from app.repo.settings import PgSettingsRepo, SettingsRepo
from app.repo.verified import PgVerifiedAnswersRepo, VerifiedAnswersRepo


@dataclass(frozen=True)
class Repos:
    settings: SettingsRepo
    question_log: QuestionLogRepo
    documents: DocumentsRepo
    retrieval: RetrievalRepo
    live_data: LiveDataRepo
    verified: VerifiedAnswersRepo
    question_groups: QuestionGroupsRepo
    review: ReviewRepo


def postgres_repos(pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> Repos:
    return Repos(
        settings=PgSettingsRepo(pool),
        question_log=PgQuestionLogRepo(pool),
        documents=PgDocumentsRepo(pool),
        retrieval=PgRetrievalRepo(pool),
        live_data=PgLiveDataRepo(pool),
        verified=PgVerifiedAnswersRepo(pool),
        question_groups=PgQuestionGroupsRepo(pool),
        review=PgReviewRepo(pool),
    )
