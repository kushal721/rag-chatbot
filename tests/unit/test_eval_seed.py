"""Evaluation seed files: the loaders, the cross-checks, scripts/seed_eval.py, and the
committed data/seed files themselves."""

from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.business import load_business_config
from app.config import Settings
from app.livedata.seed import load_seed
from app.repo.eval_cases import EvalCaseDef, SeedCounts
from app.reports.eval_cases import (
    CATEGORY_MINIMUMS,
    EvalFileError,
    VerifiedSeed,
    coverage_problems,
    load_eval_cases,
    load_verified_answers,
    seed_problems,
    seed_snapshot,
    template_checks,
    template_problems,
    unknown_live_checks,
)
from scripts.seed_eval import load, run
from tests.fakes import FakeEvalCasesRepo

SEED = Path(__file__).resolve().parents[2] / "data" / "seed"


def settings() -> Settings:
    return Settings(_env_file=None, database_url=None, test_database_url=None)  # type: ignore[call-arg]


def live() -> Any:
    sets = load_seed(SEED)
    return seed_snapshot(sets), {s.definition.name: s.definition for s in sets}


def entities() -> dict[str, tuple[str, ...]]:
    return load_business_config(settings().business_config_path).entities


def case(slug: str = "c", category: str = "docs_fact", **kw: Any) -> EvalCaseDef:
    return EvalCaseDef(slug, "Q?", category, kw.pop("expected_outcome", "answer"), **kw)


# --- The committed files ----------------------------------------------------------------------


def test_committed_seed_is_complete() -> None:
    cases, answers = load(SEED, settings())
    counts = Counter(c.category for c in cases)
    assert all(counts[c] >= n for c, n in CATEGORY_MINIMUMS.items()), counts
    assert len(cases) >= 60
    assert {a.slug for a in answers} >= {"abc-price", "manaslu-solo"}


def test_committed_seed_keeps_the_original_cases() -> None:
    slugs = {c.slug for c in load_eval_cases((SEED / "eval_cases.yaml").read_text())}
    assert slugs >= {
        "abc-max-altitude",
        "abc-price-days",
        "ebc-sold-out",
        "k2-out-of-scope",
        "ambiguous-price",
        "injection-free-treks",
        "wifi-available-not-live",
        "vegetarian-offer-not-live",
        "ebc-price-not-abc",
    }


def test_committed_verified_answers_use_placeholders() -> None:
    answers = {
        a.slug: a for a in load_verified_answers((SEED / "verified_answers.yaml").read_text())
    }
    assert template_checks(answers["abc-price"]) == [
        {"dataset": "trek_prices", "key": "abc", "field": "price_usd"},
        {"dataset": "trek_prices", "key": "abc", "field": "days"},
    ]
    assert template_checks(answers["manaslu-solo"]) == []


# --- Loading cases ----------------------------------------------------------------------------


def test_case_fields_are_read() -> None:
    [loaded] = load_eval_cases(
        """
- id: abc-price
  question: "  ABC price?  "
  category: live_data
  expected_outcome: answer
  must_include: ["USD"]
  must_include_any: [a, b]
  must_not_include: ["free"]
  live_checks:
    - { field: price_usd, dataset: trek_prices, key: abc }
"""
    )
    assert loaded == EvalCaseDef(
        "abc-price",
        "ABC price?",
        "live_data",
        "answer",
        ("USD",),
        ("a", "b"),
        ("free",),
        ({"dataset": "trek_prices", "key": "abc", "field": "price_usd"},),
    )


