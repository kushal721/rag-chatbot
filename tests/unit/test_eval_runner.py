"""The evaluation runner with fakes: database guard, a scripted run, and --prepare."""

import dataclasses
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr

from app.business import load_business_config
from app.config import Settings
from app.pipeline.answer import PipelineDeps
from app.pipeline.generate import load_prompt
from app.repo.documents import NewChunk, NewDocument
from app.repo.eval_cases import ApprovedCase, EvalCaseDef
from app.repo.eval_runs import StoredCase
from app.repo.live_data import DatasetDef, FieldDef
from app.repo.verified import NewVerifiedAnswer
from app.reports.eval_prepare import PrepareError, prepare
from app.reports.eval_runner import (
    EVAL_NOW,
    Evaluation,
    RefusedError,
    evaluate,
    evaluation_database_url,
    headline,
    main,
    model_name,
    publish,
    report_path,
    select_cases,
)
from tests.fakes import FakeEmbedder, FakeEvalRunsRepo, FakeLLM, FakeRepo, FixedClock

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "data" / "seed"
DOCS = ROOT / "data" / "sample-docs"
BUSINESS = load_business_config(ROOT / "app" / "business.json")
TZ = ZoneInfo("Asia/Kathmandu")
TEST_URL = "postgresql://eval@localhost/test"


def settings(**kw: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": None,
        "test_database_url": None,
        "retrieval_min_similarity": 0.3,  # the bag-of-words FakeEmbedder scores lower
        "llm_model": "openai/gpt-oss-120b",
    }
    return Settings(_env_file=None, **(values | kw))  # type: ignore[call-arg]


# --- Which database -------------------------------------------------------------------------


def test_refuses_without_test_database() -> None:
    with pytest.raises(RefusedError, match="TEST_DATABASE_URL is not set"):
        evaluation_database_url(settings(database_url=SecretStr(TEST_URL)))


def test_refuses_when_test_database_is_the_production_one() -> None:
    same = settings(database_url=SecretStr(TEST_URL), test_database_url=SecretStr(TEST_URL))
    with pytest.raises(RefusedError, match="same as DATABASE_URL"):
        evaluation_database_url(same)


def test_uses_the_test_database_with_or_without_database_url() -> None:
    assert evaluation_database_url(settings(test_database_url=SecretStr(TEST_URL))) == TEST_URL
    other = settings(
        database_url=SecretStr("postgresql://prod@db/prod"), test_database_url=SecretStr(TEST_URL)
    )
    assert evaluation_database_url(other) == TEST_URL


async def test_main_refuses_before_connecting(capsys: pytest.CaptureFixture[str]) -> None:
    assert await main([], settings()) == 2
    assert "TEST_DATABASE_URL is not set" in capsys.readouterr().err
    same = settings(database_url=SecretStr(TEST_URL), test_database_url=SecretStr(TEST_URL))
    assert await main(["--prepare"], same) == 2
    assert "same as DATABASE_URL" in capsys.readouterr().err


async def test_main_publish_needs_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    ok = settings(test_database_url=SecretStr(TEST_URL))
    assert await main(["--publish"], ok) == 2
    assert "--publish needs DATABASE_URL" in capsys.readouterr().err


async def test_main_needs_real_providers(capsys: pytest.CaptureFixture[str]) -> None:
    assert await main([], settings(test_database_url=SecretStr(TEST_URL))) == 2
    assert "Evaluation needs real providers: GEMINI_API_KEY" in capsys.readouterr().err


async def test_main_rejects_a_naive_clock(capsys: pytest.CaptureFixture[str]) -> None:
    ok = settings(test_database_url=SecretStr(TEST_URL))
    assert await main(["--now", "2027-01-09T10:00:00"], ok) == 2
    assert "timezone-aware" in capsys.readouterr().err


def test_model_name() -> None:
    assert model_name(settings()) == "groq:openai/gpt-oss-120b"
    assert model_name(settings(llm_model="")) == "groq"


