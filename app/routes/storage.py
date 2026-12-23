"""Owner controls for local media storage."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, StringConstraints

from app.main import TEMPLATES, app_state
from app.routes.pages import _ctx
from app.routes.workspace import _VOICE_WORK
from app.storage import StorageError, finish_removal, inventory, owner_storage_enabled, schedule_removal


def require_owner(request: Request) -> None:
    if not owner_storage_enabled(request, app_state.settings.freebatch_access_token):
        raise HTTPException(403, "Open Studio on its own computer or sign in to a protected deployment.")


router = APIRouter(dependencies=[Depends(require_owner)])
_cleanup_lock = asyncio.Lock()
StorageKey = Annotated[str, StringConstraints(pattern=r"^(production|cache|batch|editor):[1-9][0-9]{0,18}$")]


class StorageSelection(BaseModel):
    keys: Annotated[list[StorageKey], Field(min_length=1, max_length=25000)]
    confirmation: Literal["DELETE"]


@router.get("/storage", response_class=HTMLResponse)
async def storage_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "storage.html", _ctx(request))


@router.get("/api/storage")
async def storage_inventory():
    return await asyncio.to_thread(inventory, app_state)


@router.post("/api/storage/delete")
async def delete_storage(payload: StorageSelection):
    async with _cleanup_lock:
        if _VOICE_WORK.locked():
            raise HTTPException(409, "Wait for the current voice or thumbnail operation to finish.")
        try:
            removed = schedule_removal(app_state, payload.keys)
        except StorageError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"removed": removed, **await asyncio.to_thread(finish_removal, app_state)}


@router.post("/api/storage/retry")
async def retry_storage():
    async with _cleanup_lock:
        return await asyncio.to_thread(finish_removal, app_state)
