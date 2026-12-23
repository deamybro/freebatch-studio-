"""API routes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from starlette.background import BackgroundTask

from app.config import (
    BASE_DIR,
    get_agnes_api_key,
    get_cloudflare_account_id,
    get_cloudflare_api_token,
    get_horde_api_key,
    get_nvidia_api_key,
    get_pollinations_api_key,
)
from app.constants import MAX_PRODUCTION_SOURCE_CHARS, PROVIDER_NAMES
from app.database import iso_to_epoch
from app.google_ai import GoogleAIError
from app.main import app_state
from app.manifest import write_manifest
from app.media_toolchain import MediaToolError
from app.parsers import parse_input
from app.pricing import (
    PricingError,
    check_free_only,
    large_batch_requires_ack,
    stale_warning_message,
)
from app.production_service import (
    ProductionServiceError,
    anchored_prompt,
    approve_script,
    character_image_type,
    fallback_generation_to_images,
    production_detail,
    production_cast_library,
    queue_assembly,
    resolve_character_cast,
    resolve_provider_chain,
    start_generation,
)
from app.production_service import create_production as create_production_project
from app.production_service import list_productions as list_production_projects
from app.reference_storage import ReferenceStorageError, normalize_character_portrait
from app.schemas import (
    BatchCreateRequest,
    AutoImageRequest,
    AutoProductionRequest,
    EditPlanUpdate,
    ProductionCreateRequest,
    SettingsUpdate,
)
from app.script_timing import fitted_script_issue, script_shots
from app.security import json_safe, mask_secret, validate_remote_url
from app.zipper import create_batch_zip

router = APIRouter(prefix="/api")


async def _read_upload_limited(file: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, f"file too large (max {limit // (1024 * 1024)}MB)")
        chunks.append(chunk)
    return b"".join(chunks)


def _audio_type(data: bytes) -> tuple[str, str] | None:
    head = data[:64]
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio/wav", ".wav"
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "audio/mpeg", ".mp3"
    if head.startswith(b"fLaC"):
        return "audio/flac", ".flac"
    if head.startswith(b"OggS"):
        return "audio/ogg", ".ogg"
    return None


def _video_type(data: bytes) -> tuple[str, str] | None:
    if len(data) >= 12 and data[4:8] == b"ftyp":
        if data[8:12] == b"qt  ":
            return "video/quicktime", ".mov"
        return "video/mp4", ".mp4"
    if data.startswith(b"\x1aE\xdf\xa3"):
        return "video/webm", ".webm"
    return None


def _edit_project_to_dict(row: dict) -> dict:
    return {
        "id": row["id"], "title": row["title"],
        "source_name": row["source_name"],
        "source_size_bytes": row["source_size_bytes"],
        "status": row["status"], "instructions": row["instructions"],
        "metadata": _json_loads(row.get("metadata_json")),
        "analysis": _json_loads(row.get("analysis_json")),
        "plan": _json_loads(row.get("plan_json")),
        "has_output": bool(row.get("output_path")),
        "error_message": row.get("error_message"),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "approved_at": row.get("approved_at"),
        "source_url": f"/api/editor/projects/{row['id']}/source",
    }


def _media_summary(raw: dict) -> dict:
    streams = raw.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fmt = raw.get("format") or {}
    duration = fmt.get("duration") or video.get("duration")
    try:
        duration_value = round(float(duration), 3) if duration is not None else None
    except (TypeError, ValueError):
        duration_value = None
    return {
        "duration_seconds": duration_value,
        "width": video.get("width"), "height": video.get("height"),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "has_audio": bool(audio), "format": fmt.get("format_name"),
        "bit_rate": fmt.get("bit_rate"),
    }


def _suggest_edit_plan(project: dict) -> tuple[dict, dict]:
    metadata = _json_loads(project.get("metadata_json"))
    instructions = " ".join((project.get("instructions") or "").split())
    lower = instructions.lower()
    duration = metadata.get("duration_seconds")
    actions: list[dict] = []

    def add(action_type: str, reason: str, **params) -> None:
        actions.append({
            "order": len(actions) + 1, "type": action_type,
            "params": params, "reason": reason,
        })

    if any(word in lower for word in ("vertical", "reel", "tiktok", "shorts", "9:16")):
        add("reframe", "Prepare the requested mobile-first delivery.", aspect_ratio="9:16")
    if any(word in lower for word in ("caption", "subtitle")):
        add("captions", "Captions were requested; transcript approval is required.", mode="auto_transcribe")
    if any(word in lower for word in ("noise", "audio", "volume", "sound")):
        add("audio_cleanup", "Review intelligibility and normalize speech safely.", target_lufs=-16, true_peak_db=-1.5)
    if any(word in lower for word in ("short", "trim", "cut", "pacing")):
        target = min(float(duration or 30), 30.0)
        add("pacing_review", "Find pauses, repetitions and weak beats before trimming.", target_seconds=target)
    if any(word in lower for word in ("colour", "color", "bright", "cinematic")):
        add("color_review", "Match exposure, white balance and shot-to-shot contrast.", style="natural")
    if any(word in lower for word in ("intro", "title", "logo", "outro", "b-roll", "broll")):
        add("asset_insertion", "Additional media was requested; use only supplied or licensed assets.", requires_assets=True)
    if not actions:
        add("story_review", "Identify the hook, strongest moments and removable repetition.", ai_vision_required=True)
        add("pacing_review", "Enter late and leave early on each meaningful beat.", target_seconds=None)
        if metadata.get("has_audio"):
            add("audio_cleanup", "Check dialogue clarity, noise and abrupt level changes.", target_lufs=-16, true_peak_db=-1.5)
        add("caption_review", "Create captions only after the spoken transcript is verified.", ai_transcription_required=True)
    add("final_qc", "Review the full export and a mobile-sized preview before delivery.", checks=[
        "sync", "readability", "black_frames", "frozen_frames", "audio_peaks", "licensed_media",
    ])
    analysis = {
        "engine": "foundation-rules-v1", "ai_connected": False,
        "summary": (
            "A safe starter plan was created from the upload metadata and instructions. "
            "Content-aware shot analysis will activate when a vision model is connected."
        ),
        "signals": {
            "duration_seconds": duration,
            "resolution": (
                f"{metadata.get('width')}x{metadata.get('height')}"
                if metadata.get("width") and metadata.get("height") else None
            ),
            "has_audio": metadata.get("has_audio"),
        },
    }
    plan = {
        "version": 1, "approval_required": True,
        "source_duration_seconds": duration, "instructions": instructions,
        "actions": actions,
        "render": {"preserve_source": True, "container": "mp4", "quality": "high"},
    }
    return analysis, plan


# ---------------------------------------------------------------------------
# serialization helpers
# ---------------------------------------------------------------------------
def job_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "batch_id": row["batch_id"],
        "job_index": row["job_index"],
        "type": row["type"],
        "prompt": row["prompt"],
        "negative_prompt": row["negative_prompt"],
        "provider": row["provider"],
        "provider_name": PROVIDER_NAMES.get(row["provider"], row["provider"]),
        "model": row["model"],
        "fallback_provider": row["fallback_provider"],
        "requested_settings": _json_loads(row["requested_settings"]),
        "actual_settings": _json_loads(row["actual_settings"]),
        "status": row["status"],
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "remote_task_id": row["remote_task_id"],
        "remote_video_id": row["remote_video_id"],
        "remote_output_url": row["remote_output_url"],
        "local_output_path": row["local_output_path"],
        "error_type": row["error_type"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
        "updated_at": row["updated_at"],
        "generation_seconds": (
            round((iso_to_epoch(row["completed_at"]) or 0) - (iso_to_epoch(row["started_at"]) or 0), 1)
            if row["completed_at"] and row["started_at"] else None
        ),
    }


def batch_to_dict(row) -> dict:
    started = iso_to_epoch(row["created_at"])
    return {
        "id": row["id"],
        "name": row["name"],
        "media_type": row["media_type"],
        "status": row["status"],
        "total_jobs": row["total_jobs"],
        "completed_jobs": row["completed_jobs"],
        "failed_jobs": row["failed_jobs"],
        "pricing_acknowledged": bool(row["pricing_acknowledged"]),
        "fallback_provider": row["fallback_provider"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "elapsed_seconds": (
            round(iso_to_epoch(row["updated_at"]) - started, 1)
            if started and row["status"] in ("running", "paused") else None
        ),
    }


def _json_loads(value) -> dict:
    if not value:
        return {}
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return {}


def _service_result(callable_, *args, **kwargs):
    try:
        return callable_(*args, **kwargs)
    except ProductionServiceError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


# ---------------------------------------------------------------------------
# CSRF / meta
# ---------------------------------------------------------------------------
@router.get("/csrf")
async def csrf_token():
    return {"token": app_state.csrf.token()}


@router.get("/system/capabilities")
async def system_capabilities():
    return {
        "media": app_state.media.status().to_dict(),
        "production": {
            "projects": True,
            "scene_generation": True,
            "editing": app_state.media.status().editing_ready,
            "narration": app_state.media.status().narration_ready,
            "google_planning": app_state.google_ai.configured,
            "google_narration": app_state.media.status().google_tts,
            "private_reference_uploads": app_state.reference_storage.configured,
        },
    }


@router.get("/examples/{kind}.csv")
async def example_csv(kind: str):
    base = BASE_DIR / "examples"
    if kind == "image":
        path = base / "image_batch.csv"
    elif kind == "video":
        path = base / "video_batch.csv"
    else:
        raise HTTPException(404, "unknown example")
    if not path.exists():
        raise HTTPException(404, "example not found")
    return FileResponse(path, media_type="text/csv")


# ---------------------------------------------------------------------------
# dashboard
# ---------------------------------------------------------------------------
@router.get("/dashboard")
async def dashboard():
    db = app_state.db
    counts = db.job_counts_all()
    batches_today = db._query_one(
        "SELECT COUNT(*) AS n FROM batches WHERE substr(created_at,1,10)=substr(date('now'),1,10)"
    )
    total_batches = db.count_batches()
    free_only = app_state.runtime.get_bool("free_only_mode", True)

    health = await _providers_health(force=False)
    online = sum(1 for h in health.values() if h and h.reachable is True)
    offline = sum(1 for h in health.values() if h and h.reachable is False)

    storage = _output_dir_usage_mb()
    return {
        "batches_today": int(batches_today["n"]) if batches_today else 0,
        "total_batches": total_batches,
        "jobs": counts,
        "free_only_mode": free_only,
        "providers_online": online,
        "providers_offline": offline,
        "providers": {
            name: h.to_dict() if h else None for name, h in health.items()
        },
        "storage_used_mb": round(storage, 2) if storage else None,
        "pricing_stale": bool(
            stale_warning_message(
                db, app_state.runtime.get_int("pricing_stale_days", 14)
            )
        ),
        "pricing_warning": stale_warning_message(
            db, app_state.runtime.get_int("pricing_stale_days", 14)
        ),
    }


def _output_dir_usage_mb() -> float:
    total = 0.0
    root = app_state.runtime.output_dir_path()
    if not root.exists():
        return 0.0
    for path in root.rglob("*"):
        if path.is_file():
            total += path.stat().st_size
    return total / (1024 * 1024)


async def _providers_health(force: bool = False) -> dict:
    import time

    now = time.time()
    out: dict[str, object] = {}
    tasks = []
    names = []
    for name, provider in app_state.providers.items():
        cached = app_state.health_cache.get(name)
        if not force and cached and (now - cached[0]) < 30:
            out[name] = cached[1]
            continue
        tasks.append(provider.healthcheck())
        names.append(name)
    if tasks:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for name, result in zip(names, results, strict=False):
            if isinstance(result, Exception):
                continue
            app_state.health_cache[name] = (time.time(), result)
            out[name] = result
    return out


# ---------------------------------------------------------------------------
# batch creation / parsing
# ---------------------------------------------------------------------------
@router.post("/batches/parse")
async def parse_batch(request: Request):
    body = await request.json()
    media_type = body.get("media_type")
    if media_type not in ("image", "video"):
        raise HTTPException(400, "media_type must be 'image' or 'video'")
    defaults = body.get("defaults") or {}
    jobs, errors = parse_input(
        media_type,
        body.get("text"),
        body.get("csv"),
        defaults,
    )
    return {"count": len(jobs), "jobs": jobs, "errors": errors}


# ---------------------------------------------------------------------------
# production projects
# ---------------------------------------------------------------------------
@router.get("/google-ai/status")
async def google_ai_status():
    return {
        "configured": app_state.google_ai.configured,
        "planning_model": app_state.settings.google_planning_model,
        "tts_model": app_state.settings.google_tts_model,
        "voice": app_state.settings.google_tts_voice,
    }


@router.post("/google-ai/verify")
async def verify_google_ai():
    try:
        return await app_state.google_ai.verify()
    except GoogleAIError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/productions/check-script")
async def check_production_script(
    script: str = Body(embed=True, max_length=MAX_PRODUCTION_SOURCE_CHARS),
    snappy: bool = Body(default=False, embed=True),
):
    shots = script_shots(script, snappy=snappy)
    estimated_seconds = sum(shot.duration_seconds for shot in shots)
    return {
        "estimated_seconds": estimated_seconds,
        "shot_count": len(shots),
        "spoken_words": sum(len(shot.narration.split()) for shot in shots),
        "issue": fitted_script_issue(shots),
    }


@router.post("/productions/auto", status_code=201)
async def create_automatic_production(payload: AutoProductionRequest):
    if not app_state.google_ai.configured:
        raise HTTPException(
            409,
            "Google AI is not configured. Add GOOGLE_API_KEY to the local .env file and restart.",
        )
    if payload.voice and (
        not payload.voice.startswith("kokoro:")
        or payload.voice[7:] not in app_state.media.kokoro_voices
    ):
        raise HTTPException(422, "Choose an installed Kokoro voice.")
    is_explainer = payload.render_engine == "explainer"
    cast = [] if is_explainer else _service_result(
        resolve_character_cast, _service_result(production_cast_library, app_state, payload.series_id),
        payload.character_reference_ids, "\n".join(filter(None, (payload.idea, payload.script))),
    )
    if cast and payload.visuals_mode == "motion" and payload.media_provider != "nvidia_video" and not app_state.reference_storage.configured:
        raise HTTPException(409, "Motion character references require private R2 storage. Choose narrated still images to use saved portraits without R2.")
    explainer_spec: str | None = None
    try:
        if is_explainer:
            planned, explainer_spec = await app_state.google_ai.plan_explainer(payload)
        else:
            planned = await app_state.google_ai.plan_production(payload, **({"cast": cast} if cast else {}))
    except GoogleAIError as exc:
        raise HTTPException(422 if exc.status_code == 422 else 502, str(exc)) from exc
    created = _service_result(
        create_production_project, app_state,
        planned.model_copy(update={
            "visuals_mode": "stills" if is_explainer else payload.visuals_mode,
            "media_provider": payload.media_provider,
            "series_id": payload.series_id,
            "voice": payload.voice,
            "style_preset": "cartoon_explainer" if is_explainer else payload.style_preset,
            "framing_mode": payload.framing_mode,
            "captions_enabled": False if is_explainer else payload.captions_enabled,
            "sfx_enabled": payload.sfx_enabled,
            "multi_voice_enabled": payload.multi_voice_enabled,
            "caption_style": payload.caption_style,
            "music_style": payload.music_style,
            "render_engine": payload.render_engine,
            "explainer_spec": explainer_spec,
        }),
    )
    production_id = created["id"]
    app_state.db.set_production_auto_run(production_id, payload.auto_start)
    if payload.auto_fact_check:
        try:
            report = await app_state.google_ai.fact_check_script(
                title=planned.title,
                script=planned.script,
                style_preset="cartoon_explainer" if is_explainer else payload.style_preset,
                language=payload.language,
            )
            app_state.db.set_production_fact_check(production_id, json.dumps(report, ensure_ascii=False))
        except Exception:  # pragma: no cover - defensive, never block video creation
            pass
    if not payload.auto_start:
        return production_detail(app_state, production_id)
    try:
        approve_script(app_state, production_id)
        return start_generation(app_state, production_id)
    except ProductionServiceError as exc:
        app_state.db.set_production_auto_run(production_id, False)
        result = production_detail(app_state, production_id)
        result["automation_notice"] = exc.detail
        return result


@router.post("/images/auto", status_code=201)
async def create_automatic_images(payload: AutoImageRequest):
    """Create a small image-only batch without requiring a planning model."""
    cast = _service_result(
        resolve_character_cast, _service_result(production_cast_library, app_state, payload.series_id),
        payload.character_reference_ids, payload.prompt,
    )
    primary, fallbacks, default_model = _service_result(
        resolve_provider_chain,
        app_state,
        media_type="image",
        requested=payload.provider,
        has_cast=bool(cast),
    )
    if cast and primary not in ("agnes_image", "cloudflare_image") and not (
        primary == "pollinations_image" and app_state.reference_storage.configured
    ):
        raise HTTPException(409, "Saved character references require Agnes Image or Cloudflare Workers AI")
    fallback = fallbacks[0] if fallbacks else None
    fallback_rest = fallbacks[1:]
    for provider in filter(None, (primary, *fallbacks)):
        try:
            check_free_only(
                app_state.db, provider, None,
                app_state.runtime.get_bool("free_only_mode", True),
            )
        except PricingError as exc:
            raise HTTPException(400, str(exc)) from exc

    title = " ".join(payload.prompt.split())[:96]
    batch_id = app_state.db.create_batch(
        f"Image: {title}", "image", fallback, pricing_acknowledged=True,
    )
    settings: dict = {
        "size": payload.quality,
        "ratio": payload.aspect_ratio,
        "output_format": "url",
        "negative_prompt": payload.negative_prompt,
    }
    if fallback_rest:
        settings["_fallback_chain"] = fallback_rest
    if cast:
        settings["character_reference_ids"] = [character["id"] for character in cast]
    model = (payload.model or "").strip() or default_model
    jobs = [
        {
            "job_index": index,
            "type": character_image_type(cast),
            "prompt": anchored_prompt(payload.prompt, cast),
            "negative_prompt": payload.negative_prompt,
            "provider": primary,
            "model": model,
            "fallback_provider": fallback,
            "max_attempts": app_state.runtime.get_int("max_attempts", 3),
            "requested_settings": settings,
        }
        for index in range(payload.count)
    ]
    app_state.db.create_jobs(batch_id, jobs)
    result = batch_to_dict(app_state.db.get_batch(batch_id))
    result.update({"provider": primary, "fallback_provider": fallback})
    return result


@router.get("/characters")
async def list_character_references(series_id: int | None = Query(None, ge=1, le=2**63 - 1)):
    return {
        "characters": _service_result(production_cast_library, app_state, series_id),
        "motion_ready": app_state.reference_storage.configured,
    }


@router.post("/characters", status_code=201)
async def create_character_reference(
    file: UploadFile = File(...),
    name: str = Form(..., min_length=1, max_length=80),
    appearance: str = Form("", max_length=400),
):
    name = " ".join(name.split())
    if not name:
        raise HTTPException(422, "enter a character name")
    data = await _read_upload_limited(file, 8 * 1024 * 1024)
    try:
        portrait = await asyncio.to_thread(normalize_character_portrait, data)
    except ReferenceStorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        return app_state.db.create_character_reference(name, appearance.strip(), portrait)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/characters/{reference_id}/portrait")
async def get_character_portrait(reference_id: int):
    if not 1 <= reference_id <= 2**63 - 1:
        raise HTTPException(404, "character reference not found")
    reference = app_state.db.character_reference(reference_id)
    if not reference:
        raise HTTPException(404, "character reference not found")
    return Response(
        reference["image"], media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/productions", status_code=201)
async def create_production(payload: ProductionCreateRequest):
    return _service_result(create_production_project, app_state, payload)


@router.get("/productions")
async def list_productions(
    offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
):
    return list_production_projects(app_state, limit=limit, offset=offset)


@router.get("/productions/{production_id}")
async def get_production(production_id: int):
    return _service_result(production_detail, app_state, production_id)


@router.post("/productions/{production_id}/approve-script")
async def approve_production_script(production_id: int):
    return _service_result(approve_script, app_state, production_id)


@router.post("/productions/{production_id}/fact-check")
async def fact_check_production(production_id: int):
    production = app_state.db.get_production(production_id)
    if not production:
        raise HTTPException(404, "production not found")
    script_row = app_state.db.production_script(production_id)
    script_text = (script_row or {}).get("content") or ""
    report = await app_state.google_ai.fact_check_script(
        title=str(production.get("title") or ""),
        script=script_text,
        style_preset=str(production.get("style_preset") or "auto"),
        language=str(production.get("language") or "en"),
    )
    app_state.db.set_production_fact_check(production_id, json.dumps(report, ensure_ascii=False))
    return _service_result(production_detail, app_state, production_id)


@router.get("/productions/{production_id}/sources")
async def download_production_sources(production_id: int):
    from app.fact_checker import format_sources_txt

    production = app_state.db.get_production(production_id)
    if not production:
        raise HTTPException(404, "production not found")
    raw = production.get("fact_check_json")
    if not raw:
        raise HTTPException(404, "fact-check report is not available yet")
    try:
        report = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(500, "stored fact-check report is invalid") from exc
    content = format_sources_txt(report, str(production.get("title") or "Production"))
    return PlainTextResponse(
        content,
        headers={"Content-Disposition": f'attachment; filename="production-{production_id}-sources.txt"'},
    )


@router.post("/productions/{production_id}/start")
async def start_production(production_id: int):
    return _service_result(start_generation, app_state, production_id)


@router.post("/productions/{production_id}/fallback-images")
async def fallback_production_to_images(production_id: int):
    return _service_result(fallback_generation_to_images, app_state, production_id)


@router.post("/productions/{production_id}/assemble")
async def assemble_production(production_id: int):
    return _service_result(queue_assembly, app_state, production_id)


@router.post("/productions/{production_id}/background-music")
async def upload_production_music(
    production_id: int,
    file: UploadFile = File(...),  # noqa: B008
    volume: float = Form(default=0.14, ge=0, le=0.5),
):
    production = app_state.db.get_production(production_id)
    if not production:
        raise HTTPException(404, "production not found")
    if production["status"] in ("narrating", "assembling", "completed"):
        raise HTTPException(409, "background music is locked after assembly begins")
    limit = app_state.settings.max_audio_upload_size_mb * 1024 * 1024
    data = await _read_upload_limited(file, limit)
    if not data:
        raise HTTPException(400, "empty file")
    detected = _audio_type(data)
    if not detected:
        raise HTTPException(400, "music must be MP3, WAV, FLAC, or Ogg audio")
    _, extension = detected
    root = app_state.settings.production_output_dir_path().resolve()
    directory = (root / str(production_id) / "assets").resolve()
    if not directory.is_relative_to(root):
        raise HTTPException(400, "invalid production asset path")
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"background_music{extension}"
    temporary = destination.with_suffix(destination.suffix + ".part")
    await asyncio.to_thread(temporary.write_bytes, data)
    temporary.replace(destination)
    relative = str(destination.relative_to(root))
    try:
        app_state.db.set_production_background_music(production_id, relative, volume)
    except ValueError as exc:
        destination.unlink(missing_ok=True)
        status = 404 if "not found" in str(exc) else 409
        raise HTTPException(status, str(exc)) from exc
    return _service_result(production_detail, app_state, production_id)


@router.get("/productions/{production_id}/final")
async def download_production_final(production_id: int, download: bool = False):
    production = app_state.db.get_production(production_id)
    if not production:
        raise HTTPException(404, "production not found")
    relative = production.get("final_output_path")
    if not relative:
        raise HTTPException(404, "final render is not available")
    root = app_state.settings.production_output_dir_path().resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "final render file is missing")
    return FileResponse(
        path, media_type="video/mp4", filename=f"{production['title']}.mp4",
        content_disposition_type="attachment" if download else "inline",
    )


# ---------------------------------------------------------------------------
# AI-assisted video editor
# ---------------------------------------------------------------------------
@router.get("/editor/projects")
async def list_edit_projects(
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
):
    rows = app_state.db.list_edit_projects(limit=limit, offset=offset)
    return {
        "total": app_state.db.count_edit_projects(),
        "projects": [_edit_project_to_dict(row) for row in rows],
        "capabilities": {
            **app_state.media.status().to_dict(),
            "ai_analysis": False,
        },
    }


@router.post("/editor/projects", status_code=201)
async def create_edit_project(
    title: str = Form(""), instructions: str = Form(""),
    file: UploadFile = File(...),  # noqa: B008
):
    clean_title = " ".join(title.split())[:160]
    clean_instructions = instructions.strip()[:10000]
    source_name = Path(file.filename or "uploaded-video").name[:180]
    limit = app_state.settings.max_video_upload_size_mb * 1024 * 1024
    root = app_state.settings.editor_upload_dir_path().resolve()
    root.mkdir(parents=True, exist_ok=True)
    first = await file.read(1024 * 1024)
    detected = _video_type(first)
    if not detected:
        await file.close()
        raise HTTPException(400, "unsupported or invalid video; use MP4, MOV or WebM")
    _, extension = detected
    destination = root / f"{uuid.uuid4().hex}{extension}"
    temporary = destination.with_suffix(destination.suffix + ".part")
    size = len(first)
    if size > limit:
        await file.close()
        raise HTTPException(413, f"file too large (max {app_state.settings.max_video_upload_size_mb}MB)")
    try:
        with temporary.open("wb") as handle:
            handle.write(first)
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(
                        413,
                        f"file too large (max {app_state.settings.max_video_upload_size_mb}MB)",
                    )
                handle.write(chunk)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    metadata: dict = {
        "size_bytes": size, "inspection_available": False,
        "mime_type": detected[0],
    }
    if app_state.media.status().ffprobe:
        try:
            raw = await app_state.media.probe(destination, require_audio=False)
            metadata.update(_media_summary(raw))
            metadata["inspection_available"] = True
        except MediaToolError as exc:
            destination.unlink(missing_ok=True)
            raise HTTPException(400, f"video inspection failed: {exc}") from exc
    try:
        project_id = app_state.db.create_edit_project(
            clean_title or Path(source_name).stem[:160] or "Untitled edit",
            source_name, str(destination), size, clean_instructions or None, metadata,
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return _edit_project_to_dict(app_state.db.get_edit_project(project_id))


@router.get("/editor/projects/{project_id}")
async def get_edit_project(project_id: int):
    project = app_state.db.get_edit_project(project_id)
    if not project:
        raise HTTPException(404, "edit project not found")
    return _edit_project_to_dict(project)


def _edit_source_path(project: dict) -> Path:
    root = app_state.settings.editor_upload_dir_path().resolve()
    path = Path(project["source_path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "source video is missing")
    return path


@router.get("/editor/projects/{project_id}/source")
async def get_edit_source(project_id: int):
    project = app_state.db.get_edit_project(project_id)
    if not project:
        raise HTTPException(404, "edit project not found")
    path = _edit_source_path(project)
    mime = {
        ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
    }.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path, media_type=mime, filename=project["source_name"],
        content_disposition_type="inline",
    )


@router.post("/editor/projects/{project_id}/suggest")
async def suggest_edit_project(project_id: int):
    project = app_state.db.get_edit_project(project_id)
    if not project:
        raise HTTPException(404, "edit project not found")
    analysis, plan = _suggest_edit_plan(project)
    app_state.db.save_edit_suggestion(project_id, analysis, plan)
    return _edit_project_to_dict(app_state.db.get_edit_project(project_id))


@router.put("/editor/projects/{project_id}/plan")
async def update_edit_plan(project_id: int, payload: EditPlanUpdate):
    project = app_state.db.get_edit_project(project_id)
    if not project:
        raise HTTPException(404, "edit project not found")
    encoded = json.dumps(payload.plan, ensure_ascii=False)
    if len(encoded) > 100000:
        raise HTTPException(413, "edit plan is too large")
    if not isinstance(payload.plan.get("actions"), list):
        raise HTTPException(400, "edit plan must contain an actions list")
    app_state.db.save_edit_plan(project_id, payload.plan)
    return _edit_project_to_dict(app_state.db.get_edit_project(project_id))


@router.post("/editor/projects/{project_id}/approve")
async def approve_edit_project(project_id: int):
    project = app_state.db.get_edit_project(project_id)
    if not project:
        raise HTTPException(404, "edit project not found")
    if not project.get("plan_json"):
        raise HTTPException(409, "create or save an edit plan before approval")
    app_state.db.approve_edit_plan(project_id)
    return _edit_project_to_dict(app_state.db.get_edit_project(project_id))


@router.post("/batches", status_code=201)
async def create_batch(payload: BatchCreateRequest, request: Request):
    idempotency_key = request.headers.get("idempotency-key", "").strip()
    if len(idempotency_key) > 128:
        raise HTTPException(400, "Idempotency-Key is too long (max 128 characters)")
    request_hash = hashlib.sha256(
        json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    if not payload.jobs:
        raise HTTPException(400, "no jobs to create")
    if len(payload.jobs) > 5000:
        raise HTTPException(400, "too many jobs (max 5000)")

    providers_used = {j.provider for j in payload.jobs}
    if payload.fallback_provider:
        providers_used.add(payload.fallback_provider)
    for provider in providers_used:
        try:
            check_free_only(
                app_state.db, provider, None,
                app_state.runtime.get_bool("free_only_mode", True),
            )
        except PricingError as exc:
            raise HTTPException(400, str(exc)) from exc

    large_threshold = app_state.runtime.get_int("large_batch_warn_threshold", 50)
    stale_days = app_state.runtime.get_int("pricing_stale_days", 14)
    if large_batch_requires_ack(
        app_state.db, len(payload.jobs), large_threshold, stale_days
    ) and not payload.pricing_acknowledged:
        raise HTTPException(
            400,
            stale_warning_message(app_state.db, stale_days)
            + " Acknowledge this warning to create a large batch.",
        )

    if idempotency_key:
        reservation = app_state.db.reserve_idempotency(
            idempotency_key, "create_batch", request_hash,
        )
        if reservation["request_hash"] != request_hash:
            raise HTTPException(409, "Idempotency-Key was already used for another request")
        if reservation.get("resource_id"):
            existing = app_state.db.get_batch(int(reservation["resource_id"]))
            if existing:
                result = batch_to_dict(existing)
                result["idempotent_replay"] = True
                return result
        elif not reservation["reserved"]:
            raise HTTPException(409, "A request with this Idempotency-Key is in progress")

    try:
        batch_id = app_state.db.create_batch(
            payload.name, payload.media_type, payload.fallback_provider,
            pricing_acknowledged=payload.pricing_acknowledged,
        )
        job_rows = [j.model_dump() for j in payload.jobs]
        for i, job in enumerate(job_rows):
            job["job_index"] = i
            job["max_attempts"] = job.pop("max_attempts", 3) or app_state.runtime.get_int(
                "max_attempts", 3
            )
        app_state.db.create_jobs(batch_id, job_rows)
        batch = app_state.db.get_batch(batch_id)
        result = batch_to_dict(batch)
        if idempotency_key:
            app_state.db.complete_idempotency(
                idempotency_key, "create_batch", "batch", batch_id, result,
            )
        return result
    except Exception:
        if idempotency_key:
            app_state.db.release_idempotency(idempotency_key, "create_batch")
        raise


# ---------------------------------------------------------------------------
# batches
# ---------------------------------------------------------------------------
@router.get("/batches")
async def list_batches(
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    rows = app_state.db.list_batches(limit=limit, offset=offset)
    return {
        "total": app_state.db.count_batches(),
        "batches": [batch_to_dict(r) for r in rows],
    }


@router.get("/batches/{batch_id}")
async def get_batch(batch_id: int):
    batch = app_state.db.get_batch(batch_id)
    if not batch:
        raise HTTPException(404, "batch not found")
    return batch_to_dict(batch)


@router.get("/batches/{batch_id}/jobs")
async def list_jobs(
    batch_id: int,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    status: str | None = Query(None),
):
    batch = app_state.db.get_batch(batch_id)
    if not batch:
        raise HTTPException(404, "batch not found")
    if status and status not in ("pending", "queued_remote", "processing",
                                 "polling", "completed", "failed", "cancelled"):
        raise HTTPException(400, "invalid status filter")
    rows = app_state.db.list_jobs(batch_id, limit=limit, offset=offset, status=status)
    return {
        "batch": batch_to_dict(batch),
        "total": app_state.db.count_jobs(batch_id),
        "jobs": [job_to_dict(r) for r in rows],
        "counts": {
            s: app_state.db.count_jobs_by_status(batch_id, s)
            for s in ("pending", "queued_remote", "processing", "polling",
                      "completed", "failed", "cancelled")
        },
    }


@router.post("/batches/{batch_id}/pause")
async def pause_batch(batch_id: int):
    _require_batch(batch_id)
    app_state.queue.pause_batch(batch_id)
    return {"ok": True}


@router.post("/batches/{batch_id}/resume")
async def resume_batch(batch_id: int):
    _require_batch(batch_id)
    app_state.queue.resume_batch(batch_id)
    return {"ok": True}


@router.post("/batches/{batch_id}/cancel")
async def cancel_batch(batch_id: int):
    _require_batch(batch_id)
    app_state.queue.cancel_batch(batch_id)
    return {"ok": True}


@router.post("/batches/{batch_id}/retry-failed")
async def retry_failed(batch_id: int):
    _require_batch(batch_id)
    n = app_state.queue.retry_failed_batch(batch_id)
    return {"ok": True, "requeued": n}


@router.post("/batches/{batch_id}/duplicate")
async def duplicate_batch(batch_id: int):
    _require_batch(batch_id)
    new_id = app_state.db.duplicate_batch(batch_id)
    return {"ok": True, "new_batch_id": new_id}


@router.get("/batches/{batch_id}/manifest")
async def export_manifest(batch_id: int):
    _require_batch(batch_id)
    _, json_path = write_manifest(
        app_state.db, batch_id, out_root=app_state.runtime.output_dir_path()
    )
    return FileResponse(
        json_path, media_type="application/json",
        filename=f"batch_{batch_id}_manifest.json",
    )


@router.get("/batches/{batch_id}/manifest.csv")
async def export_manifest_csv(batch_id: int):
    _require_batch(batch_id)
    csv_path, _ = write_manifest(
        app_state.db, batch_id, out_root=app_state.runtime.output_dir_path()
    )
    return FileResponse(
        csv_path, media_type="text/csv",
        filename=f"batch_{batch_id}_manifest.csv",
    )


@router.get("/batches/{batch_id}/zip")
async def export_zip(batch_id: int):
    _require_batch(batch_id)
    out_root = app_state.runtime.output_dir_path()
    completed = {
        Path(r["local_output_path"]).name
        for r in app_state.db.list_jobs(batch_id, limit=100000)
        if r["status"] == "completed" and r["local_output_path"]
    }
    archive_dir = TemporaryDirectory(prefix="freebatch-zip-")
    try:
        zip_path = create_batch_zip(
            batch_id,
            include_failed=app_state.runtime.get_bool("zip_include_failed", False),
            include_metadata=app_state.runtime.get_bool("zip_include_metadata", True),
            out_root=out_root,
            completed_files=completed,
            temp_dir=Path(archive_dir.name),
        )
    except FileNotFoundError as exc:
        archive_dir.cleanup()
        raise HTTPException(404, str(exc)) from exc
    except Exception:
        archive_dir.cleanup()
        raise
    return FileResponse(
        zip_path, media_type="application/zip",
        filename=f"batch_{batch_id}.zip",
        background=BackgroundTask(archive_dir.cleanup),
    )


def _require_batch(batch_id: int):
    if not app_state.db.get_batch(batch_id):
        raise HTTPException(404, "batch not found")


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: int):
    job = app_state.db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    app_state.queue.retry_job(job_id)
    return {"ok": True}


@router.get("/jobs/{job_id}/file")
async def job_file(job_id: int):
    job = app_state.db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    if not job["local_output_path"]:
        raise HTTPException(404, "job has no local output")
    path = _resolve_output(job["local_output_path"])
    if not path.is_file():
        raise HTTPException(404, "output file missing")
    mime = "video/mp4" if path.suffix.lower() == ".mp4" else "image/png"
    if path.suffix.lower() in (".jpg", ".jpeg"):
        mime = "image/jpeg"
    if path.suffix.lower() == ".webp":
        mime = "image/webp"
    return FileResponse(path, media_type=mime, filename=path.name)


def _resolve_output(relative_or_absolute: str) -> Path:
    root = app_state.runtime.output_dir_path().resolve()
    candidate = Path(relative_or_absolute)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(400, "output path outside output directory")
    return resolved


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: int, limit: int = Query(100, le=500)):
    rows = app_state.db.events_for_job(job_id, limit=limit)
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# providers
# ---------------------------------------------------------------------------
@router.get("/providers")
async def list_providers():
    meta_rows = app_state.db.provider_metadata()
    out = []
    for name, provider in app_state.providers.items():
        metas = [dict(m) for m in meta_rows if m["provider"] == name]
        info = {
            "name": name,
            "display_name": provider.display_name,
            "media_types": list(provider.media_types),
            "enabled": _provider_enabled(name, metas),
            "configured": provider.is_configured(),
            "capabilities": json_safe(provider.capabilities()),
            "pricing": metas,
            "secrets": {
                "agn_configured": _masked_status(name),
            },
        }
        cached = app_state.health_cache.get(name)
        if cached:
            info["health"] = cached[1].to_dict()
        out.append(info)
    return {
        "free_only_mode": app_state.runtime.get_bool("free_only_mode", True),
        "stale_days": app_state.runtime.get_int("pricing_stale_days", 14),
        "pricing_warning": stale_warning_message(
            app_state.db, app_state.runtime.get_int("pricing_stale_days", 14)
        ),
        "providers": out,
    }


def _provider_enabled(name: str, metas: list[dict]) -> bool:
    if name in ("wangp", "comfyui"):
        return False
    return bool(metas and metas[0].get("enabled"))


def _masked_status(name: str) -> str:
    if name == "ai_horde":
        key = get_horde_api_key()
        if not key or key == "0000000000":
            return "anonymous mode"
        return f"Configured: {mask_secret(key)}"
    if name == "cloudflare_image":
        account_id = get_cloudflare_account_id()
        token = get_cloudflare_api_token()
        if account_id and token:
            return f"Configured: {mask_secret(token)}"
        if account_id or token:
            return "incomplete (set both CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN)"
        return "(not configured)"
    if name in ("pollinations_image", "pollinations_video"):
        key = get_pollinations_api_key()
        return f"Configured: {mask_secret(key)}" if key else "(not configured)"
    if name in ("nvidia_image", "nvidia_video"):
        key = get_nvidia_api_key()
        return f"Configured: {mask_secret(key)}" if key else "(not configured)"
    key = get_agnes_api_key()
    if not key:
        return "(not configured)"
    return f"Configured: {mask_secret(key)}"


@router.post("/providers/{name}/health")
async def provider_health(name: str):
    provider = app_state.providers.get(name)
    if not provider:
        raise HTTPException(404, "unknown provider")
    health = await provider.healthcheck()
    import time

    app_state.health_cache[name] = (time.time(), health)
    return health.to_dict()


@router.post("/providers/{name}/verify")
async def provider_verify(name: str):
    provider = app_state.providers.get(name)
    if not provider:
        raise HTTPException(404, "unknown provider")
    if name in ("wangp", "comfyui"):
        raise HTTPException(400, "future provider not configured")
    free_only = app_state.runtime.get_bool("free_only_mode", True)
    try:
        check_free_only(app_state.db, name, None, free_only)
    except PricingError as exc:
        raise HTTPException(400, str(exc)) from exc

    verify = getattr(provider, "verify", None)
    if not verify:
        raise HTTPException(400, "no verification available for this provider")
    health = await verify()
    import time

    app_state.health_cache[name] = (time.time(), health)
    if health.authenticated is True:
        for meta in app_state.db.provider_metadata():
            if meta["provider"] == name:
                app_state.db.touch_provider_verified(name, meta["model"])
    return health.to_dict()


@router.get("/providers/{name}/models")
async def provider_models(name: str):
    provider = app_state.providers.get(name)
    if not provider:
        raise HTTPException(404, "unknown provider")
    fetch = getattr(provider, "active_models", None)
    if not fetch:
        raise HTTPException(400, "provider has no dynamic model list")
    try:
        models = await fetch(force=True)
    except Exception as exc:
        raise HTTPException(502, f"could not fetch models: {exc}") from exc
    return {
        "models": [
            {
                "name": m.get("name") or m.get("id"),
                "workers": m.get("count", 0),
                "queued": m.get("queued", 0),
                "eta": m.get("eta"),
            }
            for m in models
        ]
    }


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------
SETTINGS_KEYS = {
    "output_dir", "poll_interval_seconds", "max_attempts",
    "request_timeout_seconds", "download_timeout_seconds",
    "max_download_size_mb", "max_reference_size_mb", "pricing_stale_days",
    "large_batch_warn_threshold", "free_only_mode", "horde_anonymous",
    "horde_steps", "horde_max_dimension", "zip_include_failed",
    "zip_include_metadata", "log_level", "rate_limits",
}


@router.get("/settings")
async def get_settings_api():
    data = app_state.runtime.public_dict()
    data["secret_status"] = {
        "AGNES_API_KEY": _masked_status("agnes_image"),
        "CLOUDFLARE_ACCOUNT_ID": (
            f"Configured: {mask_secret(get_cloudflare_account_id())}"
            if get_cloudflare_account_id() else "(not configured)"
        ),
        "CLOUDFLARE_API_TOKEN": (
            f"Configured: {mask_secret(get_cloudflare_api_token())}"
            if get_cloudflare_api_token() else "(not configured)"
        ),
        "POLLINATIONS_API_KEY": _masked_status("pollinations_image"),
        "NVIDIA_API_KEY": _masked_status("nvidia_image"),
        "AI_HORDE_API_KEY": _masked_status("ai_horde"),
        "GOOGLE_API_KEY": (
            "Configured" if app_state.google_ai.configured else "(not configured)"
        ),
    }
    return data


@router.put("/settings")
async def update_settings(payload: SettingsUpdate):
    invalid = [k for k in payload.values if k not in SETTINGS_KEYS]
    if invalid:
        raise HTTPException(400, f"unknown settings keys: {invalid}")
    for key, value in payload.values.items():
        if key == "output_dir":
            value = str(value).strip().rstrip("/\\") or "data/outputs"
        if key == "free_only_mode":
            value = str(value).strip().lower() in ("1", "true", "yes", "on")
    app_state.runtime.set_many(payload.values)
    app_state.reload_rate_limits()
    if "log_level" in payload.values:
        import logging

        logging.getLogger("freebatch").setLevel(
            getattr(logging, str(payload.values["log_level"]).upper(), logging.INFO)
        )
    return app_state.runtime.public_dict()


# ---------------------------------------------------------------------------
# logs
# ---------------------------------------------------------------------------
@router.get("/logs")
async def get_logs(limit: int = Query(300, ge=1, le=2000)):
    log_path = app_state.runtime.settings.logs_dir_path() / "app.log"
    if not log_path.exists():
        return {"lines": []}
    with open(log_path, encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    lines = [line.rstrip("\n") for line in lines[-limit:]]
    return {"lines": lines}


# ---------------------------------------------------------------------------
# private reference upload (for image-to-video / keyframes)
# ---------------------------------------------------------------------------
@router.post("/upload-image")
async def upload_image(file: UploadFile = File(...)):  # noqa: B008
    from app.downloader import sniff_mime

    max_bytes = app_state.settings.max_upload_size_mb * 1024 * 1024
    data = await _read_upload_limited(file, max_bytes)
    if not data:
        raise HTTPException(400, "empty file")
    mime = sniff_mime(data[:1024])
    allowed = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp"}
    if mime not in allowed:
        raise HTTPException(400, "only jpg, png, webp, gif, and bmp images are allowed")
    try:
        stored = await asyncio.to_thread(app_state.reference_storage.upload, data, mime)
    except ReferenceStorageError as exc:
        status = 503 if not app_state.reference_storage.configured else 502
        raise HTTPException(status, str(exc)) from exc
    return {
        "ok": True,
        "url": stored.url,
        "filename": file.filename or "reference-image",
        "size": len(data),
        "expires_in_seconds": stored.expires_in_seconds,
    }


# ---------------------------------------------------------------------------
# reference URL validation helper (used by the UI for image-to-video)
# ---------------------------------------------------------------------------
@router.post("/validate-url")
async def validate_url(request: Request):
    body = await request.json()
    url = (body.get("url") or "").strip()
    try:
        normalized = validate_remote_url(url)
        return {"ok": True, "url": normalized}
    except Exception as exc:
        return {"ok": False, "detail": str(exc)}
