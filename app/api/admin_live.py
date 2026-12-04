"""Live data management (#25, #26; FR-15 to FR-17): data sets, rows, history, CSV import /
export, and the Google Sheet link (test sync, link, sync now, unlink, sync log).

Every route is behind `require_admin`. Rows of a sheet-linked data set are read-only here
(`409`): the sheet is their source (#26). Every write goes through the shared parser in
`app/livedata/service.py`, and the repo marks the groups whose latest answer used a changed
value stale (FR-17).
"""

import builtins
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.admin import _repos, require_admin
from app.config import Settings
from app.livedata.service import (
    CsvProblem,
    RowError,
    data_as_of,
    import_changes,
    is_stale,
    put_row,
    read_csv,
    write_csv,
)
from app.livedata.sheets import (
    RowProblem,
    SheetError,
    SheetReader,
    SheetReadError,
    SyncReport,
    cell_text,
    default_column_map,
    header_row,
    is_csv_link,
    parse_sheet_url,
    plan_sync,
    sync_dataset,
)
from app.repo import Repos
from app.repo.live_data import (
    DatasetDef,
    DatasetExistsError,
    FactChange,
    FieldDef,
    FieldType,
    LiveDataset,
    LiveFact,
    Scalar,
    SheetLink,
    UnknownDatasetError,
)

router = APIRouter(prefix="/admin/live", tags=["admin"], dependencies=[Depends(require_admin)])

CHANGED_BY = "admin"
CHANGED_BY_IMPORT = "csv_import"
SHEET_MANAGED = "This data set is managed in a Google Sheet; change the sheet or unlink it."


class FieldIO(BaseModel):
    name: str
    type: FieldType
    required: bool = False
    unit: str | None = None


class DatasetIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    key_field: str = Field(default="key", min_length=1, max_length=64)
    fields: builtins.list[FieldIO] = Field(min_length=1, max_length=50)


class SheetOut(BaseModel):
    sheet_url: str  # a link to open the sheet
    sheet_range: str
    column_map: dict[str, str]  # sheet column -> data set column


class DatasetOut(BaseModel):
    name: str
    title: str
    description: str | None
    key_field: str
    fields: builtins.list[FieldIO]
    source: Literal["manual", "sheet"]
    rows: int
    updated_at: datetime  # last row change
    data_as_of: datetime  # last row change, or last successful sync for a sheet
    stale: bool  # older than LIVE_DATA_STALE_DAYS
    last_synced_at: datetime | None
    last_sync_status: str | None
    sheet: SheetOut | None


class DatasetList(BaseModel):
    items: builtins.list[DatasetOut]
    # Share a sheet with this address (Viewer) to link it; None: only published CSV links work.
    service_account_email: str | None


class RowOut(BaseModel):
    key: str
    values: dict[str, Scalar]
    updated_at: datetime
    updated_by: str | None


class RowsOut(BaseModel):
    dataset: DatasetOut
    items: builtins.list[RowOut]


class RowIn(BaseModel):
    # Text as typed in the admin table, or numbers; parsed by the field's type.
    values: dict[str, str | int | float | None]


class RowWriteOut(BaseModel):
    change: FactChange
    row: RowOut


class HistoryOut(BaseModel):
    key: str
    old_values: dict[str, Scalar] | None  # None: row added
    new_values: dict[str, Scalar] | None  # None: row deleted
    changed_by: str | None
    changed_at: datetime


class HistoryList(BaseModel):
    items: builtins.list[HistoryOut]


class ProblemOut(BaseModel):
    line: int
    column: str | None
    message: str


class ImportRowOut(BaseModel):
    line: int
    key: str
    change: FactChange
    values: dict[str, Scalar]


class ImportOut(BaseModel):
    dry_run: bool
    applied: bool  # False for a dry run or when there were problems
    counts: dict[FactChange, int]
    rows: builtins.list[ImportRowOut]
    problems: builtins.list[ProblemOut]


