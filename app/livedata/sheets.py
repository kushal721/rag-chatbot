"""One-way, validated Google Sheet sync into live_facts (FR-16, ADR-0006, docs/live-data.md §4).

The sheet is read, never written. Each run:
1. reads the range (first row = column names) - if that fails nothing changes, status `failed`;
2. validates every row with the shared parser (`service.parse_row`) through the column map;
   bad rows are skipped and reported with their sheet row number and column;
3. diffs against the current rows and applies adds, changes and removals with history
   (`changed_by = 'sheet_sync'`). A row is removed only when it is missing from the sheet:
   a row that is there but invalid keeps its last good values;
4. logs the run in `sheet_sync_log` (`ok`, `partial` = some rows skipped, `failed`).

Everything except `GoogleSheetsReader` and `sync_dataset` is pure.
"""

import base64
import csv
import io
import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal, Protocol
from urllib.parse import quote, urlsplit

import httpx
from google.auth import crypt
from google.auth import jwt as google_jwt

from app.livedata.service import KEY_PATTERN, RowError, parse_row
from app.repo.live_data import (
    DatasetDef,
    FactChange,
    FieldDef,
    LiveDataRepo,
    LiveDataset,
    LiveFact,
    Scalar,
)

logger = logging.getLogger(__name__)

CHANGED_BY = "sheet_sync"
SyncStatus = Literal["ok", "partial", "failed"]
# A cell as the Sheets API returns it (UNFORMATTED_VALUE), or text from a CSV.
type Cell = str | int | float | bool

_SHEET_URL = re.compile(r"^/spreadsheets/d/(?P<id>[A-Za-z0-9_-]{20,})(?:/|$)")
_BARE_ID = re.compile(r"^[A-Za-z0-9_-]{20,}$")
_RANGE = re.compile(r"^(?:(?P<sheet>[^!]+)!)?(?P<cells>[A-Za-z0-9:$]*)$")
_START_ROW = re.compile(r"^\$?[A-Za-z]*\$?(?P<row>[0-9]+)")
# Google Sheets serial dates count days from 1899-12-30.
_SERIAL_EPOCH = date(1899, 12, 30)


class SheetError(ValueError):
    """The link or the sheet can't be used as it is (bad URL, range, header or column map)."""


class SheetReadError(Exception):
    """The sheet couldn't be read (permission, network, not found)."""


# --- Link details (pure) ---------------------------------------------------------------------


def parse_sheet_url(url: str) -> str:
    """The spreadsheet ID from a sheet URL or a bare ID; a "Publish to web" CSV link is kept
    whole (read without the service account, but anyone with the link can read it)."""
    text = url.strip()
    if _BARE_ID.fullmatch(text):
        return text
    parts = urlsplit(text)
    if parts.scheme != "https" or parts.hostname != "docs.google.com":
        raise SheetError("Paste the sheet's link (https://docs.google.com/spreadsheets/d/…).")
    if "output=csv" in parts.query and parts.path.endswith("/pub"):
        return text
    match = _SHEET_URL.match(parts.path)
    if match is None:
        raise SheetError("That link doesn't point to a Google Sheet.")
    return match["id"]


def is_csv_link(sheet_id: str) -> bool:
    return sheet_id.startswith("https://")


def header_row(sheet_range: str) -> int:
    """Row number of the first row of the range (the header): `Prices!A3:E50` → 3."""
    match = _RANGE.fullmatch(sheet_range.strip())
    if match is None or not sheet_range.strip():
        raise SheetError(f"{sheet_range!r} isn't a range (e.g. Prices!A1:E50 or Prices).")
    start = _START_ROW.match(match["cells"])
    return int(start["row"]) if start else 1


def default_column_map(definition: DatasetDef, header: Sequence[str]) -> dict[str, str]:
    """Sheet columns named like the data set's columns, mapped to themselves."""
    columns = {definition.key_field, *(f.name for f in definition.fields)}
    return {h.strip(): h.strip() for h in header if h.strip() in columns}


def check_column_map(definition: DatasetDef, column_map: Mapping[str, str]) -> None:
    """Raise SheetError unless the map (sheet column → data set column) covers the key and
    every required field, each at most once, with no unknown targets."""
    columns = [definition.key_field, *(f.name for f in definition.fields)]
    targets = list(column_map.values())
    for target in targets:
        if target not in columns:
            raise SheetError(f"{target!r} isn't a column of {definition.name}.")
        if targets.count(target) > 1:
            raise SheetError(f"Two sheet columns are mapped to {target!r}.")
    missing = [
        c
        for c in [definition.key_field, *(f.name for f in definition.fields if f.required)]
        if c not in targets
    ]
    if missing:
        raise SheetError(f"Map a sheet column to {', '.join(missing)} (required).")


# --- Planning a sync (pure) ------------------------------------------------------------------


@dataclass(frozen=True)
class RowProblem:
    row: int | None  # sheet row number; None for a problem with the whole sheet
    column: str | None  # the sheet's column name
    message: str

    def to_json(self) -> dict[str, Any]:
        return {"row": self.row, "column": self.column, "message": self.message}