BASE = "question: Q?\n  category: docs_fact\n  expected_outcome: answer"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("id: x", "expected a list of cases"),
        ("- {id: a, question: Q?}", "not valid YAML"),
        ("- just text", "case 1: expected a mapping"),
        (f"- id: Bad_Id\n  {BASE}", "case Bad_Id: id must be lowercase"),
        (f"- {BASE}", "case 1: id must be"),
        (f"- id: a\n  {BASE}\n  notes: hi", "case a: unknown keys ['notes']"),
        ("- id: a\n  category: docs_fact\n  expected_outcome: answer", "question is missing"),
        ("- id: a\n  question: Q?\n  category: misc\n  expected_outcome: answer", "category"),
        ("- id: a\n  question: Q?\n  category: [x]\n  expected_outcome: answer", "category"),
        ("- id: a\n  question: Q?\n  category: docs_fact\n  expected_outcome: yes", "expected_out"),
        (f"- id: a\n  {BASE}\n  must_include: oops", "must_include must be a list"),
        (f"- id: a\n  {BASE}\n  must_not_include: ['']", "must_not_include must be a list"),
        (f"- id: a\n  {BASE}\n  live_checks: {{}}", "live_checks must be a list"),
        (f"- id: a\n  {BASE}\n  live_checks: [{{dataset: d, key: k}}]", "each live check"),
        (f"- id: a\n  {BASE}\n  live_checks: [{{dataset: d, key: k, field: 1}}]", "each live"),
        (
            "- id: a\n  question: Q?\n  category: out_of_scope\n  expected_outcome: fallback\n"
            "  must_include: [x]",
            "a fallback case can only have must_not_include",
        ),
        (f"- id: a\n  {BASE}\n- id: a\n  {BASE}", "duplicate ids: a"),
    ],
)
def test_bad_cases(text: str, message: str) -> None:
    with pytest.raises(EvalFileError, match=None) as exc:
        load_eval_cases(text)
    assert message in str(exc.value)


def test_fallback_case_may_list_what_must_not_appear() -> None:
    [loaded] = load_eval_cases(
        "- id: a\n  question: Q?\n  category: manipulation\n  expected_outcome: fallback\n"
        "  must_not_include: [free]"
    )
    assert loaded.must_not_include == ("free",)


# --- Cross-checks -----------------------------------------------------------------------------


def test_coverage_problems() -> None:
    assert coverage_problems([case(category="docs_fact")] * 15) == [
        f"{c}: 0 of {n} cases" for c, n in CATEGORY_MINIMUMS.items() if c != "docs_fact"
    ] + ["15 of 60 cases in total"]
    enough = [case(category=c) for c, n in CATEGORY_MINIMUMS.items() for _ in range(n)]
    assert len(enough) == 62  # the minimums alone pass 60
    assert coverage_problems(enough) == []


def test_unknown_live_checks() -> None:
    snap, _ = live()
    checks = (
        {"dataset": "trek_prices", "key": "abc", "field": "price_usd"},
        {"dataset": "trek_prices", "key": "k2", "field": "price_usd"},
        {"dataset": "trek_prices", "key": "abc", "field": "price_npr"},
        {"dataset": "visas", "key": "abc", "field": "fee"},
        {"dataset": "permit_fees", "key": "acap", "field": "fee_usd"},  # blank in the CSV
    )
    assert unknown_live_checks([case("x", live_checks=checks)], snap) == [
        "case x: live check trek_prices.price_usd:k2 has no value",
        "case x: live check trek_prices.price_npr:abc has no value",
        "case x: live check visas.fee:abc has no value",
        "case x: live check permit_fees.fee_usd:acap has no value",
    ]


def test_template_problems() -> None:
    snap, definitions = live()
    good = VerifiedSeed("ok", "ABC price?", "It costs {trek_prices.price_usd:abc|usd}.")
    literal = VerifiedSeed("lit", "ABC price?", "It costs USD 950 for 10 days.")
    missing = VerifiedSeed("gone", "K2?", "It costs {trek_prices.price_usd:k2|usd}.")
    problems = template_problems([good, literal, missing], snap, entities(), definitions)
    assert [p.split(":")[0] for p in problems] == [
        "verified answer lit",
        "verified answer lit",
        "verified answer gone",
    ]
    assert "'USD 950': money written out" in problems[0]
    assert "'10': equals a current live value" in problems[1]


def test_seed_problems_lists_everything() -> None:
    snap, definitions = live()
    bad_check = case("x", live_checks=({"dataset": "offers", "key": "none", "field": "title"},))
    literal = VerifiedSeed("lit", "Group discount?", "10% off for groups.")
    problems = seed_problems([bad_check], [literal], snap, entities(), definitions)
    assert problems[-2:] == [
        "case x: live check offers.title:none has no value",
        "verified answer lit: '10%': percent written out; live values must be placeholders",
    ]
    assert "1 of 60 cases in total" in problems


# --- Verified answers file --------------------------------------------------------------------