def _dataset_out(dataset: LiveDataset, rows: int, request: Request) -> DatasetOut:
    settings: Settings = request.app.state.settings
    d = dataset.definition
    return DatasetOut(
        name=d.name,
        title=d.title,
        description=d.description,
        key_field=d.key_field,
        fields=[
            FieldIO(name=f.name, type=f.type, required=f.required, unit=f.unit) for f in d.fields
        ],
        source=dataset.source,
        rows=rows,
        updated_at=dataset.updated_at,
        data_as_of=data_as_of(dataset),
        stale=is_stale(dataset, request.app.state.clock.now(), settings.live_data_stale_days),
        last_synced_at=dataset.last_synced_at,
        last_sync_status=dataset.last_sync_status,
        sheet=None
        if dataset.sheet is None
        else SheetOut(
            sheet_url=_sheet_url(dataset.sheet.sheet_id),
            sheet_range=dataset.sheet.sheet_range,
            column_map=dict(dataset.sheet.column_map),
        ),
    )


def _sheet_url(sheet_id: str) -> str:
    if is_csv_link(sheet_id):
        return sheet_id
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}"


def _reader(request: Request) -> SheetReader:
    reader: SheetReader | None = getattr(request.app.state, "sheets", None)
    if reader is None:  # pragma: no cover - created at startup
        raise HTTPException(503, "Sheet sync isn't available on this server.")
    return reader


def _row_out(fact: LiveFact) -> RowOut:
    return RowOut(
        key=fact.key,
        values=dict(fact.values),
        updated_at=fact.updated_at,
        updated_by=fact.updated_by,
    )


async def _dataset(repos: Repos, name: str) -> LiveDataset:
    dataset = await repos.live_data.get_dataset(name)
    if dataset is None:
        raise HTTPException(404, f"No live data set named {name!r}.")
    return dataset


async def _manual(repos: Repos, name: str) -> LiveDataset:
    dataset = await _dataset(repos, name)
    if dataset.source == "sheet":
        raise HTTPException(409, SHEET_MANAGED)
    return dataset


async def _rows(repos: Repos, name: str) -> list[LiveFact]:
    try:
        return await repos.live_data.list_facts(name)
    except UnknownDatasetError:  # deleted between the two reads
        raise HTTPException(404, f"No live data set named {name!r}.") from None


@router.get("")
async def list_datasets(request: Request) -> DatasetList:
    repos = _repos(request)
    counts = await repos.live_data.count_rows()
    reader: SheetReader | None = getattr(request.app.state, "sheets", None)
    return DatasetList(
        items=[
            _dataset_out(d, counts.get(d.name, 0), request)
            for d in await repos.live_data.list_datasets()
        ],
        service_account_email=None if reader is None else reader.service_account_email,
    )