@dataclass(frozen=True)
class SyncPlan:
    upserts: list[tuple[str, dict[str, Scalar], FactChange]] = field(default_factory=list)
    removals: list[str] = field(default_factory=list)
    problems: list[RowProblem] = field(default_factory=list)

    def count(self, change: FactChange) -> int:
        return sum(1 for _, _, c in self.upserts if c == change)


def cell_text(value: Cell | None, f: FieldDef | None) -> str:
    """A cell as the parser's text. Date cells arrive as serial numbers (locale-free)."""
    if value is None or isinstance(value, bool):
        return "" if value is None else str(value).upper()
    if isinstance(value, int | float):
        if f is not None and f.type == "date":
            return (_SERIAL_EPOCH + timedelta(days=int(value))).isoformat()
        return str(int(value)) if float(value).is_integer() else str(value)
    return value


def plan_sync(
    definition: DatasetDef,
    column_map: Mapping[str, str],
    rows: Sequence[Sequence[Cell]],
    first_row: int,
    current: Mapping[str, LiveFact],
) -> SyncPlan:
    """What a sync would do. Raises SheetError when the sheet as a whole can't be used."""
    check_column_map(definition, column_map)
    if not rows:
        raise SheetError("The range is empty: the first row must hold the column names.")
    header = [cell_text(c, None).strip() for c in rows[0]]
    position: dict[str, int] = {}  # data set column → index in the sheet row
    for sheet_column, target in column_map.items():
        if sheet_column not in header:
            raise SheetError(f"Column {sheet_column!r} isn't in the sheet's first row.")
        position[target] = header.index(sheet_column)
    sheet_name = {target: sheet_column for sheet_column, target in column_map.items()}
    fields = {f.name: f for f in definition.fields}

    plan = SyncPlan()
    seen: dict[str, int] = {}
    present: set[str] = set()  # keys in the sheet, valid or not: never removed
    for offset, cells in enumerate(rows[1:], start=1):
        number = first_row + offset
        raw = {
            target: cell_text(cells[i] if i < len(cells) else None, fields.get(target))
            for target, i in position.items()
        }
        if not any(v.strip() for v in raw.values()):
            continue  # blank row
        key_text = raw.get(definition.key_field, "").strip()
        if KEY_PATTERN.fullmatch(key_text):
            present.add(key_text)
        try:
            key, values = parse_row(definition, raw)
        except RowError as exc:
            plan.problems.append(RowProblem(number, sheet_name.get(exc.column), exc.message))
            continue
        if key in seen:
            plan.problems.append(
                RowProblem(
                    number,
                    sheet_name[definition.key_field],
                    f"duplicate key {key!r} (row {seen[key]})",
                )
            )
            continue
        seen[key] = number
        old = current.get(key)
        change: FactChange = (
            "added" if old is None else "unchanged" if dict(old.values) == values else "changed"
        )
        plan.upserts.append((key, values, change))
    if not seen and current:
        # Most likely a wrong range or an emptied sheet: keep the last good data.
        raise SheetError("No valid rows in the sheet; nothing was changed.")
    plan.removals.extend(sorted(k for k in current if k not in present))
    return plan


# --- Reading sheets --------------------------------------------------------------------------


class SheetReader(Protocol):
    async def read(self, sheet_id: str, sheet_range: str) -> list[list[Cell]]:
        """Rows of the range (first row = column names). Raises SheetReadError."""
        ...

    @property
    def service_account_email(self) -> str | None: ...


def load_service_account(json_text: str | None, json_b64: str | None) -> dict[str, Any] | None:
    """The service account key from GOOGLE_SERVICE_ACCOUNT_JSON (or its base64 form).
    Raises ValueError when it is set but not a usable key."""
    text = json_text or (base64.b64decode(json_b64).decode() if json_b64 else None)
    if not text:
        return None
    info = json.loads(text)
    if not isinstance(info, dict) or not {"client_email", "private_key"} <= info.keys():
        raise ValueError("not a service account key (client_email, private_key)")
    return info


SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a secret
VALUES_URL = "https://sheets.googleapis.com/v4/spreadsheets/{id}/values/{range}"


# google-auth's signing helpers have no type hints; these wrappers keep the untyped calls here.
def _signer(info: Mapping[str, Any]) -> crypt.Signer:
    signer: crypt.Signer = crypt.RSASigner.from_service_account_info(info)  # type: ignore[no-untyped-call]
    return signer


def _encode(signer: crypt.Signer, claims: Mapping[str, Any]) -> bytes:
    token: bytes = google_jwt.encode(signer, dict(claims))  # type: ignore[no-untyped-call]
    return token