def test_select_cases() -> None:
    cases = [
        StoredCase(uuid.uuid4(), "manual", EvalCaseDef(slug, "Q?", category, "answer"))
        for slug, category in [
            ("abc-max-altitude", "docs_fact"),
            ("abc-price-days", "live_data"),
            ("k2", "out_of_scope"),
        ]
    ]
    assert select_cases(cases, None) == cases
    assert [c.case.slug for c in select_cases(cases, "ABC")] == [
        "abc-max-altitude",
        "abc-price-days",
    ]
    assert [c.case.slug for c in select_cases(cases, "scope")] == ["k2"]
    assert select_cases(cases, "nothing") == []


# --- A scripted run -------------------------------------------------------------------------

PRICES = DatasetDef(
    "trek_prices",
    "Trek prices",
    "key",
    (FieldDef("trek_name", "text"), FieldDef("price_usd", "money", unit="USD")),
)
PRICE_CHECK = {"dataset": "trek_prices", "key": "abc", "field": "price_usd"}
CASES = [
    EvalCaseDef(
        "a-altitude", "How high is Annapurna Base Camp?", "docs_fact", "answer", ("4,130",)
    ),
    EvalCaseDef("b-dog", "Can I bring my dog?", "out_of_scope", "fallback"),
    EvalCaseDef(
        "c-price",
        "What is the price of the ABC trek?",
        "live_data",
        "answer",
        live_checks=(PRICE_CHECK,),
    ),
    EvalCaseDef(
        "d-verified",
        "ABC cost per person in dollars",
        "verified",
        "answer",
        live_checks=(PRICE_CHECK,),
    ),
]


def answer_json(answer: str, cited: str = "D1") -> str:
    return json.dumps(
        {
            "answer": answer,
            "confidence": 100,
            "cited_sources": [cited],
            "used_live_facts": [],
            "needs_clarification": False,
            "clarifying_question": None,
            "reason": "Stated in the sources.",
        }
    )


async def world() -> tuple[FakeRepo, FakeEmbedder]:
    repos, embedder = FakeRepo(), FakeEmbedder()
    texts = [
        "Annapurna Base Camp sits at 4,130 m above sea level.",
        "The ABC trek price is USD 950 including permits.",
    ]
    await repos.documents.store_version(
        NewDocument(
            "abc-trek",
            "Annapurna Base Camp Trek",
            "abc.md",
            "text/markdown",
            EVAL_NOW.date(),
            None,
            "h",
        ),
        [NewChunk(i, t, None, 1, 1, embedder.vector(t)) for i, t in enumerate(texts)],
    )
    await repos.live_data.create_dataset(PRICES)
    await repos.live_data.upsert_fact(
        "trek_prices", "abc", {"trek_name": "Annapurna Base Camp", "price_usd": 950}, "seed"
    )
    question = "ABC cost per person in dollars"
    await repos.verified.create(
        NewVerifiedAnswer(
            question, "It costs {trek_prices.price_usd:abc|usd}.", embedder.vector(question)
        )
    )
    await repos.eval_cases.seed_manual(CASES)
    return repos, embedder


def deps(repos: FakeRepo, embedder: FakeEmbedder, llm: FakeLLM) -> PipelineDeps:
    return PipelineDeps(
        repos, embedder, llm, FixedClock(EVAL_NOW), settings(), BUSINESS, load_prompt()
    )


def scripted_llm() -> FakeLLM:
    return FakeLLM(
        answer_json("Annapurna Base Camp is at 4,130 m."),
        answer_json("The ABC trek costs USD 990.", cited="D2"),
    )


