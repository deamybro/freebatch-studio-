"""Project-level series, voice, and thumbnail workspaces."""

from __future__ import annotations

import asyncio
import json
import math
import uuid
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Path as PathParameter, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from PIL import Image
from pydantic import BaseModel, Field, StringConstraints

from app.config import BASE_DIR
from app.main import TEMPLATES, app_state
from app.media_toolchain import MediaToolError
from app.routes.api import _audio_type, _read_upload_limited, _service_result
from app.routes.pages import _ctx
from app.schemas import CharacterReferenceId
from app.production_service import character_cast

router = APIRouter()
LocalId = Annotated[int, PathParameter(ge=1, le=2**63 - 1)]
_VOICE_EDITABLE = {"draft", "generating", "ready_to_assemble"}
_VOICE_WORK = asyncio.Semaphore(1)
_THUMBNAIL_SIZES = {(1280, 720), (720, 1280)}
_FILLER_WORDS = {"ah", "eh", "er", "uh", "um", "umm", "uhm"}


class SeriesCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""


class SeriesCast(BaseModel):
    character_ids: list[CharacterReferenceId] = Field(max_length=50)


class SeriesAssignment(BaseModel):
    series_id: CharacterReferenceId | None = None


class VoiceDirection(BaseModel):
    direction: Annotated[str, StringConstraints(strip_whitespace=True, max_length=400)] = ""
    voice: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None


def _validate_voice(voice: str | None) -> None:
    if voice and (not voice.startswith("kokoro:") or voice[7:] not in app_state.media.kokoro_voices):
        raise HTTPException(422, "Choose an installed Kokoro voice.")


def _production(production_id: int) -> dict:
    project = app_state.db.get_production(production_id)
    if not project:
        raise HTTPException(404, "Production not found.")
    return project


def _series(series_id: int) -> dict:
    series = app_state.db.get_series(series_id)
    if not series:
        raise HTTPException(404, "Series not found.")
    return series


def _scene(production_id: int, scene_id: int) -> dict:
    scene = app_state.db._query_one(
        "SELECT * FROM production_scenes WHERE production_id=? AND id=?", (production_id, scene_id),
    )
    if not scene:
        raise HTTPException(404, "Scene not found.")
    return scene


def _project_assets(production_id: int) -> tuple[Path, Path]:
    root = app_state.settings.production_output_dir_path().resolve()
    directory = (root / str(production_id) / "assets").resolve()
    if not directory.is_relative_to(root):
        raise HTTPException(400, "Invalid asset location.")
    return root, directory


def _private_path(root: Path, relative: str | None) -> Path:
    path = (root / (relative or "")).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "Media is unavailable.")
    return path


def _whisper_paths() -> tuple[Path, Path] | None:
    executable = Path(app_state.settings.whisper_path or BASE_DIR / "data/narration-whisper-cli/Release/whisper-cli.exe")
    model = Path(app_state.settings.whisper_model_path or BASE_DIR / "data/ggml-tiny.en-q5_1.bin")
    return (executable.resolve(), model.resolve()) if executable.is_file() and model.is_file() else None


@router.get("/series", response_class=HTMLResponse)
async def series_index(request: Request):
    return TEMPLATES.TemplateResponse(
        request, "series.html", _ctx(request, series_list=app_state.db.list_series()),
    )


@router.get("/series/{series_id}", response_class=HTMLResponse)
async def series_detail(request: Request, series_id: LocalId):
    series = _series(series_id)
    episodes = app_state.db.list_productions(limit=500, series_id=series_id)
    cast = _service_result(character_cast, app_state, series["character_ids"])
    return TEMPLATES.TemplateResponse(request, "series.html", _ctx(
        request, series=series, episodes=episodes, cast=cast,
        library=app_state.db.list_character_references(), productions=app_state.db.list_productions(limit=500),
    ))


@router.post("/api/series", status_code=201)
async def create_series(payload: SeriesCreate):
    try:
        series_id = app_state.db.create_series(payload.name, payload.description)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _series(series_id)


