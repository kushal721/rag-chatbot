"""LLM tools for live data: list_live_datasets and get_live_facts (answer-pipeline.md section 7).

One `LiveTools` per question. Every row a tool call returns becomes an `L#` source (one per
data set and key; a row returned again keeps its ID), which the generation step cites and SC-3
checks numbers against. Bad arguments come back to the LLM as `{"error": ...}` so it can try
again; database errors propagate (the pipeline turns them into the `error` outcome).
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.livedata.service import RowError, parse_value
from app.llm import Tool, ToolCall
from app.repo.live_data import DatasetDef, LiveDataRepo, LiveDataset, LiveFact, Scalar

LIST_LIVE_DATASETS = "list_live_datasets"
GET_LIVE_FACTS = "get_live_facts"
MAX_ROWS = 20


@dataclass(frozen=True)
class LiveSource:
    """One live-data row the LLM saw in this request."""

    id: str  # "L1", "L2", ...
    dataset: str
    title: str  # data set title, e.g. "Trek prices"
    key: str
    values: Mapping[str, Scalar]
    updated_at: datetime
    filled_in: str | None = None  # "V2" when it is a placeholder filled in that verified answer

    def fact_ids(self) -> list[str]:
        """`dataset:key:field` for each value (the format of used_live_facts)."""
        return [f"{self.dataset}:{self.key}:{name}" for name in self.values]


def _field_json(definition: DatasetDef) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in f.to_json().items() if k != "required" and v is not None}
        for f in definition.fields
    ]


def _describe(definition: DatasetDef) -> str:
    fields = ", ".join(
        f"{f.name} ({f.type}{', ' + f.unit if f.unit else ''})" for f in definition.fields
    )
    about = f": {definition.description}" if definition.description else ""
    key = definition.key_field
    return f"- {definition.name} ({definition.title}){about} Key: {key}. Fields: {fields}."


def _existing(definition: DatasetDef, facts: Sequence[LiveFact], column: str) -> list[Scalar]:
    """Up to MAX_ROWS distinct values of `column`, so the LLM can correct a filter."""
    values = (f.key if column == definition.key_field else f.values.get(column) for f in facts)
    distinct = dict.fromkeys(v for v in values if v is not None)
    return list(distinct)[:MAX_ROWS]


def _filter_pairs(raw: object) -> dict[str, object] | None:
    """Filters as {field: value}. Accepts the declared list of {field, value} pairs and, from
    models that send one anyway, a plain object. None when it is neither."""
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        return {str(k): v for k, v in raw.items()}
    if not isinstance(raw, list):
        return None
    pairs: dict[str, object] = {}
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("field"), str):
            return None
        pairs[item["field"]] = item.get("value")
    return pairs


def _filter_value(definition: DatasetDef, column: str, raw: object) -> Scalar:
    """The filter value in the stored form of `column`. Raises RowError."""
    if isinstance(raw, bool) or not isinstance(raw, str | int | float):
        raise RowError(column, "filter values must be text or numbers")
    text = str(raw)
    if column == definition.key_field:
        return text.strip().lower()
    field = definition.field(column)
    if field is None:
        raise RowError(column, f"not a field of {definition.name}")
    value = parse_value(field, text)
    if value is None:
        raise RowError(column, "empty filter value")
    return value.casefold() if isinstance(value, str) and field.type == "text" else value


def _matches(definition: DatasetDef, fact: LiveFact, filters: Mapping[str, Scalar]) -> bool:
    for column, wanted in filters.items():
        actual = fact.key if column == definition.key_field else fact.values.get(column)
        if isinstance(actual, str) and isinstance(wanted, str):
            if actual.casefold() != wanted:
                return False
        elif actual != wanted:
            return False
    return True


class LiveTools:
    def __init__(self, repo: LiveDataRepo, tz: ZoneInfo, *, first_id: int = 1) -> None:
        """`first_id`: number of the first L# this instance hands out (placeholders filled
        earlier in the request may already use L1..)."""
        self._repo = repo
        self._tz = tz
        self._next = first_id
        self._datasets: dict[str, LiveDataset] | None = None
        self.sources: list[LiveSource] = []

    async def _load(self) -> dict[str, LiveDataset]:
        if self._datasets is None:
            self._datasets = {d.name: d for d in await self._repo.list_datasets()}
        return self._datasets

    async def definitions(self) -> list[Tool]:
        """Tool definitions for this question; get_live_facts lists the data sets and their
        fields so the LLM can usually skip list_live_datasets."""
        datasets = await self._load()
        catalogue = "\n".join(_describe(d.definition) for d in datasets.values())
        return [
            Tool(
                LIST_LIVE_DATASETS,
                "List the live data sets (prices, departures, offers, fees) with their fields.",
                {"type": "object", "properties": {}},
            ),
            Tool(
                GET_LIVE_FACTS,
                "Get current rows of a live data set. Use it for every price, fee, departure "
                f"date, seat count or discount. Returns at most {MAX_ROWS} rows; each row has a "
                "source ID (L#) to cite. If no row matches, the result lists the values that "
                f"exist. Data sets:\n{catalogue}",
                {
                    "type": "object",
                    "properties": {
                        "dataset": {"type": "string", "enum": sorted(datasets)},
                        "key": {"type": "string", "description": "Row key, e.g. abc"},
                        # Field/value pairs rather than an object keyed by field: Gemini's
                        # schema subset rejects objects without fixed properties.
                        "filters": {
                            "type": "array",
                            "description": "Exact field values to match, e.g. "
                            '[{"field": "trek", "value": "abc"}]',
                            "items": {
                                "type": "object",
                                "properties": {
                                    "field": {"type": "string"},
                                    "value": {"type": "string"},
                                },
                                "required": ["field", "value"],
                            },
                        },
                    },
                    "required": ["dataset"],
                },
            ),
        ]

    async def call(self, call: ToolCall) -> str:
        """Run one tool call; returns the JSON text for the tool message."""
        if call.name == LIST_LIVE_DATASETS:
            result = await self._list()
        elif call.name == GET_LIVE_FACTS:
            result = await self._get(call.arguments)
        else:
            result = {"error": f"Unknown tool {call.name!r}."}
        return json.dumps(result, ensure_ascii=False)

    async def _list(self) -> dict[str, Any]:
        datasets = await self._load()
        return {
            "datasets": [
                {
                    "name": d.name,
                    "title": d.definition.title,
                    "description": d.definition.description,
                    "key_field": d.definition.key_field,
                    "fields": _field_json(d.definition),
                }
                for d in datasets.values()
            ]
        }

    async def _get(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        datasets = await self._load()
        name = arguments.get("dataset")
        dataset = datasets.get(name) if isinstance(name, str) else None
        if dataset is None:
            return {"error": f"Unknown dataset {name!r}. Known: {', '.join(sorted(datasets))}."}
        definition = dataset.definition
        raw_filters = _filter_pairs(arguments.get("filters"))
        if raw_filters is None:
            return {"error": 'filters must be a list like [{"field": "trek", "value": "abc"}].'}
        if (key := arguments.get("key")) is not None:
            raw_filters[definition.key_field] = key
        try:
            filters = {c: _filter_value(definition, c, v) for c, v in raw_filters.items()}
        except RowError as exc:
            return {"error": f"Bad filter {exc}."}

        all_facts = await self._repo.list_facts(definition.name)
        facts = [f for f in all_facts if _matches(definition, f, filters)]
        rows = [self._row(dataset, fact) for fact in facts[:MAX_ROWS]]
        result: dict[str, Any] = {
            "dataset": definition.name,
            "fields": _field_json(definition),
            "rows": rows,
            "total": len(facts),
        }
        if not rows:
            result["message"] = "No matching rows. Filters match exact values."
            result["existing_values"] = {c: _existing(definition, all_facts, c) for c in filters}
        elif len(facts) > MAX_ROWS:
            result["message"] = f"Showing the first {MAX_ROWS} of {len(facts)} rows; narrow down."
        return result

    def _row(self, dataset: LiveDataset, fact: LiveFact) -> dict[str, Any]:
        source = self._source(dataset, fact)
        definition = dataset.definition
        return {
            "source": source.id,
            definition.key_field: fact.key,
            **{f.name: fact.values.get(f.name) for f in definition.fields},
            "updated_at": fact.updated_at.astimezone(self._tz).date().isoformat(),
        }

    def _source(self, dataset: LiveDataset, fact: LiveFact) -> LiveSource:
        for source in self.sources:
            if (source.dataset, source.key, source.values) == (dataset.name, fact.key, fact.values):
                return source
        source = LiveSource(
            id=f"L{self._next}",
            dataset=dataset.name,
            title=dataset.definition.title,
            key=fact.key,
            values=dict(fact.values),
            updated_at=fact.updated_at,
        )
        self._next += 1
        self.sources.append(source)
        return source


def fact_ids(sources: Sequence[LiveSource]) -> list[str]:
    """All `dataset:key:field` IDs in `sources`, in order, without repeats."""
    return list(dict.fromkeys(i for s in sources for i in s.fact_ids()))