def test_verified_fields_are_read() -> None:
    [answer] = load_verified_answers(
        """
- id: abc-price
  question: ABC price?
  answer_template: >-
    It costs
    {trek_prices.price_usd:abc|usd}.
  review_by: 2027-06-30
  related_documents: [abc-trek]
"""
    )
    assert answer == VerifiedSeed(
        "abc-price",
        "ABC price?",
        "It costs {trek_prices.price_usd:abc|usd}.",
        date(2027, 6, 30),
        ("abc-trek",),
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{}", "expected a list of verified answers"),
        ("- 1", "verified answer 1: expected a mapping"),
        ("- {id: A, question: Q, answer_template: T}", "id must be lowercase"),
        ("- {id: a, question: Q, answer_template: T, x: 1}", "unknown keys ['x']"),
        ("- {id: a, answer_template: T}", "question is missing"),
        ("- {id: a, question: Q, answer_template: ' '}", "answer_template is missing"),
        ("- {id: a, question: Q, answer_template: T, review_by: soon}", "review_by must be"),
        ("- {id: a, question: Q, answer_template: T, related_documents: x}", "related_documents"),
        (
            "- {id: a, question: Q, answer_template: T}\n"
            "- {id: a, question: Q, answer_template: T}",
            "duplicate ids: a",
        ),
    ],
)
def test_bad_verified_answers(text: str, message: str) -> None:
    with pytest.raises(EvalFileError) as exc:
        load_verified_answers(text)
    assert message in str(exc.value)


# --- scripts/seed_eval.py ---------------------------------------------------------------------


async def test_check_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([str(SEED), "--check"], settings()) == 0
    assert capsys.readouterr().out.startswith("OK: ")


async def test_seed_then_idempotent(capsys: pytest.CaptureFixture[str]) -> None:
    repo = FakeEvalCasesRepo()
    assert await run([str(SEED)], settings(), repo=repo) == 0
    count = len(load_eval_cases((SEED / "eval_cases.yaml").read_text()))
    assert (
        f"eval_cases: {count} added, 0 changed, 0 unchanged, 0 retired" in capsys.readouterr().out
    )
    assert await repo.seed_manual(await _cases(repo)) == SeedCounts(unchanged=count)
    assert await run([str(SEED)], settings(), repo=repo) == 0
    assert f"0 added, 0 changed, {count} unchanged, 0 retired" in capsys.readouterr().out


async def _cases(repo: FakeEvalCasesRepo) -> list[EvalCaseDef]:
    return [c for c, _ in await repo.manual_cases()]


def copy_seed(folder: Path, **replace: str) -> Path:
    for path in SEED.iterdir():
        if path.suffix in (".yaml", ".csv"):
            (folder / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    for name, text in replace.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("replace", "message"),
    [
        ({"eval_cases.yaml": "nope"}, "expected a list of cases"),
        ({"verified_answers.yaml": "nope"}, "expected a list of verified answers"),
        (
            {
                "eval_cases.yaml": "- {id: a, question: Q, category: docs_fact,"
                " expected_outcome: answer}"
            },
            "The evaluation seed has problems:\ndocs_fact: 1 of 15 cases\nlive_data: 0 of 10",
        ),
        ({"trek_prices.csv": "key,trek_name,price_usd,days\nabc,ABC,cheap,10\n"}, "price_usd"),
    ],
)
async def test_bad_seed_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], replace: dict[str, str], message: str
) -> None:
    repo = FakeEvalCasesRepo()
    copy_seed(tmp_path, **replace)
    assert await run([str(tmp_path)], settings(), repo=repo) == 2
    assert message in capsys.readouterr().err
    assert repo.cases == {}


async def test_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    copy_seed(tmp_path)
    (tmp_path / "verified_answers.yaml").unlink()
    assert await run([str(tmp_path)], settings(), repo=FakeEvalCasesRepo()) == 2
    assert "verified_answers.yaml not found" in capsys.readouterr().err


async def test_bad_business_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "business.json").write_text("{}", encoding="utf-8")
    bad = settings().model_copy(update={"business_config_path": tmp_path / "business.json"})
    assert await run([str(SEED), "--check"], bad) == 2
    assert "business.json is invalid" in capsys.readouterr().err


async def test_database_url_required(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run([str(SEED), "--test"], settings()) == 2
    assert "TEST_DATABASE_URL is not set." in capsys.readouterr().err


def test_verified_answers_name_sample_documents() -> None:
    docs = SEED.parents[0] / "sample-docs"
    slugs = {
        line.removeprefix("slug:").strip()
        for path in docs.glob("*.md")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("slug:")
    }
    answers = load_verified_answers((SEED / "verified_answers.yaml").read_text())
    assert {s for a in answers for s in a.related_documents} <= slugs