@router.put("/api/series/{series_id}/cast")
async def update_series_cast(series_id: LocalId, payload: SeriesCast):
    _series(series_id)
    cast = _service_result(character_cast, app_state, payload.character_ids)
    app_state.db.set_series_cast(series_id, [character["id"] for character in cast])
    return {"ok": True}


@router.put("/api/productions/{production_id}/series")
async def assign_series(production_id: LocalId, payload: SeriesAssignment):
    _production(production_id)
    if payload.series_id is not None:
        _series(payload.series_id)
    app_state.db.set_production_series(production_id, payload.series_id)
    return {"series_id": payload.series_id}


@router.get("/productions/{production_id}/voice", response_class=HTMLResponse)
@router.get("/productions/{production_id}/thumbnail", response_class=HTMLResponse)
async def production_workspace(request: Request, production_id: LocalId):
    project = _production(production_id)
    section = request.url.path.rsplit("/", 1)[-1]
    _, assets = _project_assets(production_id)
    scenes = app_state.db.production_scenes(production_id)
    voice_scenes = [{
        "id": row["id"], "narration": row["narration"],
        "narration_audio_path": bool(row["narration_audio_path"]),
        "voice_source_path": bool(row["voice_source_path"]),
    } for row in scenes]
    media_status = app_state.media.status()
    return TEMPLATES.TemplateResponse(request, f"workspace_{section}.html", _ctx(
        request, production=project, production_id=production_id, section=section,
        scenes=scenes, voice_scenes=voice_scenes,
        series=app_state.db.get_series(project["series_id"]) if project["series_id"] else None,
        can_edit_voice=project["status"] in _VOICE_EDITABLE, thumbnail_saved=(assets / "thumbnail.jpg").is_file(),
        voice_ready=media_status.narration_ready, local_voice=media_status.piper or media_status.kokoro,
        kokoro_voices=app_state.media.kokoro_voices,
        ffmpeg_ready=media_status.editing_ready,
        filler_ready=bool(_whisper_paths()),
    ))


@router.put("/api/productions/{production_id}/voice")
async def save_voice_direction(production_id: LocalId, payload: VoiceDirection):
    _production(production_id)
    _validate_voice(payload.voice)
    if not app_state.db.set_voice_direction(production_id, payload.direction, voice=payload.voice):
        raise HTTPException(409, "Voice settings lock when assembly starts.")
    return {"direction": payload.direction, "voice": _production(production_id)["voice"]}


@router.post("/api/productions/{production_id}/scenes/{scene_id}/voice-preview")
async def preview_voice(production_id: LocalId, scene_id: LocalId, payload: VoiceDirection):
    project = _production(production_id)
    voice = project["voice"] if payload.voice is None else payload.voice
    _validate_voice(payload.voice)
    sentence = (_scene(production_id, scene_id).get("narration") or "").strip()
    if not sentence:
        raise HTTPException(400, "This scene has no narration to preview.")
    if not app_state.media.status().narration_ready:
        raise HTTPException(503, "Configure narration to preview the voice.")
    if len(sentence) > 400:
        sentence = sentence[:400].rsplit(maxsplit=1)[0].rstrip(" ,;:") + "."
    if _VOICE_WORK.locked():
        raise HTTPException(409, "Another media task is processing. Try again shortly.")
    _, assets = _project_assets(production_id)
    assets.mkdir(parents=True, exist_ok=True)
    async with _VOICE_WORK:
        try:
            with TemporaryDirectory(dir=assets) as folder:
                sample = Path(folder) / "preview.wav"
                await app_state.media.synthesize_narration(sentence, sample, style=payload.direction, voice=voice)
                return Response(sample.read_bytes(), media_type="audio/wav", headers={"Cache-Control": "no-store"})
        except MediaToolError as exc:
            raise HTTPException(502, "The voice preview could not be generated.") from exc


