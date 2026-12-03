"""Cron-protected endpoints under /internal/* (CRON_SECRET bearer token).

Called by `.github/workflows/scheduled.yml`. Without CRON_SECRET they answer `503`.
"""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.api.admin import _repos
from app.auth import password_matches
from app.config import Settings
from app.livedata.sheets import SheetReader, sync_dataset

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)


def require_cron(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    settings: Settings = request.app.state.settings
    if settings.cron_secret is None:
        raise HTTPException(503, "CRON_SECRET isn't set on this server.")
    if credentials is None or not password_matches(
        credentials.credentials, settings.cron_secret.get_secret_value()
    ):
        raise HTTPException(401, "Missing or wrong cron secret.", {"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(require_cron)])


class DatasetSync(BaseModel):
    name: str
    status: Literal["ok", "partial", "failed"]
    added: int
    changed: int
    removed: int
    skipped: int  # rows not synced because they were invalid


class SyncSheetsOut(BaseModel):
    datasets: list[DatasetSync]
    ok: int
    partial: int
    failed: int


@router.post("/sync-sheets")
async def sync_sheets(request: Request) -> SyncSheetsOut:
    """Sync every sheet-linked data set; one failing data set doesn't stop the others."""
    repos = _repos(request)
    reader: SheetReader = request.app.state.sheets
    results: list[DatasetSync] = []
    for dataset in await repos.live_data.list_datasets():
        if dataset.source != "sheet" or dataset.sheet is None:
            continue
        try:
            report = await sync_dataset(repos.live_data, reader, dataset)
        except Exception:
            # A database error mid-run: log it and go on with the next data set.
            logger.exception("sheet sync error", extra={"dataset": dataset.name})
            results.append(
                DatasetSync(
                    name=dataset.name, status="failed", added=0, changed=0, removed=0, skipped=0
                )
            )
            continue
        results.append(
            DatasetSync(
                name=dataset.name,
                status=report.status,
                added=report.added,
                changed=report.changed,
                removed=report.removed,
                skipped=len(report.problems) if report.status == "partial" else 0,
            )
        )
    count = {s: sum(1 for r in results if r.status == s) for s in ("ok", "partial", "failed")}
    return SyncSheetsOut(datasets=results, **count)
