"""Page routes (HTML)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from app.config import get_settings
from app.constants import MAX_PRODUCTION_SOURCE_CHARS
from app.main import TEMPLATES, app_state
from app.storage import owner_storage_enabled

router = APIRouter()


def _ctx(request: Request, **extra):
    from app.pricing import stale_warning_message

    settings = get_settings()
    ctx = {
        "request": request,
        "app_name": settings.app_name,
        "version": settings.version,
        "free_only_mode": app_state.runtime.get_bool("free_only_mode", True),
        "csrf_token": app_state.csrf.token(),
        "show_storage": owner_storage_enabled(request, settings.freebatch_access_token),
        "stale_warning": stale_warning_message(
            app_state.db, app_state.runtime.get_int("pricing_stale_days", 14)
        ),
    }
    ctx.update(extra)
    return ctx


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return TEMPLATES.TemplateResponse(request, "dashboard.html", _ctx(request))


@router.get("/batches/new-image", response_class=HTMLResponse)
async def new_image_batch(request: Request):
    return TEMPLATES.TemplateResponse(
        request, "new_image_batch.html", _ctx(request)
    )


@router.get("/batches/new-video", response_class=HTMLResponse)
async def new_video_batch(request: Request):
    return TEMPLATES.TemplateResponse(
        request, "new_video_batch.html", _ctx(request)
    )


@router.get("/batches", response_class=HTMLResponse)
async def batches(request: Request):
    return TEMPLATES.TemplateResponse(request, "batches.html", _ctx(request))


@router.get("/productions", response_class=HTMLResponse)
async def productions(request: Request):
    return TEMPLATES.TemplateResponse(request, "productions.html", _ctx(request))


@router.get("/editor", response_class=HTMLResponse)
async def video_editor(request: Request):
    return TEMPLATES.TemplateResponse(
        request, "video_editor.html",
        _ctx(
            request,
            media_capabilities=app_state.media.status().to_dict(),
            max_video_upload_size_mb=app_state.settings.max_video_upload_size_mb,
        ),
    )


@router.get("/productions/new", response_class=HTMLResponse)
async def new_production(request: Request, series_id: int | None = Query(None, ge=1, le=2**63 - 1)):
    series = app_state.db.get_series(series_id) if series_id else None
    if series_id and not series:
        raise HTTPException(404, "Series not found.")
    return TEMPLATES.TemplateResponse(
        request, "new_production.html",
        _ctx(
            request,
            series=series,
            max_production_source_chars=MAX_PRODUCTION_SOURCE_CHARS,
            google_ai_configured=app_state.google_ai.configured,
            image_generation_ready=any(
                provider and provider.is_configured()
                for provider in (
                    app_state.providers.get("agnes_image"),
                    app_state.providers.get("cloudflare_image"),
                    app_state.providers.get("pollinations_image"),
                    app_state.providers.get("nvidia_image"),
                    app_state.providers.get("ai_horde"),
                )
            ),
            video_generation_ready=any(
                provider and provider.is_configured()
                for provider in (
                    app_state.providers.get("agnes_video"),
                    app_state.providers.get("pollinations_video"),
                    app_state.providers.get("nvidia_video"),
                )
            ),
            media_capabilities=app_state.media.status().to_dict(),
            kokoro_voices=app_state.media.kokoro_voices,
        ),
    )


@router.get("/productions/{production_id}", response_class=HTMLResponse)
async def production_detail(request: Request, production_id: int):
    production = app_state.db.get_production(production_id)
    if not production:
        raise HTTPException(status_code=404, detail="production not found")
    return TEMPLATES.TemplateResponse(
        request, "production_detail.html",
        _ctx(
            request, production_id=production_id, production=production, section="overview",
            series=app_state.db.get_series(production["series_id"]) if production["series_id"] else None,
        ),
    )


@router.get("/batches/{batch_id}", response_class=HTMLResponse)
async def batch_detail(request: Request, batch_id: int):
    batch = app_state.db.get_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="batch not found")
    return TEMPLATES.TemplateResponse(
        request, "batch_detail.html",
        _ctx(request, batch_id=batch_id, batch=batch),
    )


@router.get("/providers", response_class=HTMLResponse)
async def providers(request: Request):
    return TEMPLATES.TemplateResponse(request, "providers.html", _ctx(request))


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    return TEMPLATES.TemplateResponse(request, "settings.html", _ctx(request))


@router.get("/logs", response_class=HTMLResponse)
async def logs(request: Request):
    return TEMPLATES.TemplateResponse(request, "logs.html", _ctx(request))