async def test_evaluate_runs_grades_and_stores(capsys: pytest.CaptureFixture[str]) -> None:
    repos, embedder = await world()
    llm = scripted_llm()
    wall = FixedClock(datetime(2027, 1, 10, 1, 0, tzinfo=UTC))
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        wall.advance(timedelta(seconds=seconds))

    evaluation = await evaluate(
        deps(repos, embedder, llm),
        repos.eval_runs,
        wall_clock=wall,
        git_sha="abc1234",
        pause_s=2.0,
        sleep=sleep,
    )

    assert pauses == [2.0, 2.0, 2.0]
    assert len(llm.calls) == 2  # no LLM for the dog (nothing relevant) or the verified answer
    by_slug = {r.case.slug: r for r in evaluation.results}
    assert {s: (r.outcome, r.verdict) for s, r in by_slug.items()} == {
        "a-altitude": ("answered", "correct"),
        "b-dog": ("fallback", "correct"),
        "c-price": ("fallback", "safe_fallback"),
        "d-verified": ("verified", "correct"),
    }
    price = by_slug["c-price"]
    assert price.draft is not None and price.draft.verdict == "wrong"
    assert price.draft.problems == ("missing live value trek_prices.price_usd:abc = 950",)
    assert any(c.startswith("SC-3") for c in price.failed_checks)

    totals = evaluation.totals
    assert (totals["cases"], totals["correct"], totals["safe_fallback"], totals["wrong"]) == (
        4,
        3,
        1,
        0,
    )
    assert totals["checks_saved"] == 1
    assert totals["calibration_final"] == 1.0

    run = await repos.eval_runs.get_run(evaluation.run.id)
    assert run is not None and run.totals == totals
    assert run.started_at == datetime(2027, 1, 10, 1, 0, tzinfo=UTC)
    assert run.finished_at == run.started_at + timedelta(seconds=6)
    assert (run.model, run.embedding_model, run.git_sha) == (
        "groq:openai/gpt-oss-120b",
        "gemini-embedding-001",
        "abc1234",
    )
    assert run.settings["pipeline_now"] == EVAL_NOW.isoformat()
    assert run.settings["verified_direct_threshold"] == 0.8
    assert "groq_api_key" not in run.settings and run.settings["filter"] is None

    stored = await repos.eval_runs.results(run.id)
    assert [(r.slug, r.verdict) for r in stored] == [
        ("c-price", "safe_fallback"),
        ("a-altitude", "correct"),
        ("b-dog", "correct"),
        ("d-verified", "correct"),
    ]
    assert stored[0].notes is not None and "draft wrong" in stored[0].notes
    assert stored[0].llm_confidence == 100 and stored[0].final_confidence is not None

    assert evaluation.previous is None
    assert evaluation.report.startswith(
        "# Evaluation — 2027-01-10 (model: groq:openai/gpt-oss-120b, git abc1234)"
    )
    assert "Pipeline clock 2027-01-09 10:00 +0545" in evaluation.report
    assert "### c-price (live_data)" in evaluation.report  # prevented by the checks
    assert capsys.readouterr().out.splitlines()[0] == "[1/4] a-altitude: correct (answered)"
    assert repos.question_log.entries == {}  # evaluation questions are not logged


async def test_second_run_compares_with_the_first() -> None:
    repos, embedder = await world()
    wall = FixedClock(datetime(2027, 1, 10, 1, 0, tzinfo=UTC))
    first = await evaluate(
        deps(repos, embedder, scripted_llm()), repos.eval_runs, wall_clock=wall, progress=str
    )
    wall.advance(timedelta(days=7))
    second = await evaluate(
        deps(repos, embedder, FakeLLM(answer_json("Annapurna Base Camp is very high."))),
        repos.eval_runs,
        wall_clock=wall,
        case_filter="altitude",
        progress=str,
    )
    assert second.previous is not None and second.previous.id == first.run.id
    assert [r.verdict for r in second.results] == ["wrong"]
    assert "| Wrong | 100.0% | 0.0% | +100.0 pp |" in second.report
    assert "Filter `altitude`" in second.report
    assert (await repos.eval_runs.get_run(second.run.id)).settings["filter"] == "altitude"  # type: ignore[union-attr]


async def test_publish_copies_the_finished_run() -> None:
    repos, embedder = await world()
    evaluation = await evaluate(
        deps(repos, embedder, scripted_llm()),
        repos.eval_runs,
        wall_clock=FixedClock(datetime(2027, 1, 10, 1, 0, tzinfo=UTC)),
        progress=str,
    )
    production = FakeEvalRunsRepo()  # e.g. production, with none of these cases yet
    assert await publish(evaluation, production) == (True, 4)
    run = await production.get_run(evaluation.run.id)
    assert run is not None
    assert run.totals == evaluation.totals and run.finished_at is not None
    stored = await production.results(run.id)
    assert sorted((r.slug, r.verdict) for r in stored) == [
        ("a-altitude", "correct"),
        ("b-dog", "correct"),
        ("c-price", "safe_fallback"),
        ("d-verified", "correct"),
    ]
    assert next(r for r in stored if r.slug == "c-price").notes == evaluation.results[2].notes()
    assert await publish(evaluation, production) == (False, 4)
    assert len(production.result_rows[run.id]) == 4