class GoogleSheetsReader:
    """Sheets API v4 with a service account (an OAuth token from a signed JWT, cached until
    shortly before it expires), or a "Publish to web" CSV link without one."""

    def __init__(self, http: httpx.AsyncClient, service_account: Mapping[str, Any] | None):
        self._http = http
        self._account = service_account
        self._signer = None if service_account is None else _signer(service_account)
        self._token: tuple[str, float] | None = None  # token, expiry (monotonic seconds)

    @property
    def service_account_email(self) -> str | None:
        return None if self._account is None else str(self._account["client_email"])

    async def read(self, sheet_id: str, sheet_range: str) -> list[list[Cell]]:
        try:
            if is_csv_link(sheet_id):
                return await self._read_csv(sheet_id)
            return await self._read_api(sheet_id, sheet_range)
        except httpx.HTTPError as exc:
            raise SheetReadError(f"Can't reach Google Sheets ({type(exc).__name__}).") from None

    async def _read_csv(self, url: str) -> list[list[Cell]]:
        response = await self._http.get(url, follow_redirects=True)
        if response.status_code != 200:
            raise SheetReadError(f"The published sheet answered {response.status_code}.")
        return [list(r) for r in csv.reader(io.StringIO(response.text))]

    async def _access_token(self) -> str:
        if self._token is not None and self._token[1] > time.monotonic():
            return self._token[0]
        if self._signer is None or self._account is None:
            raise SheetReadError(
                "No Google service account is configured (GOOGLE_SERVICE_ACCOUNT_JSON)."
            )
        now = int(time.time())
        assertion = _encode(
            self._signer,
            {
                "iss": self._account["client_email"],
                "scope": SCOPE,
                "aud": TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            },
        )
        response = await self._http.post(
            TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion.decode(),
            },
        )
        if response.status_code != 200:
            raise SheetReadError("Google refused the service account key.")
        body = response.json()
        self._token = (body["access_token"], time.monotonic() + int(body["expires_in"]) - 60)
        return self._token[0]

    async def _read_api(self, sheet_id: str, sheet_range: str) -> list[list[Cell]]:
        token = await self._access_token()
        response = await self._http.get(
            VALUES_URL.format(id=sheet_id, range=quote(sheet_range, safe="")),
            params={
                "majorDimension": "ROWS",
                "valueRenderOption": "UNFORMATTED_VALUE",
                "dateTimeRenderOption": "SERIAL_NUMBER",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code == 200:
            values: list[list[Cell]] = response.json().get("values", [])
            return values
        if response.status_code in (401, 403):
            raise SheetReadError(
                f"The sheet isn't shared with {self.service_account_email} (Viewer is enough), "
                "or the Sheets API isn't enabled."
            )
        if response.status_code == 404:
            raise SheetReadError("No sheet with that link.")
        if response.status_code == 400:
            raise SheetReadError("Google rejected the range; check the tab name and cells.")
        raise SheetReadError(f"Google Sheets answered {response.status_code}.")


# --- Running a sync --------------------------------------------------------------------------


@dataclass(frozen=True)
class SyncReport:
    status: SyncStatus
    added: int = 0
    changed: int = 0
    removed: int = 0
    unchanged: int = 0
    problems: list[RowProblem] = field(default_factory=list)


async def preview(
    reader: SheetReader,
    definition: DatasetDef,
    sheet_id: str,
    sheet_range: str,
    column_map: Mapping[str, str],
    current: Mapping[str, LiveFact],
) -> tuple[SyncPlan, list[list[Cell]]]:
    """Read and plan without writing (the test sync before linking). Raises SheetReadError
    or SheetError."""
    rows = await reader.read(sheet_id, sheet_range)
    first = 1 if is_csv_link(sheet_id) else header_row(sheet_range)
    return plan_sync(definition, column_map, rows, first, current), rows


async def sync_dataset(repo: LiveDataRepo, reader: SheetReader, dataset: LiveDataset) -> SyncReport:
    """Sync one linked data set and log the run. Never raises for sheet problems: they end in
    a `failed` run with the last good data kept."""
    link = dataset.sheet
    if link is None:
        raise ValueError(f"{dataset.name} isn't linked to a sheet")
    run = await repo.start_sync(dataset.name)
    current = {f.key: f for f in await repo.list_facts(dataset.name)}
    try:
        plan, _ = await preview(
            reader, dataset.definition, link.sheet_id, link.sheet_range, link.column_map, current
        )
    except (SheetReadError, SheetError) as exc:
        report = SyncReport("failed", problems=[RowProblem(None, None, str(exc))])
        await repo.finish_sync(run, report.status, 0, 0, 0, [p.to_json() for p in report.problems])
        logger.warning("sheet sync failed", extra={"dataset": dataset.name, "reason": str(exc)})
        return report

    counts = {"added": 0, "changed": 0, "unchanged": 0}
    for key, values, _ in plan.upserts:
        counts[await repo.upsert_fact(dataset.name, key, values, CHANGED_BY)] += 1
    removed = 0
    for key in plan.removals:
        removed += await repo.delete_fact(dataset.name, key, CHANGED_BY)
    status: SyncStatus = "partial" if plan.problems else "ok"
    report = SyncReport(
        status, counts["added"], counts["changed"], removed, counts["unchanged"], plan.problems
    )
    await repo.finish_sync(
        run, status, report.added, report.changed, removed, [p.to_json() for p in plan.problems]
    )
    logger.info(
        "sheet sync",
        extra={
            "dataset": dataset.name,
            "status": status,
            "added": report.added,
            "changed": report.changed,
            "removed": removed,
            "skipped": len(plan.problems),
        },
    )
    return report