def _parse_cuts(raw: str) -> list[tuple[float, float]]:
    try:
        values = json.loads(raw)
        if not isinstance(values, list) or len(values) > 30:
            raise ValueError
        cuts = []
        for item in values:
            if not isinstance(item, list) or len(item) != 2:
                raise ValueError
            start, end = map(float, item)
            if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= 180):
                raise ValueError
            cuts.append((start, end))
        return cuts
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(422, "Use cut ranges with a start and end in seconds, up to 180 seconds.") from exc


def _recording_suffix(data: bytes) -> str:
    audio = _audio_type(data)
    if audio:
        return audio[1]
    if data.startswith(b"\x1aE\xdf\xa3"):
        return ".webm"
    if data[4:8] == b"ftyp":
        return ".m4a"
    raise HTTPException(415, "Use WAV, MP3, M4A, WebM, FLAC, or Ogg audio.")


def _filler_suggestions(result: dict) -> list[dict]:
    suggestions = []
    for segment in result.get("transcription", []):
        for token in segment.get("tokens", []):
            word = token.get("text", "").strip().casefold().strip(".,!?:;")
            if word not in _FILLER_WORDS or token.get("p", 0) < 0.28:
                continue
            offsets = token.get("offsets", {})
            start, end = offsets.get("from", -1), offsets.get("to", -1)
            if 0 <= start < end <= 180_000 and 40 <= end - start <= 1600:
                suggestions.append({"word": word, "start": start / 1000, "end": end / 1000})
    return suggestions[:30]


@router.post("/api/productions/{production_id}/scenes/{scene_id}/filler-suggestions")
async def suggest_fillers(production_id: LocalId, scene_id: LocalId, file: UploadFile = File(...)):
    _scene(production_id, scene_id)
    pair = _whisper_paths()
    if not pair or not app_state.media.status().editing_ready:
        raise HTTPException(503, "Offline filler analysis requires FFmpeg and a configured Whisper model.")
    if _VOICE_WORK.locked():
        raise HTTPException(409, "Another media task is processing. Try again shortly.")
    async with _VOICE_WORK:
        data = await _read_upload_limited(file, 20 * 1024 * 1024)
        suffix = _recording_suffix(data)
        _, assets = _project_assets(production_id)
        assets.mkdir(parents=True, exist_ok=True)
        try:
            with TemporaryDirectory(dir=assets) as folder:
                source = Path(folder) / ("source" + suffix)
                wav = Path(folder) / "speech.wav"
                output = Path(folder) / "words"
                source.write_bytes(data)
                await app_state.media._run(
                    app_state.media.ffmpeg, "-v", "error", "-nostdin", "-y",
                    "-protocol_whitelist", "file,pipe", "-t", "180", "-i", str(source),
                    "-map", "0:a:0", "-vn", "-ar", "16000", "-ac", "1", str(wav),
                )
                await app_state.media._run(
                    str(pair[0]), "-m", str(pair[1]), "-f", str(wav), "-l", "en",
                    "-t", "2", "-ojf", "-of", str(output), "-np",
                )
                result = json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))
        except (MediaToolError, OSError, ValueError) as exc:
            raise HTTPException(422, "This recording could not be analyzed for fillers.") from exc
    return {"suggestions": _filler_suggestions(result)}


@router.get("/api/productions/{production_id}/scenes/{scene_id}/voice")
async def get_scene_voice(production_id: LocalId, scene_id: LocalId, original: bool = False):
    scene = _scene(production_id, scene_id)
    root, _ = _project_assets(production_id)
    path = _private_path(root, scene["voice_source_path"] if original else scene["narration_audio_path"])
    return FileResponse(path, media_type=None if original else "audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/api/productions/{production_id}/scenes/{scene_id}/voice")