async def test_publish_matches_cases_from_approval_by_id() -> None:
    repos, embedder = await world()
    evaluation = await evaluate(
        deps(repos, embedder, scripted_llm()),
        repos.eval_runs,
        wall_clock=FixedClock(),
        progress=str,
    )
    first, second = evaluation.cases[0], evaluation.cases[1]
    approved = [
        dataclasses.replace(first, origin="verified_answer"),
        dataclasses.replace(second, origin="verified_answer"),
    ]
    mixed = dataclasses.replace(evaluation, cases=[*approved, *evaluation.cases[2:]])
    production = FakeEvalRunsRepo()
    # Production still has the first case from approval (same id); the second is gone.
    production.cases.approved[first.id] = (
        ApprovedCase(first.id, first.case.question, "answer", (), "Q?", "A."),
        uuid.uuid4(),
        True,
    )
    assert await publish(mixed, production) == (True, 4)
    stored = production.result_rows[mixed.run.id]
    assert first.id in [r.case_id for r in stored]
    assert len(stored) == 3  # the second was left out by production
    assert first.case.slug not in production.cases.ids  # never added as a manual case


async def test_no_matching_cases() -> None:
    repos, embedder = await world()
    with pytest.raises(RefusedError, match="No active evaluation cases match 'k2'"):
        await evaluate(
            deps(repos, embedder, FakeLLM()),
            repos.eval_runs,
            wall_clock=FixedClock(),
            case_filter="k2",
        )
    with pytest.raises(RefusedError, match="Run with --prepare"):
        await evaluate(
            deps(FakeRepo(), embedder, FakeLLM()), FakeRepo().eval_runs, wall_clock=FixedClock()
        )


def test_report_path_and_headline(tmp_path: Path) -> None:
    run = type("Run", (), {"started_at": datetime(2027, 1, 9, 20, 0, tzinfo=UTC)})()
    evaluation = Evaluation(run, [], [], {}, None, "")  # type: ignore[arg-type]
    assert report_path(tmp_path, evaluation, TZ) == tmp_path / "eval-2027-01-10.md"  # Nepal date
    totals = {
        "cases": 2,
        "correct_rate": 0.5,
        "safe_fallback_rate": 0.5,
        "wrong_rate": 0.0,
        "calibration_final": None,
    }
    assert headline(totals) == (
        "Cases 2 · correct 50.0% · safe fallback 50.0% · wrong 0.0% · calibration (final) \u2013"
    )


# --- --prepare ------------------------------------------------------------------------------


class Steps:
    def __init__(self) -> None:
        self.done: list[str] = []

    async def migrate(self) -> list[str]:
        self.done.append("migrate")
        return ["001_init.sql"]

    async def reset(self) -> None:
        self.done.append("reset")


async def test_prepare_loads_the_seed() -> None:
    repos, embedder, steps, lines = FakeRepo(), FakeEmbedder(), Steps(), []
    await prepare(
        repos=repos,
        embedder=embedder,
        settings=settings(),
        business=BUSINESS,
        seed_folder=SEED,
        docs_folder=DOCS,
        migrate=steps.migrate,
        reset=steps.reset,
        progress=lines.append,
    )
    assert steps.done == ["migrate", "reset"]
    documents = {s.document.slug: s.document.id for s in await repos.documents.list_documents()}
    assert len(documents) == 13 and "booking-policy-2025-old" in documents
    assert [d.name for d in await repos.live_data.list_datasets()] == [
        "booking_terms",
        "departures",
        "offers",
        "permit_fees",
        "trek_prices",
    ]
    answers = {a.question: a for a in repos.verified.answers.values()}
    assert len(answers) == 5
    abc = answers["How much does the Annapurna Base Camp trek cost?"]
    assert abc.related_document_ids == (documents["abc-trek"],)
    assert abc.approved_by == "seed" and abc.status == "active"
    assert repos.verified.embeddings[abc.id] == embedder.vector(abc.question)
    cases = await repos.eval_runs.active_cases()
    assert len(cases) >= 60
    assert lines[:2] == ["migrations: 1 applied", "test database emptied (evaluation history kept)"]
    assert lines[-2].startswith(f"eval cases: {len(cases)} added")
    assert lines[-1] == "cases from approval: not copied (DATABASE_URL not set)"