@router.post("", status_code=201)
async def create_dataset(body: DatasetIn, request: Request) -> DatasetOut:
    repos = _repos(request)
    try:
        definition = DatasetDef(
            name=body.name,
            title=body.title.strip(),
            description=(body.description or "").strip() or None,
            key_field=body.key_field,
            fields=tuple(
                FieldDef(f.name, f.type, f.required, (f.unit or "").strip() or None)
                for f in body.fields
            ),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        created = await repos.live_data.create_dataset(definition)
    except DatasetExistsError:
        raise HTTPException(409, f"A data set named {body.name!r} already exists.") from None
    return _dataset_out(created, 0, request)


@router.get("/{dataset}/rows")
async def list_rows(dataset: str, request: Request) -> RowsOut:
    repos = _repos(request)
    found = await _dataset(repos, dataset)
    rows = await _rows(repos, dataset)
    return RowsOut(
        dataset=_dataset_out(found, len(rows), request), items=[_row_out(r) for r in rows]
    )


def _text(value: str | int | float | None) -> str:
    return "" if value is None else str(value)


@router.put("/{dataset}/rows/{key}", response_model=None)
async def put_row_route(
    dataset: str, key: str, body: RowIn, request: Request
) -> RowWriteOut | JSONResponse:
    repos = _repos(request)
    definition = (await _manual(repos, dataset)).definition
    given_key = body.values.get(definition.key_field)
    if given_key is not None and _text(given_key).strip() != key:
        raise HTTPException(422, f"{definition.key_field}: doesn't match the row in the URL")
    raw = {name: _text(value) for name, value in body.values.items()}
    raw[definition.key_field] = key
    try:
        written = await put_row(repos.live_data, definition, raw, CHANGED_BY)
    except RowError as exc:
        return JSONResponse(status_code=422, content={"detail": str(exc), "column": exc.column})
    row = next(f for f in await _rows(repos, dataset) if f.key == written.key)
    return RowWriteOut(change=written.change, row=_row_out(row))


@router.delete("/{dataset}/rows/{key}", status_code=204)
async def delete_row(dataset: str, key: str, request: Request) -> Response:
    repos = _repos(request)
    await _manual(repos, dataset)
    if not await repos.live_data.delete_fact(dataset, key, CHANGED_BY):
        raise HTTPException(404, f"No row {key!r} in {dataset}.")
    return Response(status_code=204)


@router.get("/{dataset}/history")
async def history(
    dataset: str, request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> HistoryList:
    repos = _repos(request)
    await _dataset(repos, dataset)
    try:
        entries = await repos.live_data.history(dataset, limit=limit)
    except UnknownDatasetError:
        raise HTTPException(404, f"No live data set named {dataset!r}.") from None
    return HistoryList(
        items=[
            HistoryOut(
                key=e.key,
                old_values=None if e.old_values is None else dict(e.old_values),
                new_values=None if e.new_values is None else dict(e.new_values),
                changed_by=e.changed_by,
                changed_at=e.changed_at,
            )
            for e in entries
        ]
    )


def _problem(p: CsvProblem) -> ProblemOut:
    return ProblemOut(line=p.line, column=p.column, message=p.message)


@router.post("/{dataset}/import", response_model=None)
async def import_csv(
    dataset: str,
    request: Request,
    file: Annotated[UploadFile, File()],
    dry_run: bool = False,
) -> ImportOut | JSONResponse:
    """Validate the whole file first; apply only when every row is valid. Rows that aren't
    in the file are kept (import adds and updates, it doesn't delete)."""
    repos = _repos(request)
    settings: Settings = request.app.state.settings
    definition = (await _manual(repos, dataset)).definition
    max_bytes = settings.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            422, f"The file is larger than MAX_UPLOAD_MB ({settings.max_upload_mb} MB)."
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(
            422, "The file isn't UTF-8 text; export the sheet as CSV UTF-8."
        ) from None

    read = read_csv(definition, text)
    current = {f.key: f for f in await _rows(repos, dataset)}
    planned = import_changes(current, read.rows)
    counts: dict[FactChange, int] = {"added": 0, "changed": 0, "unchanged": 0}
    for _, change in planned:
        counts[change] += 1
    apply = not dry_run and not read.problems
    if apply:
        for row, change in planned:
            if change != "unchanged":
                await repos.live_data.upsert_fact(dataset, row.key, row.values, CHANGED_BY_IMPORT)
    out = ImportOut(
        dry_run=dry_run,
        applied=apply,
        counts=counts,
        rows=[
            ImportRowOut(line=row.line, key=row.key, change=change, values=row.values)
            for row, change in planned
        ],
        problems=[_problem(p) for p in read.problems],
    )
    if read.problems and not dry_run:
        return JSONResponse(status_code=422, content=out.model_dump(mode="json"))
    return out


@router.get("/{dataset}/export")
async def export_csv(dataset: str, request: Request) -> Response:
    repos = _repos(request)
    definition = (await _dataset(repos, dataset)).definition
    rows = await _rows(repos, dataset)
    return Response(
        content=write_csv(definition, rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{dataset}.csv"'},
    )


# --- Google Sheet link (#26; FR-16, ADR-0006) -------------------------------------------------


class SheetIn(BaseModel):
    sheet_url: str = Field(min_length=1, max_length=2000)
    sheet_range: str = Field(min_length=1, max_length=200)
    # Sheet column -> data set column. Omitted: columns named like the data set's are used.
    column_map: dict[str, str] | None = None


class SheetProblemOut(BaseModel):
    row: int | None
    column: str | None
    message: str


class SheetPreviewOut(BaseModel):
    """The test sync: what linking would do, with nothing written."""

    header: builtins.list[str]
    column_map: dict[str, str]
    counts: dict[str, int]  # added, changed, unchanged, removed
    problems: builtins.list[SheetProblemOut]  # rows that would be skipped
    error: str | None  # the sheet was read but can't be synced as mapped (fix and test again)


class SyncOut(BaseModel):
    status: Literal["ok", "partial", "failed"]
    added: int
    changed: int
    unchanged: int
    removed: int
    problems: builtins.list[SheetProblemOut]


class LinkOut(BaseModel):
    dataset: DatasetOut
    sync: SyncOut


class SyncRunOut(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime | None
    status: str | None
    added: int | None
    changed: int | None
    removed: int | None
    errors: builtins.list[SheetProblemOut]


class SyncRunList(BaseModel):
    items: builtins.list[SyncRunOut]


def _problems(problems: builtins.list[RowProblem]) -> builtins.list[SheetProblemOut]:
    return [SheetProblemOut(row=p.row, column=p.column, message=p.message) for p in problems]


def _sync_out(report: SyncReport) -> SyncOut:
    return SyncOut(
        status=report.status,
        added=report.added,
        changed=report.changed,
        unchanged=report.unchanged,
        removed=report.removed,
        problems=_problems(report.problems),
    )


async def _linked(repos: Repos, name: str) -> LiveDataset:
    dataset = await _dataset(repos, name)
    if dataset.sheet is None:
        raise HTTPException(409, f"{name} isn't linked to a Google Sheet.")
    return dataset


@router.post("/{dataset}/sheet", response_model=None)
async def link_sheet(
    dataset: str, body: SheetIn, request: Request, dry_run: bool = False
) -> SheetPreviewOut | LinkOut:
    """Test sync first (read and validate, nothing written); without `dry_run`, then link and
    run the first sync. A sheet that can't be read or used is never linked (`422`)."""
    repos = _repos(request)
    reader = _reader(request)
    definition = (await _dataset(repos, dataset)).definition
    current = {f.key: f for f in await _rows(repos, dataset)}
    try:
        sheet_id = parse_sheet_url(body.sheet_url)
        first_row = 1 if is_csv_link(sheet_id) else header_row(body.sheet_range)
        rows = await reader.read(sheet_id, body.sheet_range)
    except (SheetError, SheetReadError) as exc:
        raise HTTPException(422, str(exc)) from None
    header = [cell_text(c, None).strip() for c in rows[0]] if rows else []
    column_map = (
        default_column_map(definition, header) if body.column_map is None else body.column_map
    )
    try:
        plan = plan_sync(definition, column_map, rows, first_row, current)
    except SheetError as exc:
        if not dry_run:
            raise HTTPException(422, str(exc)) from None
        # The sheet was read: return its columns so the admin can fix the map and test again.
        zero = {"added": 0, "changed": 0, "unchanged": 0, "removed": 0}
        return SheetPreviewOut(
            header=header, column_map=column_map, counts=zero, problems=[], error=str(exc)
        )

    if dry_run:
        return SheetPreviewOut(
            header=header,
            column_map=column_map,
            counts={
                "added": plan.count("added"),
                "changed": plan.count("changed"),
                "unchanged": plan.count("unchanged"),
                "removed": len(plan.removals),
            },
            problems=_problems(plan.problems),
            error=None,
        )
    linked = await repos.live_data.link_sheet(
        dataset, SheetLink(sheet_id, body.sheet_range.strip(), column_map)
    )
    report = await sync_dataset(repos.live_data, reader, linked)
    after = await _dataset(repos, dataset)
    rows_now = len(await _rows(repos, dataset))
    return LinkOut(dataset=_dataset_out(after, rows_now, request), sync=_sync_out(report))


@router.post("/{dataset}/sheet/sync")
async def sync_now(dataset: str, request: Request) -> SyncOut:
    repos = _repos(request)
    linked = await _linked(repos, dataset)
    return _sync_out(await sync_dataset(repos.live_data, _reader(request), linked))


@router.delete("/{dataset}/sheet")
async def unlink_sheet(dataset: str, request: Request) -> DatasetOut:
    """Back to manual: the rows stay and become editable here."""
    repos = _repos(request)
    await _linked(repos, dataset)
    unlinked = await repos.live_data.unlink_sheet(dataset)
    return _dataset_out(unlinked, len(await _rows(repos, dataset)), request)


@router.get("/{dataset}/sync-log")
async def sync_log(
    dataset: str, request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> SyncRunList:
    repos = _repos(request)
    await _dataset(repos, dataset)
    try:
        runs = await repos.live_data.sync_runs(dataset, limit=limit)
    except UnknownDatasetError:
        raise HTTPException(404, f"No live data set named {dataset!r}.") from None
    return SyncRunList(
        items=[
            SyncRunOut(
                id=r.id,
                started_at=r.started_at,
                finished_at=r.finished_at,
                status=r.status,
                added=r.added,
                changed=r.changed,
                removed=r.removed,
                errors=[SheetProblemOut.model_validate(e) for e in r.errors],
            )
            for r in runs
        ]
    )
