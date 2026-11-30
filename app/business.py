"""Business configuration (`app/business.json`): one file per deployment (NFR-9).

Validated at startup so mistakes fail loudly with one clear message instead of surfacing
later in a customer conversation. Rules come from docs/answer-pipeline.md:
section 3 step 5 (SC-3 live-field triggers), section 5 (fallback templates) and
section 9 (entity aliases).
"""

import json
import re
import string
from pathlib import Path
from typing import Annotated, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Too generic to signal a live-value question; they would make SC-3 block ordinary questions
# ("Is wifi available?", "Do you offer vegetarian food?"). answer-pipeline.md section 5.
BANNED_TRIGGERS = frozenset({"available", "date", "offer", "rate", "how much"})

_ENTITY_KEY = re.compile(r"^[a-z][a-z0-9_]*$")

NonEmpty = Annotated[str, Field(min_length=1)]


class BusinessConfigError(Exception):
    """business.json is missing or invalid; the message says what to fix."""


def normalise(text: str) -> str:
    """Lowercase and collapse whitespace (aliases and triggers are compared this way)."""
    return " ".join(text.lower().split())


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Contact(_Strict):
    whatsapp: NonEmpty
    email: NonEmpty
    office_hours: NonEmpty


_CONTACT_FIELDS = frozenset(Contact.model_fields)


class FallbackTemplates(_Strict):
    message: NonEmpty
    related_intro: NonEmpty
    contact_line: NonEmpty
    limit_message: NonEmpty
    error_message: NonEmpty

    @model_validator(mode="after")
    def _placeholders_are_contact_fields(self) -> Self:
        problems: list[str] = []
        for name, template in self.model_dump().items():
            try:
                fields = {f for _, f, _, _ in string.Formatter().parse(template) if f is not None}
            except ValueError as exc:
                problems.append(f"{name}: {exc}")
                continue
            for unknown in sorted(fields - _CONTACT_FIELDS):
                problems.append(
                    f"{name}: unknown placeholder {{{unknown}}} "
                    f"(allowed: {', '.join('{' + f + '}' for f in sorted(_CONTACT_FIELDS))})"
                )
        if problems:
            raise ValueError("; ".join(problems))
        return self


class BusinessConfig(_Strict):
    name: NonEmpty
    description: NonEmpty
    timezone: NonEmpty
    contact: Contact
    fallback: FallbackTemplates
    starter_questions: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    live_field_triggers: Annotated[tuple[str, ...], Field(min_length=1)]
    entities: dict[str, tuple[str, ...]]
    privacy_notice: NonEmpty

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone: {value!r}") from exc
        return value

    @field_validator("live_field_triggers")
    @classmethod
    def _valid_triggers(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        triggers = tuple(normalise(t) for t in value)
        if "" in triggers:
            raise ValueError("blank trigger")
        banned = sorted(BANNED_TRIGGERS.intersection(triggers))
        if banned:
            raise ValueError(
                f"too generic for SC-3, use a specific phrase instead: {', '.join(banned)}"
            )
        duplicates = sorted({t for t in triggers if triggers.count(t) > 1})
        if duplicates:
            raise ValueError(f"duplicate triggers: {', '.join(duplicates)}")
        return triggers

    @field_validator("entities")
    @classmethod
    def _valid_entities(cls, value: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        problems: list[str] = []
        owner: dict[str, str] = {}
        result: dict[str, tuple[str, ...]] = {}
        for key, aliases in value.items():
            if not _ENTITY_KEY.match(key):
                problems.append(f"{key!r}: key must be lowercase letters, digits, underscores")
            normalised = tuple(normalise(a) for a in aliases)
            if not normalised:
                problems.append(f"{key}: needs at least one alias")
            if "" in normalised:
                problems.append(f"{key}: blank alias")
            for alias in dict.fromkeys(a for a in normalised if a):
                if normalised.count(alias) > 1:
                    problems.append(f"{key}: alias {alias!r} listed twice")
                if alias in owner:
                    problems.append(f"alias {alias!r} is claimed by both {owner[alias]} and {key}")
                else:
                    owner[alias] = key
            result[key] = normalised
        if problems:
            raise ValueError("; ".join(problems))
        return result


def _format_errors(path: Path, exc: ValidationError) -> str:
    lines = [f"{path} is invalid:"]
    for error in exc.errors():
        where = ".".join(str(part) for part in error["loc"]) or "(top level)"
        message = str(error["msg"]).removeprefix("Value error, ")
        lines.append(f"  - {where}: {message}")
    return "\n".join(lines)


def load_business_config(path: Path) -> BusinessConfig:
    """Read and validate business.json; raise BusinessConfigError with every problem listed.

    A relative path is resolved from the project root, not the current directory.
    """
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError:
        raise BusinessConfigError(f"{path}: file not found (BUSINESS_CONFIG_PATH)") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BusinessConfigError(
            f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from None
    try:
        return BusinessConfig.model_validate(data)
    except ValidationError as exc:
        raise BusinessConfigError(_format_errors(path, exc)) from None
