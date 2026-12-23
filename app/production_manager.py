"""Durable narration and assembly worker for full video productions."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.cards import extract_hud_spec, strip_hud_tags
from app.database import Database, utcnow
from app.explainer_studio import render_explainer_production
from app.fact_checker import write_sources_txt
from app.media_toolchain import (
    MediaToolchain,
    MediaToolError,
    narration_duration,
    output_dimensions,
    transition_seconds,
    trim_wav_silence,
    write_scene_subtitles,
)
from app.music import ensure_music_bed, resolve_music_style
from app.providers.base import backoff_seconds
from app.runtime import RuntimeConfig
from app.sfx import ensure_sfx_file, select_scene_sfx
from app.voices import (
    GEMINI_DEFAULT_VOICE,
    build_production_cast,
    parse_dialogue_segments,
    stitch_wav_segments,
)

logger = logging.getLogger("freebatch")


def _write_production_sources(production: dict, destination: Path) -> None:
    raw = production.get("fact_check_json")
    if not raw or not isinstance(raw, str):
        return
    try:
        report = json.loads(raw)
    except ValueError:
        return
    write_sources_txt(report, str(production.get("title") or "Production"), destination)


class ProductionManager:
    def __init__(
        self, db: Database, runtime: RuntimeConfig, media: MediaToolchain,
        production_root: Path,
    ) -> None:
        self.db = db
        self.runtime = runtime
        self.media = media
        self.production_root = production_root.resolve()
        self.production_root.mkdir(parents=True, exist_ok=True)
        self._worker_id = uuid.uuid4().hex
        self._stop = False
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._stop = False
        self._task = asyncio.get_running_loop().create_task(
            self._worker_loop(), name="freebatch-production-worker",
        )

    async def stop(self) -> None:
        self._stop = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _worker_loop(self) -> None:
        logger.info("production worker started")
        while not self._stop:
            try:
                self._advance_automatic_productions()
                lease_until = (
                    datetime.now(UTC) + timedelta(minutes=15)
                ).isoformat(timespec="seconds")
                task = self.db.claim_production_task(
                    self._worker_id, lease_until, utcnow(),
                )
                if not task:
                    await asyncio.sleep(1.5)
                    continue
                await self._process_task(task)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("production worker loop error")
                await asyncio.sleep(2)

    def _advance_automatic_productions(self) -> None:
        """Move full-auto projects into assembly when generation finishes."""
        for production in self.db.automatic_productions():
            current = self.db.sync_production_generation(production["id"])
            if not current or current["status"] != "ready_to_assemble":
                continue
            status = self.media.status()
            scenes = self.db.production_scenes(production["id"])
            needs_voice = any(
                (scene.get("narration") or "").strip() and not scene.get("narration_audio_path")
                for scene in scenes
            )
            if not status.editing_ready or (needs_voice and not status.narration_ready):
                continue
            self.db.enqueue_production_pipeline(production["id"])

    async def _process_task(self, task: dict) -> None:
        try:
            if task["task_type"] == "narrate":
                await self._narrate(task)
            elif task["task_type"] == "assemble":
                await self._assemble(task)
            else:
                raise MediaToolError(f"unknown production task {task['task_type']}")
        except Exception as exc:
            logger.exception("production task %s failed", task["id"])
            message = str(exc)
            lower = message.lower()
            transient = any(token in lower for token in (
                "quota", "429", "timed out", "timeout", "could not be reached", "unavailable",
            ))
            delay = max(5.0, backoff_seconds(int(task.get("attempts") or 1), base=5.0, cap=60.0)) if transient else 2.0
            self.db.fail_production_task(task["id"], message, retry_delay_seconds=delay)

    def _project_dir(self, production_id: int) -> Path:
        path = (self.production_root / str(production_id)).resolve()
        if not path.is_relative_to(self.production_root):
            raise MediaToolError("invalid production output path")
        path.mkdir(parents=True, exist_ok=True)
        return path

    async def _narrate(self, task: dict) -> None:
        scene = self.db._query_one(
            "SELECT * FROM production_scenes WHERE id=?", (task["scene_id"],),
        )
        if not scene:
            raise MediaToolError("production scene no longer exists")
        text = strip_hud_tags((scene.get("narration") or "").strip())
        if not text:
            self.db.complete_production_task(task["id"], None)
            return
        project_dir = self._project_dir(task["production_id"])
        destination = project_dir / "audio" / f"scene_{scene['scene_index']:04d}.wav"
        if scene.get("narration_audio_path"):
            self.db.complete_production_task(task["id"], scene["narration_audio_path"])
            return
        production = self.db.get_production(task["production_id"]) or {}
        supports_style = bool(getattr(self.media, "supports_style_options", False))
        multi_voice = bool(production.get("multi_voice_enabled", 1)) and supports_style
        selected_voice = production.get("voice") or ""
        base_style = production.get("voice_direction") or ""
        if not base_style and supports_style and production.get("render_engine") == "explainer":
            base_style = (
                "Calm, crisp, intelligent tech explainer narrator; steady natural pace "
                "with subtle intrigue"
            )
        elif not base_style and supports_style and production.get("style_preset") in {"anime_story", "panel_scroll"}:
            base_style = (
                "Expressive cinematic motion-comic storytelling with brisk pacing, "
                "clear stakes, and natural emotional contrast"
            )

        segments = parse_dialogue_segments(text) if supports_style else [(None, text)]
        if not multi_voice:
            clean_text = " ".join(line for _, line in segments if line).strip() or text
            options = {}
            if base_style:
                options["style"] = base_style
            if selected_voice.startswith("kokoro:"):
                options["voice"] = selected_voice
            await self.media.synthesize_narration(clean_text, destination, **options)
            trim_wav_silence(destination)
        elif len(segments) == 1 and segments[0][0] is None:
            options = {}
            if base_style:
                options["style"] = base_style
            if selected_voice.startswith("kokoro:"):
                options["voice"] = selected_voice
            elif production.get("render_engine") == "explainer" and supports_style:
                options["google_voice"] = "Charon"
            await self.media.synthesize_narration(segments[0][1], destination, **options)
            trim_wav_silence(destination)
        else:
            all_scenes = self.db.production_scenes(task["production_id"])
            google_client = getattr(self.media, "google_ai", None)
            default_google = getattr(google_client, "voice", GEMINI_DEFAULT_VOICE) or GEMINI_DEFAULT_VOICE
            kokoro_voices = tuple(getattr(self.media, "kokoro_voices", ()) or ())
            cast = build_production_cast(
                all_scenes,
                default_google_voice=default_google,
                selected_kokoro=selected_voice.removeprefix("kokoro:") if selected_voice.startswith("kokoro:") else None,
                available_kokoro=kokoro_voices,
            )
            use_kokoro = selected_voice.startswith("kokoro:") or (
                bool(kokoro_voices) and not bool(google_client and getattr(google_client, "configured", False))
            )
            seg_paths: list[Path] = []
            try:
                for seg_idx, (speaker, line) in enumerate(segments):
                    seg_path = project_dir / "audio" / f"scene_{scene['scene_index']:04d}_seg_{seg_idx:02d}.wav"
                    options = {}
                    if speaker and speaker in cast:
                        options["style"] = (
                            f"In-character dramatic dialogue for {speaker.title()}; "
                            "expressive, natural, urgent film read with zero flat monotony"
                        )
                        if use_kokoro and cast[speaker].get("kokoro_voice"):
                            options["voice"] = f"kokoro:{cast[speaker]['kokoro_voice']}"
                        elif not use_kokoro:
                            options["google_voice"] = str(cast[speaker]["google_voice"])
                    else:
                        if base_style:
                            options["style"] = base_style
                        if selected_voice.startswith("kokoro:"):
                            options["voice"] = selected_voice
                    if production.get("render_engine") == "explainer" and not selected_voice and supports_style:
                        options["google_voice"] = "Charon"
                    await self.media.synthesize_narration(line, seg_path, **options)
                    trim_wav_silence(seg_path)
                    seg_paths.append(seg_path)
                stitch_wav_segments(seg_paths, destination, pause_seconds=0.11)
            finally:
                for seg_path in seg_paths:
                    seg_path.unlink(missing_ok=True)
        relative = str(destination.relative_to(self.production_root))
        self.db.set_scene_narration_audio(scene["id"], relative)
        self.db.complete_production_task(task["id"], relative)

    def _safe_generation_asset(self, relative: str | None) -> Path:
        if not relative:
            raise MediaToolError("scene has no generated visual asset")
        root = self.runtime.output_dir_path().resolve()
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise MediaToolError("scene visual asset is missing or outside output storage")
        return path

    def _safe_production_asset(self, relative: str | None) -> Path | None:
        if not relative:
            return None
        path = (self.production_root / relative).resolve()
        if not path.is_relative_to(self.production_root) or not path.is_file():
            raise MediaToolError("narration asset is missing or outside production storage")
        return path

    async def _assemble(self, task: dict) -> None:
        production = self.db.get_production(task["production_id"])
        scenes = self.db.production_scenes(task["production_id"])
        if not production or not scenes:
            raise MediaToolError("production or scenes no longer exist")
        self.db.set_production_assembling(task["production_id"])
        project_dir = self._project_dir(task["production_id"])
        work_dir = project_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        width, height = output_dimensions(
            production["aspect_ratio"], production["resolution"],
        )
        if production.get("render_engine") == "explainer":
            scene_items: list[tuple[dict, float, Path | None]] = []
            timeline = []
            for scene in scenes:
                narration = self._safe_production_asset(scene["narration_audio_path"])
                dur = max(float(scene["duration_seconds"]), (narration_duration(narration) + 0.45) if narration else 2.6)
                scene_items.append((scene, dur, narration))
                timeline.append({**scene, "duration_seconds": dur, "narration_lead_in": 0.12})
            music = self._safe_production_asset(production.get("background_music_path"))
            music_volume = float(production.get("background_music_volume") or 0.13)
            if not music:
                bed_style = resolve_music_style(production.get("music_style"), "cartoon_explainer")
                if bed_style is not None:
                    music = ensure_music_bed(bed_style, work_dir / "music")
                    music_volume = 0.13 if bed_style == "explainer" else 0.11
            raw_spec = production.get("explainer_spec")
            try:
                parsed_spec = json.loads(raw_spec) if isinstance(raw_spec, str) and raw_spec.strip() else {}
            except ValueError:
                parsed_spec = {}
            final_path = project_dir / "final.mp4"
            await render_explainer_production(
                scene_items,
                parsed_spec,
                final_path,
                self.media.ffmpeg,
                work_dir,
                target_width=width,
                target_height=height,
                fps=30,
                sfx_enabled=bool(production.get("sfx_enabled", 1)),
                music_path=music,
                music_volume=music_volume,
            )
            write_scene_subtitles(timeline, project_dir / "subtitles.srt")
            _write_production_sources(production, project_dir / "sources.txt")
            await self.media.probe(final_path)
            relative = str(final_path.relative_to(self.production_root))
            self.db.complete_production_task(task["id"], relative)
            self.db.complete_production_render(task["production_id"], relative)
            logger.info("explainer production %s completed: %s", task["production_id"], relative)
            return
        prepared: list[Path] = []
        timeline = []
        fps = int(production["fps"])
        planned = [float(scene["duration_seconds"]) for scene in scenes]
        transitions = [str(scene.get("transition") or "cut") for scene in scenes]
        overlaps = [0.0] + [
            transition_seconds(planned[index - 1], planned[index], transitions[index])
            for index in range(1, len(scenes))
        ] + [0.0]
        supports_style = bool(getattr(self.media, "supports_style_options", False))
        caption_colors: dict[str, int] | None = None
        if supports_style and production.get("multi_voice_enabled", 1):
            cast = build_production_cast(scenes)
            if cast:
                caption_colors = {speaker: int(meta["color_index"]) for speaker, meta in cast.items()}
        previous_sfx: str | None = None
        sfx_cache_dir = work_dir / "sfx"
        for index, scene in enumerate(scenes):
            visual = self._safe_generation_asset(scene["visual_asset_path"])
            narration = self._safe_production_asset(scene["narration_audio_path"])
            prepared_path = work_dir / f"scene_{scene['scene_index']:04d}.mp4"
            duration = planned[index]
            options = {}
            try:
                lead_in, tail = overlaps[index:index + 2]
                still = visual.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
                if narration:
                    needed = narration_duration(narration) + lead_in + tail + 0.15
                    audio_duration = math.ceil(needed * fps) / fps
                    duration = audio_duration if still and production.get("pace_to_narration") else max(duration, audio_duration)
                    options["narration_lead_in"] = lead_in
                if transitions[index] in {"fade_in", "fade_out"}:
                    options["picture_fade"] = transitions[index]
                if supports_style:
                    if production.get("captions_enabled", 1) and (scene.get("narration") or "").strip():
                        options["caption_text"] = scene["narration"]
                        options["caption_style"] = str(production.get("caption_style") or "cinematic")
                        if caption_colors:
                            options["caption_colors"] = caption_colors
                    hud_spec = extract_hud_spec(scene.get("title"), scene.get("narration"))
                    if hud_spec is not None:
                        options["hud_spec"] = hud_spec
                    framing = production.get("framing_mode") or "auto"
                    if framing == "auto" and production.get("style_preset") == "panel_scroll":
                        framing = "framed_card"
                    options["framing_mode"] = framing
                    options["is_hook"] = index == 0
                    if production.get("sfx_enabled", 1):
                        cue = select_scene_sfx(
                            index,
                            transition=transitions[index],
                            narration=str(scene.get("narration") or ""),
                            duration=duration,
                            previous_sfx=previous_sfx,
                            style_preset=str(production.get("style_preset") or "auto"),
                            is_still=still,
                        )
                        if cue is not None:
                            options["sfx_path"] = ensure_sfx_file(cue.kind, sfx_cache_dir)
                            options["sfx_volume"] = cue.volume
                            options["sfx_offset"] = cue.offset_seconds
                            previous_sfx = cue.kind
                        else:
                            previous_sfx = None
                await self.media.prepare_scene(
                    visual, narration, prepared_path, duration, width, height, fps,
                    **options,
                )
            except MediaToolError as exc:
                raise MediaToolError(f"Scene {scene['scene_index'] + 1}: {exc}") from exc
            prepared.append(prepared_path)
            timeline.append({
                **scene, "duration_seconds": duration,
                "narration_lead_in": options.get("narration_lead_in", 0.0),
            })
        music = self._safe_production_asset(production.get("background_music_path"))
        music_volume = float(production.get("background_music_volume") or 0.14)
        if not music and supports_style:
            bed_style = resolve_music_style(
                production.get("music_style"), production.get("style_preset"),
            )
            if bed_style is not None:
                music = ensure_music_bed(bed_style, work_dir / "music")
                music_volume = 0.09 if bed_style == "explainer" else 0.11
        final_path = project_dir / "final.mp4"
        assembled_path = work_dir / "assembled.mp4" if music else final_path
        await self.media.concatenate(
            prepared,
            assembled_path,
            durations=[scene["duration_seconds"] for scene in timeline],
            transitions=transitions,
        )
        if music:
            await self.media.mix_music(
                assembled_path,
                music,
                final_path,
                volume=music_volume,
            )
        write_scene_subtitles(timeline, project_dir / "subtitles.srt")
        _write_production_sources(production, project_dir / "sources.txt")
        await self.media.probe(final_path)
        relative = str(final_path.relative_to(self.production_root))
        self.db.complete_production_task(task["id"], relative)
        self.db.complete_production_render(task["production_id"], relative)
        logger.info("production %s completed: %s", task["production_id"], relative)
