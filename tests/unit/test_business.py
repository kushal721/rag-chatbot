"""Business config (app/business.json): validation and clear startup errors."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.business import (
    BANNED_TRIGGERS,
    BusinessConfigError,
    load_business_config,
)
from app.config import Settings
from app.main import create_app

REAL_CONFIG = Path(__file__).resolve().parents[2] / "app" / "business.json"


@pytest.fixture
def raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(REAL_CONFIG.read_text("utf-8"))
    return copy.deepcopy(data)


def write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "business.json"
    path.write_text(json.dumps(data), "utf-8")
    return path


def error_for(tmp_path: Path, data: object) -> str:
    with pytest.raises(BusinessConfigError) as exc:
        load_business_config(write(tmp_path, data))
    return str(exc.value)


# --- The real demo config ------------------------------------------------------------------


def test_real_config_loads() -> None:
    config = load_business_config(REAL_CONFIG)
    assert config.name == "Yeti Ridge Treks"
    assert config.timezone == "Asia/Kathmandu"
    assert "annapurna base camp" in config.entities["abc"]
    assert "seats left" in config.live_field_triggers
    assert not BANNED_TRIGGERS & set(config.live_field_triggers)
    assert len(config.starter_questions) >= 1


def test_contact_line_renders() -> None:
    config = load_business_config(REAL_CONFIG)
    line = config.fallback.contact_line.format(**config.contact.model_dump())
    assert config.contact.whatsapp in line and "{" not in line


# --- File-level errors ---------------------------------------------------------------------


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(BusinessConfigError, match="not found"):
        load_business_config(tmp_path / "nope.json")


def test_invalid_json_reports_line(tmp_path: Path) -> None:
    path = tmp_path / "business.json"
    path.write_text('{\n  "name": "x",\n  oops\n}', "utf-8")
    with pytest.raises(BusinessConfigError, match="line 3"):
        load_business_config(path)


def test_top_level_must_be_object(tmp_path: Path) -> None:
    assert "business.json" in error_for(tmp_path, ["not", "an", "object"])


# --- Field validation ----------------------------------------------------------------------


def test_unknown_key_rejected(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["live_field_keywords"] = ["price"]  # the old, replaced key
    assert "live_field_keywords" in error_for(tmp_path, raw)


def test_missing_key_rejected(tmp_path: Path, raw: dict[str, Any]) -> None:
    del raw["entities"]
    assert "entities" in error_for(tmp_path, raw)


def test_bad_timezone(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["timezone"] = "Asia/Atlantis"
    assert "time zone" in error_for(tmp_path, raw)


def test_empty_starter_questions(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["starter_questions"] = []
    assert "starter_questions" in error_for(tmp_path, raw)


# --- Entities (entity guard, answer-pipeline.md section 9) ---------------------------------


def test_alias_claimed_by_two_entities(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["entities"]["ebc"].append("annapurna base camp")
    message = error_for(tmp_path, raw)
    assert "annapurna base camp" in message and "abc" in message and "ebc" in message


def test_alias_duplicate_after_normalisation(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["entities"]["ebc"].append("  Annapurna   BASE camp ")
    assert "annapurna base camp" in error_for(tmp_path, raw)


def test_aliases_are_normalised() -> None:
    from app.business import BusinessConfig

    data = json.loads(REAL_CONFIG.read_text("utf-8"))
    data["entities"] = {"abc": ["  ABC  Trek ", "abc"]}
    config = BusinessConfig.model_validate(data)
    assert config.entities["abc"] == ("abc trek", "abc")


@pytest.mark.parametrize("key", ["ABC", "1abc", "abc-trek", ""])
def test_bad_entity_key(tmp_path: Path, raw: dict[str, Any], key: str) -> None:
    raw["entities"][key] = ["something unique"]
    assert "entities" in error_for(tmp_path, raw)


def test_entity_needs_an_alias(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["entities"]["mustang"] = []
    assert "mustang" in error_for(tmp_path, raw)


def test_blank_alias(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["entities"]["abc"].append("   ")
    assert "abc" in error_for(tmp_path, raw)


def test_same_alias_twice_in_one_entity(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["entities"]["abc"].append("ABC")
    assert "abc" in error_for(tmp_path, raw)


# --- SC-3 live-field triggers (answer-pipeline.md section 5) -------------------------------


@pytest.mark.parametrize("word", sorted(BANNED_TRIGGERS))
def test_generic_trigger_banned(tmp_path: Path, raw: dict[str, Any], word: str) -> None:
    raw["live_field_triggers"].append(word.upper())
    assert word in error_for(tmp_path, raw)


def test_duplicate_trigger(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["live_field_triggers"].append(" Price ")
    assert "price" in error_for(tmp_path, raw)


def test_blank_trigger(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["live_field_triggers"].append("   ")
    assert "blank trigger" in error_for(tmp_path, raw)


def test_triggers_required(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["live_field_triggers"] = []
    assert "live_field_triggers" in error_for(tmp_path, raw)


# --- Message templates ---------------------------------------------------------------------


def test_unknown_template_placeholder(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["fallback"]["contact_line"] = "Call us on {phone}."
    message = error_for(tmp_path, raw)
    assert "{phone}" in message and "contact_line" in message


def test_broken_template(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["fallback"]["limit_message"] = "WhatsApp {whatsapp"
    assert "limit_message" in error_for(tmp_path, raw)


def test_errors_are_listed_together(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["timezone"] = "Nowhere/City"
    raw["fallback"]["contact_line"] = "{phone}"
    message = error_for(tmp_path, raw)
    assert "timezone" in message and "contact_line" in message


# --- Startup ------------------------------------------------------------------------------


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_app_loads_business_config() -> None:
    app = create_app(settings())
    with TestClient(app):
        assert app.state.business.name == "Yeti Ridge Treks"


def test_app_refuses_invalid_config(tmp_path: Path, raw: dict[str, Any]) -> None:
    raw["entities"]["ebc"].append("abc")
    with pytest.raises(BusinessConfigError, match="abc"):
        create_app(settings(business_config_path=write(tmp_path, raw)))


def test_app_refuses_timezone_mismatch() -> None:
    with pytest.raises(BusinessConfigError, match="BUSINESS_TIMEZONE"):
        create_app(settings(business_timezone="Asia/Kolkata"))


def test_relative_path_resolves_from_project_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir("/")
    app = create_app(settings(business_config_path=Path("app/business.json")))
    assert app.state.business.name == "Yeti Ridge Treks"