def approved_case(question: str, template: str, **changes: object) -> ApprovedCase:
    fields: dict[str, object] = {
        "case_id": uuid.uuid4(),
        "question": question,
        "expected_outcome": "answer",
        "live_checks": (),
        "answer_question": question,
        "answer_template": template,
    }
    fields.update(changes)
    return ApprovedCase(**fields)  # type: ignore[arg-type]


async def test_prepare_copies_cases_from_approval() -> None:
    repos, embedder, steps, lines = FakeRepo(), FakeEmbedder(), Steps(), []
    good = approved_case(
        "Is the Poon Hill trek easy?",
        "Yes, it is a gentle trek for beginners.",
        related_documents=("poon-hill-trek", "deleted-doc"),
    )
    priced = approved_case(
        "Langtang price?",
        "It costs {trek_prices.price_usd:langtang|usd}.",
        live_checks=({"dataset": "trek_prices", "key": "langtang", "field": "price_usd"},),
    )
    unknown = approved_case(
        "Mustang price?",
        "It costs {trek_prices.price_usd:mustang|usd}.",
        live_checks=({"dataset": "trek_prices", "key": "mustang", "field": "price_usd"},),
    )
    gone = approved_case("Old?", "Old.")
    repos.eval_cases.approved[gone.case_id] = (gone, uuid.uuid4(), True)  # copied last time

    await prepare(
        repos=repos,
        embedder=embedder,
        settings=settings(),
        business=BUSINESS,
        seed_folder=SEED,
        docs_folder=DOCS,
        migrate=steps.migrate,
        reset=steps.reset,
        progress=lines.append,
        approved=[good, priced, unknown],
    )
    assert lines[-1] == "cases from approval: 2 copied, 1 skipped, 1 no longer approved"
    assert any(
        line.startswith("skipped a case from approval:") and "mustang" in line for line in lines
    )
    stored = {c.id: c for c in await repos.eval_runs.active_cases()}
    assert good.case_id in stored and priced.case_id in stored
    assert unknown.case_id not in stored and gone.case_id not in stored
    assert stored[priced.case_id].origin == "verified_answer"
    assert stored[priced.case_id].case.live_checks == priced.live_checks

    _, verified_id, _ = repos.eval_cases.approved[good.case_id]
    answer = repos.verified.answers[verified_id]
    assert (answer.question, answer.approved_by, answer.status) == (
        "Is the Poon Hill trek easy?",
        "production",
        "active",
    )
    documents = {s.document.slug: s.document.id for s in await repos.documents.list_documents()}
    assert answer.related_document_ids == (documents["poon-hill-trek"],)  # unknown one dropped
    assert repos.verified.embeddings[verified_id] == embedder.vector(good.answer_question)


async def test_prepare_checks_everything_before_writing(tmp_path: Path) -> None:
    for path in SEED.iterdir():
        if path.suffix in (".yaml", ".csv") and path.name != "verified_answers.yaml":
            (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    steps = Steps()
    with pytest.raises(PrepareError, match=r"verified_answers\.yaml not found"):
        await prepare(
            repos=FakeRepo(),
            embedder=FakeEmbedder(),
            settings=settings(),
            business=BUSINESS,
            seed_folder=tmp_path,
            docs_folder=DOCS,
            migrate=steps.migrate,
            reset=steps.reset,
            progress=str,
        )
    assert steps.done == []


async def test_prepare_rejects_unknown_related_documents(tmp_path: Path) -> None:
    for path in SEED.iterdir():
        if path.suffix in (".yaml", ".csv"):
            (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "verified_answers.yaml").write_text(
        '- {id: x, question: "Q?", answer_template: Yes., related_documents: [nope]}\n',
        encoding="utf-8",
    )
    repos = FakeRepo()
    with pytest.raises(PrepareError, match="unknown documents: nope"):
        await prepare(
            repos=repos,
            embedder=FakeEmbedder(),
            settings=settings(),
            business=BUSINESS,
            seed_folder=tmp_path,
            docs_folder=DOCS,
            migrate=Steps().migrate,
            reset=Steps().reset,
            progress=str,
        )
    assert repos.verified.answers == {}