async def save_scene_voice(
    production_id: LocalId, scene_id: LocalId, file: UploadFile = File(...),
    trim: bool = Form(True), denoise: bool = Form(True), cuts: str = Form("[]", max_length=1800),
):
    project = _production(production_id)
    _scene(production_id, scene_id)
    if project["status"] not in _VOICE_EDITABLE:
        raise HTTPException(409, "Voice takes lock when assembly starts.")
    if not app_state.media.status().editing_ready:
        raise HTTPException(503, "FFmpeg is required for voice cleanup.")
    ranges = _parse_cuts(cuts)
    if _VOICE_WORK.locked():
        raise HTTPException(409, "Another voice take is processing. Try again when it finishes.")
    async with _VOICE_WORK:
        data = await _read_upload_limited(file, 20 * 1024 * 1024)
        suffix = _recording_suffix(data)
        root, directory = _project_assets(production_id)
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"voice-{scene_id}-{uuid.uuid4().hex}"
        source, cleaned = directory / f"{stem}-source{suffix}", directory / f"{stem}.wav"
        saved = False
        try:
            source.write_bytes(data)
            await app_state.media.clean_voice_take(source, cleaned, trim=trim, denoise=denoise, cuts=ranges)
            saved = app_state.db.set_recorded_voice(
                production_id, scene_id, str(source.relative_to(root)), str(cleaned.relative_to(root)),
            )
            if not saved:
                raise HTTPException(409, "Assembly started while the take was processing.")
        except MediaToolError as exc:
            raise HTTPException(422, "Could not clean this take. Use a playable recording with audible speech, up to three minutes.") from exc
        finally:
            if not saved:
                source.unlink(missing_ok=True)
                cleaned.unlink(missing_ok=True)
    return {"url": f"/api/productions/{production_id}/scenes/{scene_id}/voice"}


@router.get("/api/productions/{production_id}/thumbnail")
async def get_thumbnail(production_id: LocalId, download: bool = False):
    _production(production_id)
    _, assets = _project_assets(production_id)
    path = _private_path(assets, "thumbnail.jpg")
    return FileResponse(path, media_type="image/jpeg", filename=f"studio-{production_id}-thumbnail.jpg",
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Cache-Control": "no-store"})


@router.post("/api/productions/{production_id}/thumbnail")
async def save_thumbnail(production_id: LocalId, file: UploadFile = File(...)):
    _production(production_id)
    data = await _read_upload_limited(file, 5 * 1024 * 1024)
    output = BytesIO()
    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.size not in _THUMBNAIL_SIZES or getattr(image, "is_animated", False):
                raise ValueError
            image.convert("RGB").save(output, format="JPEG", quality=90)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Upload a 1280×720 or 720×1280 thumbnail.") from exc
    _, assets = _project_assets(production_id)
    assets.mkdir(parents=True, exist_ok=True)
    temporary = assets / f"thumbnail-{uuid.uuid4().hex}.part"
    try:
        temporary.write_bytes(output.getvalue())
        temporary.replace(assets / "thumbnail.jpg")
    finally:
        temporary.unlink(missing_ok=True)
    return {"url": f"/api/productions/{production_id}/thumbnail"}


@router.get("/api/productions/{production_id}/thumbnail/frame")
async def thumbnail_frame(production_id: LocalId, second: float = Query(0, ge=0, le=7200)):
    project = _production(production_id)
    root, assets = _project_assets(production_id)
    source = _private_path(root, project["final_output_path"])
    if not app_state.media.status().editing_ready:
        raise HTTPException(503, "FFmpeg is required to extract a frame.")
    if _VOICE_WORK.locked():
        raise HTTPException(409, "Another media task is processing. Try again shortly.")
    async with _VOICE_WORK:
        assets.mkdir(parents=True, exist_ok=True)
        frame = assets / f"frame-{uuid.uuid4().hex}.jpg"
        try:
            await app_state.media.extract_thumbnail_frame(source, frame, second)
            return Response(frame.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        except MediaToolError as exc:
            raise HTTPException(422, "No frame could be read at that time.") from exc
        finally:
            frame.unlink(missing_ok=True)
