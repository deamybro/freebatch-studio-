"""Deterministic local editing, narration, subtitle, and media-QC tools."""

from __future__ import annotations

import array
import asyncio
import json
import logging
import os
import re
import shutil
import wave
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from app.captions import write_scene_ass
from app.cards import HudSpec, render_hud_layer
from app.local_narrator import KokoroNarrator, LocalNarrationError

logger = logging.getLogger("freebatch")

if TYPE_CHECKING:
    from app.google_ai import GoogleAIClient


class MediaToolError(RuntimeError):
    """A production tool is missing or returned an invalid result."""


@dataclass(frozen=True)
class ToolchainStatus:
    ffmpeg: bool
    ffprobe: bool
    piper: bool
    google_tts: bool = False
    kokoro: bool = False

    @property
    def editing_ready(self) -> bool:
        return self.ffmpeg and self.ffprobe

    @property
    def narration_ready(self) -> bool:
        return self.google_tts or self.piper or self.kokoro

    def to_dict(self) -> dict[str, bool]:
        return {
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "piper": self.piper,
            "google_tts": self.google_tts,
            "kokoro": self.kokoro,
            "editing_ready": self.editing_ready,
            "narration_ready": self.narration_ready,
        }


def _available(command: str) -> bool:
    if not command:
        return False
    path = Path(command)
    return path.is_file() if path.is_absolute() else shutil.which(command) is not None


def _prefer_bundled(command: str, executable: str) -> str:
    """Use a workspace-local FFmpeg build (Windows or POSIX) when PATH has none."""
    if _available(command) or command.lower() not in {"ffmpeg", "ffprobe"}:
        return command
    project_root = Path(__file__).resolve().parent.parent
    candidates = [executable, executable.removesuffix(".exe")]
    for name in dict.fromkeys(candidates):
        matches = sorted(
            (project_root / "tools" / "ffmpeg" / "extracted").glob(f"*/bin/{name}"),
            reverse=True,
        )
        if matches:
            return str(matches[0])
    return command


def output_dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    long_edge = 1920 if resolution == "1080p" else 1280
    short_edge = 1080 if resolution == "1080p" else 720
    if aspect_ratio == "9:16":
        return short_edge, long_edge
    if aspect_ratio == "1:1":
        return short_edge, short_edge
    return long_edge, short_edge


def srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    whole_seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def write_scene_subtitles(scenes: list[dict[str, Any]], destination: Path) -> Path:
    """Write narration-aligned SRT cues on the transition-aware timeline."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    cursor = 0.0
    timeline: list[dict[str, Any]] = []
    for index, scene in enumerate(scenes):
        duration = max(0.1, float(scene.get("duration_seconds") or 0))
        narration = " ".join(str(scene.get("narration") or "").split())
        overlap = 0.0
        if index:
            overlap = transition_seconds(
                float(scenes[index - 1].get("duration_seconds") or 0),
                duration,
                str(scene.get("transition") or "cut"),
            )
        start = max(0.0, cursor - overlap)
        end = start + duration
        if narration:
            if timeline and timeline[-1]["end"] > start:
                timeline[-1]["end"] = start
            timeline.append({
                "start": start + float(scene.get("narration_lead_in") or 0.0),
                "end": end,
                "text": narration,
            })
        cursor = end
    cues: list[str] = []
    for cue_index, cue in enumerate(timeline, start=1):
        cues.extend(
            [
                str(cue_index),
                f"{srt_timestamp(cue['start'])} --> {srt_timestamp(cue['end'])}",
                cue["text"],
                "",
            ]
        )
    destination.write_text("\n".join(cues), encoding="utf-8")
    return destination


OVERLAP_TRANSITIONS = {
    "crossfade": "fade",
    "fade": "fade",
    "dip_to_black": "fadeblack",
    "slide_left": "slideleft",
    "slide_right": "slideright",
}


def transition_seconds(
    previous_duration: float, current_duration: float, transition: str,
    maximum: float = 0.5,
) -> float:
    """Return a safe overlap that cannot consume a meaningful part of a shot."""
    if transition not in OVERLAP_TRANSITIONS:
        return 0.0
    return max(
        0.0,
        min(maximum, previous_duration / 3.0, current_duration / 3.0),
    )


def _concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''").replace("\\", "/")


def narration_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()
    except (OSError, EOFError, wave.Error) as exc:
        raise MediaToolError("Narration is not a readable WAV file") from exc
    if duration <= 0:
        raise MediaToolError("Narration WAV is empty")
    return duration


def trim_wav_silence(path: Path) -> Path:
    """Trim dead leading/trailing silence from a PCM WAV without clipping speech."""
    if not path.is_file():
        return path
    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.getnframes()
            if width != 2 or rate <= 0 or frames <= 0:
                return path
            pcm = handle.readframes(frames)
    except (OSError, EOFError, wave.Error):
        return path

    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    total_frames = len(samples) // max(1, channels)
    if total_frames < int(rate * 0.35):
        return path
    step = max(1, rate // 100)  # 10ms window
    mono = samples if channels == 1 else samples[::channels]
    peaks = [max((abs(s) for s in mono[i : i + step]), default=0) for i in range(0, len(mono), step)]
    peak_max = max(peaks, default=0)
    if peak_max < 250:
        return path
    threshold = max(180, int(peak_max * 0.035))
    active = [idx for idx, val in enumerate(peaks) if val >= threshold]
    if not active:
        return path
    start_frame = max(0, active[0] * step - int(rate * 0.035))
    end_frame = min(total_frames, (active[-1] + 1) * step + int(rate * 0.075))
    if (total_frames - (end_frame - start_frame)) < int(rate * 0.10):
        return path
    if (end_frame - start_frame) < int(rate * 0.25):
        return path

    trimmed = samples[start_frame * channels : end_frame * channels]
    fade = min(int(rate * 0.010), (end_frame - start_frame) // 4)
    if fade > 1:
        for i in range(fade):
            gain = i / fade
            for c in range(channels):
                idx_head = i * channels + c
                idx_tail = (end_frame - start_frame - 1 - i) * channels + c
                trimmed[idx_head] = int(trimmed[idx_head] * gain)
                trimmed[idx_tail] = int(trimmed[idx_tail] * gain)

    temp = path.with_suffix(".trim.wav")
    try:
        with wave.open(str(temp), "wb") as out:
            out.setparams((channels, width, rate, 0, "NONE", "not compressed"))
            out.writeframes(trimmed.tobytes())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def _build_framed_card(source: Path, destination: Path, width: int, height: int) -> Path:
    """Compose a rounded white-bordered panel card over a softly blurred backdrop."""
    with Image.open(source) as raw:
        img = raw.convert("RGB")
        # Softly desaturated blurred backdrop filling output frame (motion-comic look)
        bg_scale = max(width / img.width, height / img.height)
        bg_size = (max(width, round(img.width * bg_scale)), max(height, round(img.height * bg_scale)))
        bg = img.resize(bg_size, Image.Resampling.BILINEAR)
        left = (bg.width - width) // 2
        top = (bg.height - height) // 2
        bg = bg.crop((left, top, left + width, top + height))
        bg = bg.filter(ImageFilter.GaussianBlur(radius=max(20, round(min(width, height) * 0.032))))
        bg = ImageEnhance.Color(bg).enhance(0.45)
        bg = ImageEnhance.Brightness(bg).enhance(0.68)

        # Centered floating rounded card with crisp white border & subtle drop shadow
        pad = max(6, round(min(width, height) * 0.011))
        radius = max(14, round(min(width, height) * 0.026))
        inner_radius = max(8, radius - pad)
        max_w = round(width * 0.85) - pad * 2
        max_h = round(height * 0.86) - pad * 2
        fg_scale = min(max_w / img.width, max_h / img.height)
        fg_size = (max(16, round(img.width * fg_scale)), max(16, round(img.height * fg_scale)))
        fg = img.resize(fg_size, Image.Resampling.LANCZOS).convert("RGBA")

        card_w = fg.width + pad * 2
        card_h = fg.height + pad * 2
        card_x = (width - card_w) // 2
        card_y = (height - card_h) // 2

        shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(shadow)
        shadow_offset = max(6, round(pad * 1.1))
        draw.rounded_rectangle(
            (card_x + shadow_offset, card_y + shadow_offset,
             card_x + card_w + shadow_offset, card_y + card_h + shadow_offset),
            radius=radius, fill=(0, 0, 0, 138),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(10, pad * 2)))
        canvas = bg.convert("RGBA")
        canvas.alpha_composite(shadow)

        # 2x supersampled masks for silky smooth anti-aliased rounded corners
        outer_mask = Image.new("L", (card_w * 2, card_h * 2), 0)
        ImageDraw.Draw(outer_mask).rounded_rectangle(
            (0, 0, card_w * 2 - 1, card_h * 2 - 1), radius=radius * 2, fill=255,
        )
        outer_mask = outer_mask.resize((card_w, card_h), Image.Resampling.LANCZOS)

        inner_mask = Image.new("L", (fg.width * 2, fg.height * 2), 0)
        ImageDraw.Draw(inner_mask).rounded_rectangle(
            (0, 0, fg.width * 2 - 1, fg.height * 2 - 1), radius=inner_radius * 2, fill=255,
        )
        inner_mask = inner_mask.resize((fg.width, fg.height), Image.Resampling.LANCZOS)

        card = Image.new("RGBA", (card_w, card_h), (255, 255, 255, 255))
        card.paste(fg, (pad, pad), mask=inner_mask)
        canvas.paste(card, (card_x, card_y), mask=outer_mask)
        destination.parent.mkdir(parents=True, exist_ok=True)
        canvas.convert("RGB").save(destination, format="PNG")
    return destination


def _narration_tempo(path: Path, scene_seconds: float) -> float:
    """Keep the last word intact, with at most a small change in delivery speed."""
    duration = narration_duration(path)
    if duration <= scene_seconds:
        return 1.0
    tempo = duration / max(0.01, scene_seconds - 0.1)
    if tempo > 1.25:
        raise MediaToolError(
            f"Narration runs {duration:.1f}s for a {scene_seconds:.1f}s scene. "
            "Extend the scene or regenerate the narration before exporting."
        )
    return tempo


class MediaToolchain:
    supports_style_options = True

    def __init__(
        self, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
        piper: str = "", piper_model: str = "", timeout_seconds: int = 3600,
        google_ai: GoogleAIClient | None = None,
        kokoro: KokoroNarrator | None = None,
    ) -> None:
        self.ffmpeg = _prefer_bundled(ffmpeg, "ffmpeg.exe")
        self.ffprobe = _prefer_bundled(ffprobe, "ffprobe.exe")
        self.piper = piper
        self.piper_model = piper_model
        self.timeout_seconds = timeout_seconds
        self.google_ai = google_ai
        self.kokoro = kokoro

    @property
    def kokoro_voices(self) -> tuple[str, ...]:
        return self.kokoro.voices if self.kokoro else ()

    def status(self) -> ToolchainStatus:
        return ToolchainStatus(
            ffmpeg=_available(self.ffmpeg),
            ffprobe=_available(self.ffprobe),
            piper=_available(self.piper) and bool(self.piper_model)
            and Path(self.piper_model).is_file(),
            google_tts=bool(self.google_ai and self.google_ai.configured),
            kokoro=bool(self.kokoro_voices),
        )

    async def _run(self, *args: str, input_data: bytes | None = None) -> bytes:
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE if input_data is not None else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"} if input_data is not None else None,
            )
        except OSError as exc:
            raise MediaToolError(f"could not start {args[0]}: {exc}") from exc
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(input_data), timeout=self.timeout_seconds,
            )
        except TimeoutError as exc:
            process.kill()
            await process.communicate()
            raise MediaToolError(f"{args[0]} exceeded {self.timeout_seconds}s timeout") from exc
        if process.returncode != 0:
            detail = stderr.decode("utf-8", errors="replace")[-3000:]
            raise MediaToolError(f"{args[0]} failed ({process.returncode}): {detail}")
        return stdout

    async def synthesize_narration(
        self, text: str, destination: Path, *, style: str | None = None,
        voice: str | None = None, google_voice: str | None = None,
    ) -> Path:
        from app.google_ai import GoogleAIError

        status = self.status()
        selected = voice.removeprefix("kokoro:") if voice and voice.startswith("kokoro:") else None
        if selected is None and status.kokoro and not (status.piper or status.google_tts):
            selected = "af_bella" if "af_bella" in self.kokoro_voices else self.kokoro_voices[0]
        if selected is not None:
            if not self.kokoro or selected not in self.kokoro_voices:
                raise MediaToolError("The selected Kokoro voice is unavailable.")
            try:
                return await asyncio.to_thread(self.kokoro.synthesize, text, destination, selected, style)
            except LocalNarrationError as exc:
                raise MediaToolError(str(exc)) from exc
        if not status.piper:
            if self.google_ai and self.google_ai.configured:
                try:
                    return await self.google_ai.synthesize_narration(
                        text, destination, style=style, voice=google_voice,
                    )
                except GoogleAIError as exc:
                    if status.kokoro:
                        fallback_voice = "af_bella" if "af_bella" in self.kokoro_voices else self.kokoro_voices[0]
                        logger.warning(
                            "Google narration failed (%s); falling back to local Kokoro (%s)",
                            exc, fallback_voice,
                        )
                        try:
                            return await asyncio.to_thread(
                                self.kokoro.synthesize, text, destination, fallback_voice, style,
                            )
                        except LocalNarrationError as local_exc:
                            raise MediaToolError(str(local_exc)) from local_exc
                    raise MediaToolError(str(exc)) from exc
            raise MediaToolError("Google narration or Piper must be configured")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(".part.wav")
        pace = {"Measured": "1.06", "Conversational": "0.98", "Brisk": "0.91"}.get(style, "0.98")
        try:
            await self._run(
                self.piper, "--model", self.piper_model,
                "--length_scale", pace, "--sentence_silence", "0.14",
                "--output_file", str(temporary), input_data=text.encode("utf-8"),
            )
            if not temporary.is_file() or temporary.stat().st_size <= 44:
                raise MediaToolError("Piper completed without producing narration audio")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    async def clean_voice_take(
        self, source: Path, destination: Path, *, trim: bool, denoise: bool,
        cuts: list[tuple[float, float]],
    ) -> None:
        if not self.status().editing_ready:
            raise MediaToolError("FFmpeg and ffprobe are required for voice cleanup")
        filters = ["aresample=48000", "highpass=f=75"]
        if cuts:
            bounds = "+".join(f"between(t,{start:.3f},{end:.3f})" for start, end in cuts)
            filters.extend(["asetnsamples=n=240:p=0", f"aselect='not({bounds})'", "asetpts=N/SR/TB"])
        if denoise:
            filters.append("afftdn=nr=8:nf=-35")
        if trim:
            filters.append(
                "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-45dB:"
                "start_silence=0.08:stop_periods=-1:stop_duration=0.65:"
                "stop_threshold=-45dB:stop_silence=0.22"
            )
        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
        await self._run(
            self.ffmpeg, "-v", "error", "-nostdin", "-y", "-protocol_whitelist", "file,pipe",
            "-t", "181", "-i", str(source),
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-af", ",".join(filters),
            "-c:a", "pcm_s16le", "-ac", "1", "-ar", "48000", str(destination),
        )
        length = narration_duration(destination)
        if not 0.2 <= length <= 180:
            raise MediaToolError("The cleaned take must contain speech and be at most three minutes long.")

    async def extract_thumbnail_frame(
        self, source: Path, destination: Path, second: float,
    ) -> None:
        await self._run(
            self.ffmpeg, "-v", "error", "-nostdin", "-y", "-ss", f"{second:.3f}",
            "-i", str(source), "-frames:v", "1", "-an", "-vf",
            "scale=1280:1280:force_original_aspect_ratio=decrease", str(destination),
        )
        if not destination.is_file():
            raise MediaToolError("There is no frame at that position.")

    async def prepare_scene(
        self, video: Path, narration: Path | None, destination: Path,
        duration: float, width: int, height: int, fps: int,
        *, narration_lead_in: float = 0, picture_fade: str | None = None,
        caption_text: str | None = None, framing_mode: str = "full_frame",
        sfx_path: Path | None = None, sfx_volume: float = 0.22,
        sfx_offset: float = 0.0, caption_colors: dict[str, int] | None = None,
        is_hook: bool = False, caption_style: str = "bold_karaoke",
        hud_spec: HudSpec | None = None,
    ) -> Path:
        if not self.status().editing_ready:
            raise MediaToolError("FFmpeg and ffprobe are required for editing")
        destination.parent.mkdir(parents=True, exist_ok=True)
        still = video.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
        visual_source = video
        card_temp: Path | None = None
        hud_temp: Path | None = None
        caption_ass: Path | None = None
        try:
            if still:
                use_card = framing_mode == "framed_card"
                if framing_mode == "auto" and video.is_file() and width > height:
                    try:
                        with Image.open(video) as probe_img:
                            use_card = probe_img.height > probe_img.width * 1.15
                    except OSError:
                        use_card = False
                if use_card and video.is_file():
                    card_temp = destination.with_suffix(".card.png")
                    await asyncio.to_thread(_build_framed_card, video, card_temp, width, height)
                    visual_source = card_temp
                if hud_spec is not None:
                    hud_temp = destination.with_suffix(".hud.png")
                    await asyncio.to_thread(render_hud_layer, hud_temp, width, height, hud_spec)

                frames = max(1, round(duration * fps))
                denom = max(1, frames - 1)
                sw = round(width * 1.5)
                sh = round(height * 1.5)
                sw += sw % 2
                sh += sh % 2
                index_match = re.search(r"(\d+)$", destination.stem)
                mode = 0 if is_hook else (
                    (int(index_match.group(1)) if index_match else sum(destination.stem.encode())) % 6
                )
                zoom_amount = ("0.07" if is_hook else "0.05") if use_card else ("0.13" if is_hook else "0.10")
                pan_zoom = "1.06" if use_card else "1.10"
                # Quadratic ease-out (no commas, safe inside FFmpeg filter expressions)
                ease = f"(1-(1-on/{denom})*(1-on/{denom}))"
                motion_exprs = (
                    f"z='1+{zoom_amount}*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
                    f"z='{1 + float(zoom_amount):.2f}-{zoom_amount}*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
                    f"z='{pan_zoom}':x='(iw-iw/zoom)*{ease}':y='ih/2-(ih/zoom/2)'",
                    f"z='{pan_zoom}':x='(iw-iw/zoom)*(1-{ease})':y='ih/2-(ih/zoom/2)'",
                    f"z='{pan_zoom}':x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*{ease}'",
                    f"z='{pan_zoom}':x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*(1-{ease})'",
                )
                grade = (
                    "eq=contrast=1.03:saturation=1.05"
                    if use_card
                    else "eq=contrast=1.05:saturation=1.08,vignette=PI/6.5"
                )
                video_filter = (
                    f"scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                    f"crop={sw}:{sh},"
                    f"zoompan={motion_exprs[mode]}:d={frames}:s={width}x{height}:fps={fps},"
                    f"{grade},"
                    f"trim=duration={duration},setpts=PTS-STARTPTS,setsar=1"
                )
                visual_input = (self.ffmpeg, "-y", "-i", str(visual_source))
            else:
                stretch = ""
                if video.is_file() and self.status().ffprobe:
                    try:
                        info = await self.probe(video, require_audio=False)
                        raw_dur = (info.get("format") or {}).get("duration")
                        clip_dur = float(raw_dur) if raw_dur is not None else 0.0
                        if clip_dur > 0 and 0.55 <= clip_dur / duration < 0.99:
                            stretch = f"setpts={(duration / clip_dur):.6f}*PTS,"
                    except (MediaToolError, ValueError, TypeError):
                        stretch = ""
                video_filter = (
                    f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                    f"crop={width}:{height},"
                    f"{stretch}fps={fps},tpad=stop_mode=clone:stop_duration={duration},"
                    f"trim=duration={duration},setpts=PTS-STARTPTS,setsar=1"
                )
                visual_input = (self.ffmpeg, "-y", "-i", str(visual_source))

            tempo = 1.0
            if narration:
                tempo = _narration_tempo(narration, duration - narration_lead_in)
            post_filters: list[str] = []
            if caption_text and caption_text.strip() and narration:
                ass_path = destination.with_suffix(".ass")
                written = write_scene_ass(
                    caption_text, ass_path, duration, width, height,
                    wav_path=narration, lead_in=narration_lead_in, tempo=tempo,
                    speaker_colors=caption_colors, caption_style=caption_style,
                )
                if written is not None:
                    caption_ass = written
                    ass_escaped = str(written.resolve()).replace("\\", "/").replace(":", "\\:")
                    post_filters.append(f"ass='{ass_escaped}'")

            if picture_fade in {"fade_in", "fade_out"}:
                length = min(0.5, duration / 3)
                if picture_fade == "fade_in":
                    post_filters.append(f"fade=t=in:st=0:d={length:.6f}")
                else:
                    # End on black at the last displayed frame.
                    start = max(0.0, duration - length - 1 / fps)
                    post_filters.append(f"fade=t=out:st={start:.6f}:d={length:.6f}")

            cmd_inputs = list(visual_input)
            next_idx = 1
            if hud_temp is not None:
                hud_idx = next_idx
                cmd_inputs.extend(["-i", str(hud_temp)])
                next_idx += 1
                v_chain = (
                    f"[0:v]{video_filter}[v_bg];"
                    f"[v_bg][{hud_idx}:v]overlay=0:0:format=auto"
                )
            else:
                v_chain = f"[0:v]{video_filter}"
            if post_filters:
                v_chain += "," + ",".join(post_filters)
            v_chain += "[v]"

            use_sfx = bool(sfx_path and sfx_path.is_file() and sfx_volume > 0)
            sfx_delay_ms = max(0, round(sfx_offset * 1000))
            sfx_delay = f"adelay={sfx_delay_ms}:all=1," if sfx_delay_ms else ""
            if narration:
                voice_idx = next_idx
                cmd_inputs.extend(["-i", str(narration)])
                next_idx += 1
                pace = f"atempo={tempo:.6f}," if tempo > 1.0 else ""
                delay = f"adelay={round(narration_lead_in * 1000)}:all=1," if narration_lead_in else ""
                base_voice = (
                    f"[{voice_idx}:a]{pace}highpass=f=75,aresample=48000,"
                    f"silenceremove=start_periods=1:start_duration=0.04:start_threshold=-52dB,"
                    f"loudnorm=I=-14.2:TP=-1.5:LRA=3.5,{delay}apad,atrim=duration={duration}"
                )
                if use_sfx:
                    sfx_idx = next_idx
                    cmd_inputs.extend(["-i", str(sfx_path)])
                    a_chain = (
                        f"{base_voice}[voice];"
                        f"[{sfx_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                        f"volume={min(1.0, max(0.0, sfx_volume)):.3f},{sfx_delay}apad,atrim=duration={duration}[sfx];"
                        f"[voice][sfx]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.84:level=disabled[a]"
                    )
                else:
                    a_chain = f"{base_voice}[a]"
            else:
                bed_idx = next_idx
                cmd_inputs.extend([
                    "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                ])
                next_idx += 1
                if use_sfx:
                    sfx_idx = next_idx
                    cmd_inputs.extend(["-i", str(sfx_path)])
                    a_chain = (
                        f"[{bed_idx}:a]atrim=duration={duration}[bed];"
                        f"[{sfx_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                        f"volume={min(1.0, max(0.0, sfx_volume)):.3f},{sfx_delay}apad,atrim=duration={duration}[sfx];"
                        f"[bed][sfx]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.84:level=disabled[a]"
                    )
                else:
                    a_chain = f"[{bed_idx}:a]atrim=duration={duration}[a]"
            args = (
                *cmd_inputs,
                "-filter_complex", f"{v_chain};{a_chain}",
                "-map", "[v]", "-map", "[a]",
            )
            await self._run(
                *args, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                "-ac", "2", "-ar", "48000", "-movflags", "+faststart", "-t", str(duration),
                str(destination),
            )
            return destination
        finally:
            if card_temp is not None:
                card_temp.unlink(missing_ok=True)
            if hud_temp is not None:
                hud_temp.unlink(missing_ok=True)
            if caption_ass is not None:
                caption_ass.unlink(missing_ok=True)

    async def concatenate(
        self, scene_files: list[Path], destination: Path,
        durations: list[float] | None = None,
        transitions: list[str] | None = None,
    ) -> Path:
        if not scene_files:
            raise MediaToolError("no prepared scenes to concatenate")
        durations = durations or []
        transitions = transitions or []
        if durations and len(durations) != len(scene_files):
            raise MediaToolError("scene durations do not match prepared scenes")
        if transitions and len(transitions) != len(scene_files):
            raise MediaToolError("scene transitions do not match prepared scenes")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not any(value in OVERLAP_TRANSITIONS for value in transitions[1:]):
            return await self._concatenate_cuts(scene_files, destination)
        if not durations:
            raise MediaToolError("scene durations are required for transitions")

        # A cut separates independent effects. Decode only the connected shots
        # around each effect, then stream-copy the sections in timeline order.
        boundaries = [0] + [
            index for index, value in enumerate(transitions[1:], 1)
            if value not in OVERLAP_TRANSITIONS
        ] + [len(scene_files)]
        if len(boundaries) == 2:
            return await self._concatenate_with_transitions(
                scene_files, destination, durations, transitions,
            )
        with TemporaryDirectory(prefix="joins-", dir=destination.parent) as work_dir:
            sections = []
            for start, end in pairwise(boundaries):
                if end - start == 1:
                    sections.append(scene_files[start])
                else:
                    sections.append(await self._concatenate_with_transitions(
                        scene_files[start:end], Path(work_dir) / f"section-{start}.mp4",
                        durations[start:end], transitions[start:end],
                    ))
            return await self._concatenate_cuts(sections, destination)

    async def _concatenate_cuts(self, scene_files: list[Path], destination: Path) -> Path:
        manifest = destination.with_suffix(".concat.txt")
        manifest.write_text(
            "\n".join(f"file '{_concat_path(path)}'" for path in scene_files),
            encoding="utf-8",
        )
        try:
            await self._run(
                self.ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i",
                str(manifest), "-c", "copy", "-movflags", "+faststart",
                str(destination),
            )
        finally:
            manifest.unlink(missing_ok=True)
        return destination

    async def _concatenate_with_transitions(
        self, scene_files: list[Path], destination: Path,
        durations: list[float], transitions: list[str],
    ) -> Path:
        args: list[str] = [self.ffmpeg, "-y"]
        for path in scene_files:
            args.extend(["-i", str(path)])
        filters: list[str] = []
        for index in range(len(scene_files)):
            filters.append(
                f"[{index}:v]settb=AVTB,setpts=PTS-STARTPTS[v{index}]"
            )
            filters.append(
                f"[{index}:a]aresample=48000,asetpts=PTS-STARTPTS[a{index}]"
            )
        video_label = "v0"
        audio_label = "a0"
        timeline = max(0.1, float(durations[0]))
        for index in range(1, len(scene_files)):
            next_video = f"vx{index}"
            next_audio = f"ax{index}"
            kind = transitions[index]
            overlap = transition_seconds(durations[index - 1], durations[index], kind)
            if overlap:
                offset = max(0.0, timeline - overlap)
                filters.append(
                    f"[{video_label}][v{index}]xfade="
                    f"transition={OVERLAP_TRANSITIONS[kind]}:"
                    f"duration={overlap:.3f}:offset={offset:.3f}[{next_video}]"
                )
                filters.append(
                    f"[{audio_label}][a{index}]acrossfade=d={overlap:.3f}:"
                    f"c1=tri:c2=tri[{next_audio}]"
                )
                timeline += float(durations[index]) - overlap
            else:
                filters.append(
                    f"[{video_label}][v{index}]concat=n=2:v=1:a=0[{next_video}]"
                )
                filters.append(
                    f"[{audio_label}][a{index}]concat=n=2:v=0:a=1[{next_audio}]"
                )
                timeline += float(durations[index])
            video_label = next_video
            audio_label = next_audio
        filters.append(f"[{audio_label}]alimiter=limit=0.84:level=disabled[finala]")
        await self._run(
            *args,
            "-filter_complex_threads", "2",
            "-filter_complex", ";".join(filters),
            "-map", f"[{video_label}]", "-map", "[finala]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
            "-ac", "2", "-ar", "48000", "-movflags", "+faststart", str(destination),
        )
        return destination

    async def mix_music(
        self, video: Path, music: Path, destination: Path, volume: float = 0.14,
    ) -> Path:
        volume = max(0.0, min(1.0, volume))
        await self._run(
            self.ffmpeg, "-y", "-i", str(video), "-stream_loop", "-1", "-i",
            str(music), "-filter_complex",
            f"[1:a]volume={volume}[music];"
            "[music][0:a]sidechaincompress=threshold=0.025:ratio=8:"
            "attack=20:release=500[ducked];"
            "[0:a][ducked]amix=inputs=2:duration=first:dropout_transition=2,"
            "alimiter=limit=0.84:level=disabled[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
            "-b:a", "192k", "-movflags", "+faststart", str(destination),
        )
        return destination

    async def probe(self, media: Path, *, require_audio: bool = True) -> dict[str, Any]:
        raw = await self._run(
            self.ffprobe, "-v", "error", "-show_format", "-show_streams",
            "-of", "json", str(media),
        )
        try:
            result = json.loads(raw)
        except ValueError as exc:
            raise MediaToolError("ffprobe returned invalid JSON") from exc
        streams = result.get("streams") or []
        if not any(stream.get("codec_type") == "video" for stream in streams):
            raise MediaToolError("render has no video stream")
        if require_audio and not any(stream.get("codec_type") == "audio" for stream in streams):
            raise MediaToolError("render has no audio stream")
        return result
