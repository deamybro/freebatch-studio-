"""Application services for production projects.

The web API and MCP adapter both call this module so production state
transitions have one implementation and one set of safety checks.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from app.constants import (
    DURATION_PRESETS,
    MAX_SCENE_CHARACTERS,
    PROVIDER_AGNES_IMAGE,
    PROVIDER_AGNES_VIDEO,
    PROVIDER_AI_HORDE,
    PROVIDER_CLOUDFLARE_IMAGE,
    PROVIDER_NVIDIA_IMAGE,
    PROVIDER_NVIDIA_VIDEO,
    PROVIDER_POLLINATIONS_IMAGE,
    PROVIDER_POLLINATIONS_VIDEO,
)
from app.pricing import PricingError, check_free_only
from app.providers.agnes_image import MODEL as IMAGE_MODEL
from app.providers.base import RETRYABLE_CATEGORIES
from app.schemas import ProductionCreateRequest

IMAGE_PROVIDER_PRIORITY = (
    PROVIDER_AGNES_IMAGE,
    PROVIDER_CLOUDFLARE_IMAGE,
    PROVIDER_POLLINATIONS_IMAGE,
    PROVIDER_NVIDIA_IMAGE,
    PROVIDER_AI_HORDE,
)
VIDEO_PROVIDER_PRIORITY = (
    PROVIDER_AGNES_VIDEO,
    PROVIDER_POLLINATIONS_VIDEO,
    PROVIDER_NVIDIA_VIDEO,
)
DEFAULT_PROVIDER_MODELS: dict[str, str | None] = {
    PROVIDER_AGNES_IMAGE: IMAGE_MODEL,
    PROVIDER_CLOUDFLARE_IMAGE: "@cf/black-forest-labs/flux-1-schnell",
    PROVIDER_POLLINATIONS_IMAGE: "flux",
    PROVIDER_NVIDIA_IMAGE: "black-forest-labs/flux.2-klein-4b",
    PROVIDER_AI_HORDE: None,
    PROVIDER_AGNES_VIDEO: "agnes-video-2.5-flash",
    PROVIDER_POLLINATIONS_VIDEO: "wan",
    PROVIDER_NVIDIA_VIDEO: "nvidia/cosmos3-nano",
}


def resolve_provider_chain(
    state: AppState,
    *,
    media_type: str,
    requested: str = "auto",
    has_cast: bool = False,
) -> tuple[str, list[str], str | None]:
    """Choose a primary free provider and compatible fallback chain."""
    order = IMAGE_PROVIDER_PRIORITY if media_type == "image" else VIDEO_PROVIDER_PRIORITY
    free_only = state.runtime.get_bool("free_only_mode", True)
    r2_ready = bool(getattr(state.reference_storage, "configured", False))

    def _supports_cast(name: str) -> bool:
        if not has_cast:
            return True
        if media_type == "image":
            if name in (PROVIDER_AGNES_IMAGE, PROVIDER_CLOUDFLARE_IMAGE):
                return True
            if name == PROVIDER_POLLINATIONS_IMAGE:
                return r2_ready
            return False
        if name == PROVIDER_NVIDIA_VIDEO:
            return True
        return r2_ready

    def _is_usable(name: str) -> bool:
        provider = state.providers.get(name)
        if not provider or not provider.is_configured():
            return False
        if not _supports_cast(name):
            return False
        try:
            check_free_only(state.db, name, None, free_only)
            return True
        except PricingError:
            return False

    if requested and requested != "auto":
        if requested not in order:
            raise ProductionServiceError(
                422, f"{requested!r} is not a valid {media_type} provider",
            )
        primary = requested
        fallbacks = [name for name in order if name != primary and _is_usable(name)]
        return primary, fallbacks, DEFAULT_PROVIDER_MODELS.get(primary)

    usable = [
        name for name in order
        if _is_usable(name) and not (media_type == "video" and name == PROVIDER_NVIDIA_VIDEO)
    ]
    # Keep AI Horde at the end unless no API-key image provider is configured.
    if usable:
        primary = usable[0]
        fallbacks = usable[1:]
        return primary, fallbacks, DEFAULT_PROVIDER_MODELS.get(primary)

    default_primary = order[0]
    return default_primary, [], DEFAULT_PROVIDER_MODELS.get(default_primary)

if TYPE_CHECKING:
    from app.app_state import AppState


class ProductionServiceError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def production_to_dict(row: dict) -> dict:
    return {
        "id": row["id"], "title": row["title"], "brief": row["brief"],
        "status": row["status"], "aspect_ratio": row["aspect_ratio"],
        "resolution": row["resolution"], "fps": row["fps"],
        "language": row["language"], "voice": row["voice"],
        "target_duration_seconds": row["target_duration_seconds"],
        "generation_batch_id": row["generation_batch_id"],
        "final_output_path": row["final_output_path"],
        "background_music_path": row.get("background_music_path"),
        "background_music_volume": row.get("background_music_volume", 0.14),
        "auto_run": bool(row.get("auto_run", 0)),
        "visuals_mode": row.get("visuals_mode", "motion"),
        "media_provider": row.get("media_provider", "auto"),
        "series_id": row.get("series_id"),
        "style_preset": row.get("style_preset", "auto"),
        "framing_mode": row.get("framing_mode", "auto"),
        "captions_enabled": bool(row.get("captions_enabled", 1)),
        "sfx_enabled": bool(row.get("sfx_enabled", 1)),
        "multi_voice_enabled": bool(row.get("multi_voice_enabled", 1)),
        "caption_style": row.get("caption_style", "cinematic"),
        "music_style": row.get("music_style", "auto"),
        "render_engine": row.get("render_engine", "media"),
        "explainer_spec": row.get("explainer_spec"),
        "fact_check": _parse_fact_check(row.get("fact_check_json")),
        "voice_direction": row.get("voice_direction", ""),
        "error_message": row["error_message"], "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        **({"scene_count": row["scene_count"]} if "scene_count" in row else {}),
        **(
            {"planned_duration_seconds": row["planned_duration_seconds"]}
            if "planned_duration_seconds" in row else {}
        ),
    }


def _parse_fact_check(raw: str | None) -> dict | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def production_detail(state: AppState, production_id: int) -> dict:
    production = state.db.sync_production_generation(production_id)
    if not production:
        raise ProductionServiceError(404, "production not found")
    result = production_to_dict(production)
    result["script"] = state.db.production_script(production_id)
    result["scenes"] = state.db.production_scenes(production_id)
    result["characters"] = character_cast(state, [
        ref_id for scene in result["scenes"] for ref_id in scene["character_reference_ids"]
    ])
    result["events"] = state.db.production_events(production_id, limit=50)
    result["tasks"] = state.db.production_tasks(production_id)
    result["capabilities"] = state.media.status().to_dict()
    result["can_use_image_fallback"] = bool(_image_fallback_targets(production, result["scenes"]))
    return result


def create_production(state: AppState, payload: ProductionCreateRequest) -> dict:
    if (payload.voice or "").startswith("kokoro:") and payload.voice[7:] not in state.media.kokoro_voices:
        raise ProductionServiceError(422, "Choose an installed Kokoro voice.")
    library = production_cast_library(state, payload.series_id)
    scenes = []
    for scene in payload.scenes:
        cast = resolve_character_cast(library, scene.character_reference_ids, scene.visual_prompt)
        scenes.append({
            **scene.model_dump(),
            "character_reference_ids": [character["id"] for character in cast],
        })
    duration = payload.target_duration_seconds or sum(
        scene.duration_seconds for scene in payload.scenes
    )
    production_id = state.db.create_production(
        payload.title, payload.brief, payload.aspect_ratio, payload.resolution,
        payload.fps, payload.language, payload.voice, duration, payload.script,
        scenes,
        visuals_mode=payload.visuals_mode,
        series_id=payload.series_id,
        pace_to_narration=payload.pace_to_narration,
        style_preset=payload.style_preset,
        framing_mode=payload.framing_mode,
        captions_enabled=payload.captions_enabled,
        media_provider=payload.media_provider,
        sfx_enabled=payload.sfx_enabled,
        multi_voice_enabled=payload.multi_voice_enabled,
        caption_style=payload.caption_style,
        music_style=payload.music_style,
        render_engine=payload.render_engine,
        explainer_spec=payload.explainer_spec,
    )
    return production_detail(state, production_id)


def list_productions(state: AppState, *, offset: int = 0, limit: int = 100) -> dict:
    rows = state.db.list_productions(limit=limit, offset=offset)
    root = state.settings.production_output_dir_path()
    productions = []
    for row in rows:
        item = production_to_dict(row)
        if (root / str(row["id"]) / "assets" / "thumbnail.jpg").is_file():
            item["thumbnail_url"] = f"/api/productions/{row['id']}/thumbnail"
        productions.append(item)
    return {
        "total": state.db.count_productions(),
        "productions": productions,
    }


def approve_script(state: AppState, production_id: int) -> dict:
    try:
        state.db.approve_production_script(production_id)
    except ValueError as exc:
        status = 404 if "not found" in str(exc) else 409
        raise ProductionServiceError(status, str(exc)) from exc
    return production_detail(state, production_id)


def _video_duration_settings(seconds: float) -> tuple[str, int]:
    label = min(
        DURATION_PRESETS,
        key=lambda item: abs(float(item.rstrip("s")) - seconds),
    )
    return label, DURATION_PRESETS[label]


def character_cast(state: AppState, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    library = {character["id"]: character for character in state.db.list_character_references()}
    if not set(ids).issubset(library):
        raise ProductionServiceError(422, "a selected character reference could not be found")
    return [library[reference_id] for reference_id in dict.fromkeys(ids)]


def production_cast_library(state: AppState, series_id: int | None) -> list[dict]:
    if series_id is None:
        return state.db.list_character_references()
    series = state.db.get_series(series_id)
    if not series:
        raise ProductionServiceError(404, "Series not found.")
    return character_cast(state, series["character_ids"])


def resolve_character_cast(library: list[dict], ids: list[int], text: str) -> list[dict]:
    by_id = {character["id"]: character for character in library}
    if not set(ids).issubset(by_id):
        raise ProductionServiceError(422, "a selected character reference could not be found")
    by_name = {character["name"].casefold(): character["id"] for character in library}
    if by_name and text:
        names = "|".join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
        normalized = " ".join(text.casefold().split())
        ids = ids + [by_name[match.group()] for match in re.finditer(rf"(?<!\w)(?:{names})(?!\w)", normalized)]
    unique = list(dict.fromkeys(ids))
    if len(unique) > MAX_SCENE_CHARACTERS:
        raise ProductionServiceError(422, "choose or name at most five saved characters")
    return [by_id[reference_id] for reference_id in unique]


def anchored_prompt(prompt: str, cast: list[dict], *, motion: bool = False) -> str:
    if not cast:
        return prompt
    matches = []
    for index, character in enumerate(cast, start=1):
        label = f"<Picture {index}>" if motion else f"Reference image {index}"
        details = f" ({character['appearance']})" if character["appearance"] else ""
        matches.append(f"- {label} depicts {character['name']}{details}.")
    return (
        prompt + "\n\nCharacter identity references:\n" + "\n".join(matches)
        + "\nUse each portrait for the named character only. Keep face, body type, signature "
        "features and wardrobe consistent. Follow the shot direction for action, framing, "
        "lighting and setting. If a wardrobe change is specified, preserve the character's identity."
    )


def character_image_type(cast: list[dict]) -> str:
    if len(cast) > 1:
        return "multi_image"
    return "image_to_image" if cast else "text_to_image"


def _image_jobs(
    state: AppState, scenes: list[dict], ratio: str, resolution: str = "1080p",
    *, primary: str = PROVIDER_AGNES_IMAGE, fallbacks: list[str] | None = None,
    model: str | None = IMAGE_MODEL,
) -> list[dict]:
    size = "2K" if resolution == "1080p" else "1K"
    chain = list(fallbacks or [])
    fallback_first = chain[0] if chain else None
    fallback_rest = chain[1:]
    jobs = []
    for index, scene in enumerate(scenes):
        cast = character_cast(state, scene["character_reference_ids"])
        requested: dict = {
            "size": size, "ratio": ratio, "output_format": "url",
            **({"character_reference_ids": [character["id"] for character in cast]} if cast else {}),
            **({"_fallback_chain": fallback_rest} if fallback_rest else {}),
        }
        jobs.append({
            "job_index": index,
            "type": character_image_type(cast),
            "prompt": anchored_prompt(scene["visual_prompt"], cast),
            "negative_prompt": scene["negative_prompt"],
            "provider": primary,
            "model": model,
            "fallback_provider": fallback_first,
            "max_attempts": max(4, state.runtime.get_int("max_attempts", 3)),
            "requested_settings": requested,
        })
    return jobs


def _motion_jobs(
    state: AppState, scenes: list[dict], production: dict,
    *, primary: str = PROVIDER_AGNES_VIDEO, fallbacks: list[str] | None = None,
    model: str | None = "agnes-video-2.5-flash",
) -> list[dict]:
    chain = list(fallbacks or [])
    fallback_first = chain[0] if chain else None
    fallback_rest = chain[1:]
    jobs = []
    for index, scene in enumerate(scenes):
        cast = character_cast(state, scene["character_reference_ids"])
        duration, seconds = _video_duration_settings(float(scene["duration_seconds"]))
        requested: dict = {
            "duration": duration, "seconds": seconds,
            "fps": production["fps"], "ratio": production["aspect_ratio"],
            "tier": "720p",
            **({"character_reference_ids": [character["id"] for character in cast]} if cast else {}),
            **({"_fallback_chain": fallback_rest} if fallback_rest else {}),
        }
        jobs.append({
            "job_index": index,
            "type": "text_to_video",
            "prompt": anchored_prompt(scene["visual_prompt"], cast, motion=True),
            "negative_prompt": scene["negative_prompt"],
            "provider": primary,
            "model": model,
            "fallback_provider": fallback_first,
            "max_attempts": max(6, state.runtime.get_int("max_attempts", 3)),
            "requested_settings": requested,
        })
    return jobs


def start_generation(state: AppState, production_id: int) -> dict:
    production = state.db.get_production(production_id)
    if not production:
        raise ProductionServiceError(404, "production not found")
    if production["status"] != "draft":
        if production.get("generation_batch_id"):
            return production_detail(state, production_id)
        raise ProductionServiceError(409, "production is not ready to start")
    script = state.db.production_script(production_id)
    if not script or script["status"] != "approved":
        raise ProductionServiceError(409, "approve the script before starting generation")
    if production.get("render_engine") == "explainer":
        state.db.mark_production_ready_to_assemble(production_id)
        return production_detail(state, production_id)
    use_stills = production["visuals_mode"] == "stills"
    scenes = state.db.production_scenes(production_id)
    has_cast = any(scene["character_reference_ids"] for scene in scenes)
    requested_provider = production.get("media_provider") or "auto"
    primary, fallbacks, model = resolve_provider_chain(
        state,
        media_type="image" if use_stills else "video",
        requested=requested_provider,
        has_cast=has_cast,
    )
    try:
        check_free_only(
            state.db, primary, model,
            state.runtime.get_bool("free_only_mode", True),
        )
    except PricingError as exc:
        raise ProductionServiceError(400, str(exc)) from exc

    if not use_stills and has_cast and primary != PROVIDER_NVIDIA_VIDEO and not state.reference_storage.configured:
        raise ProductionServiceError(
            409, "Motion character references require private R2 storage. "
            "Choose narrated still images to use saved portraits without R2.",
        )
    jobs = (
        _image_jobs(
            state, scenes, production["aspect_ratio"], production["resolution"],
            primary=primary, fallbacks=fallbacks, model=model,
        )
        if use_stills
        else _motion_jobs(
            state, scenes, production,
            primary=primary, fallbacks=fallbacks, model=model,
        )
    )
    batch_id = state.db.create_batch(
        f"Production #{production_id}: {production['title']}",
        "image" if use_stills else "video",
        fallbacks[0] if fallbacks else None,
        pricing_acknowledged=True, paused=True,
    )
    state.db.create_jobs(batch_id, jobs)
    job_ids = [row["id"] for row in state.db.list_jobs(batch_id, limit=10000)]
    try:
        state.db.start_production_generation(production_id, batch_id, job_ids)
    except ValueError as exc:
        state.db.update_batch_status(batch_id, "cancelled")
        raise ProductionServiceError(409, str(exc)) from exc
    return production_detail(state, production_id)


def _image_fallback_targets(production: dict, scenes: list[dict]) -> list[dict]:
    if production["status"] != "needs_attention" or production["visuals_mode"] != "motion":
        return []
    if any(scene["status"] not in ("failed", "completed") for scene in scenes):
        return []
    failed = [scene for scene in scenes if scene["status"] == "failed"]
    if any(
        scene["generation_provider"] not in VIDEO_PROVIDER_PRIORITY
        or scene["generation_error_type"] not in RETRYABLE_CATEGORIES | {"download"}
        for scene in failed
    ):
        return []
    return failed


def fallback_generation_to_images(state: AppState, production_id: int) -> dict:
    """Replace technically failed motion scenes with narrated still images."""
    production = state.db.sync_production_generation(production_id)
    if not production:
        raise ProductionServiceError(404, "production not found")
    targets = _image_fallback_targets(production, state.db.production_scenes(production_id))
    if not targets:
        raise ProductionServiceError(
            409, "The still-image fallback is available once a motion batch finishes with technical failures.",
        )
    has_cast = any(scene["character_reference_ids"] for scene in targets)
    primary, fallbacks, model = resolve_provider_chain(
        state, media_type="image", requested="auto", has_cast=has_cast,
    )
    try:
        check_free_only(
            state.db, primary, model,
            state.runtime.get_bool("free_only_mode", True),
        )
    except PricingError as exc:
        raise ProductionServiceError(400, str(exc)) from exc

    batch_id = state.db.create_batch(
        f"Production #{production_id} image fallback: {production['title']}",
        "image", fallbacks[0] if fallbacks else None, pricing_acknowledged=True, paused=True,
    )
    jobs = _image_jobs(
        state, targets, production["aspect_ratio"], production["resolution"],
        primary=primary, fallbacks=fallbacks, model=model,
    )
    state.db.create_jobs(batch_id, jobs)
    job_ids = [row["id"] for row in state.db.list_jobs(batch_id, limit=10000)]
    try:
        state.db.replace_failed_scene_generation(
            production_id, batch_id,
            [scene["id"] for scene in targets], job_ids,
        )
    except ValueError as exc:
        state.db.update_batch_status(batch_id, "cancelled")
        raise ProductionServiceError(409, str(exc)) from exc
    return production_detail(state, production_id)


def queue_assembly(state: AppState, production_id: int) -> dict:
    production = state.db.sync_production_generation(production_id)
    if not production:
        raise ProductionServiceError(404, "production not found")
    if production["status"] == "completed":
        return production_detail(state, production_id)
    if production["status"] not in (
        "ready_to_assemble", "narrating", "assembling", "needs_attention",
    ):
        raise ProductionServiceError(
            409, "all scene generation must complete before assembly",
        )
    status = state.media.status()
    if not status.editing_ready:
        raise ProductionServiceError(
            409, "FFmpeg and ffprobe must be installed before assembly",
        )
    scenes = state.db.production_scenes(production_id)
    needs_voice = any(
        (scene.get("narration") or "").strip()
        and not scene.get("narration_audio_path")
        for scene in scenes
    )
    if needs_voice and not status.narration_ready:
        raise ProductionServiceError(
            409, "Piper and a voice model must be configured for narration",
        )
    try:
        state.db.enqueue_production_pipeline(production_id, retry_failed=True)
    except ValueError as exc:
        raise ProductionServiceError(409, str(exc)) from exc
    return production_detail(state, production_id)
