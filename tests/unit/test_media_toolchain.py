"""Tests for deterministic media planning helpers."""

from __future__ import annotations

import wave
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from app.google_ai import GoogleAIClient
from app.media_toolchain import (
    MediaToolchain,
    MediaToolError,
    output_dimensions,
    srt_timestamp,
    transition_seconds,
    write_scene_subtitles,
)


def test_output_dimensions():
    assert output_dimensions("16:9", "1080p") == (1920, 1080)
    assert output_dimensions("9:16", "720p") == (720, 1280)
    assert output_dimensions("1:1", "1080p") == (1080, 1080)


def test_srt_timestamp_rounding():
    assert srt_timestamp(0) == "00:00:00,000"
    assert srt_timestamp(65.432) == "00:01:05,432"


def test_scene_subtitles_follow_timeline(tmp_path):
    path = write_scene_subtitles(
        [
            {"duration_seconds": 3, "narration": "First line."},
            {"duration_seconds": 5, "narration": ""},
            {"duration_seconds": 2.5, "narration": "Last line."},
        ],
        tmp_path / "captions.srt",
    )
    text = path.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:03,000" in text
    assert "00:00:08,000 --> 00:00:10,500" in text
    assert text.count("-->") == 2


def test_scene_subtitles_follow_transition_overlap(tmp_path):
    path = write_scene_subtitles(
        [
            {"duration_seconds": 5, "narration": "First.", "transition": "cut"},
            {
                "duration_seconds": 5,
                "narration": "Second.",
                "transition": "crossfade",
            },
        ],
        tmp_path / "captions.srt",
    )
    text = path.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:04,500" in text
    assert "00:00:04,500 --> 00:00:09,500" in text


def test_transition_seconds_is_bounded():
    assert transition_seconds(5, 5, "cut") == 0
    assert transition_seconds(5, 5, "fade_out") == 0
    assert transition_seconds(5, 5, "slide_right") == 0.5
    assert transition_seconds(5, 5, "crossfade") == 0.5
    assert transition_seconds(0.6, 5, "fade") == pytest.approx(0.2)


class RecordingMedia(MediaToolchain):
    def __init__(self):
        super().__init__(ffmpeg="ffmpeg", ffprobe="ffprobe")
        self.commands: list[tuple[str, ...]] = []

    async def _run(self, *args: str, input_data: bytes | None = None) -> bytes:
        assert input_data is None
        self.commands.append(args)
        return b""


async def test_configured_local_narration_uses_one_voice_without_google(tmp_path, monkeypatch):
    model = tmp_path / "voice.onnx"
    model.touch()
    google = GoogleAIClient("test-key", "planner", "tts")
    google_voice = AsyncMock()
    monkeypatch.setattr(google, "synthesize_narration", google_voice)
    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    media = MediaToolchain(piper="piper", piper_model=str(model), google_ai=google)

    async def local_voice(*args, input_data):
        assert input_data in (b"First line.", b"Second line.")
        assert args[args.index("--sentence_silence") + 1] == "0.14"
        with wave.open(str(Path(args[-1])), "wb") as wav:
            wav.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * 2205)

    monkeypatch.setattr(media, "_run", local_voice)
    first = await media.synthesize_narration("First line.", tmp_path / "first.wav")
    second = await media.synthesize_narration("Second line.", tmp_path / "second.wav")
    assert first.is_file() and second.is_file()
    assert not list(tmp_path.glob("*.part.wav"))
    google_voice.assert_not_awaited()


async def test_narration_fit_prevents_cutting_off_the_last_word(tmp_path, monkeypatch):
    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    media = RecordingMedia()
    voice = tmp_path / "voice.wav"

    def write_voice(seconds):
        with wave.open(str(voice), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x00" * int(8000 * seconds))

    write_voice(5.5)
    await media.prepare_scene(tmp_path / "shot.mp4", voice, tmp_path / "out.mp4", 5, 720, 1280, 24)
    command = media.commands[0]
    filters = command[command.index("-filter_complex") + 1]
    assert "[1:a]atempo=" in filters
    assert "atrim=duration=5" in filters

    write_voice(8)
    with pytest.raises(MediaToolError, match="Extend the scene or regenerate"):
        await media.prepare_scene(tmp_path / "shot.mp4", voice, tmp_path / "out.mp4", 5, 720, 1280, 24)
    assert len(media.commands) == 1


async def test_transition_edit_builds_video_and_audio_fades(tmp_path):
    media = RecordingMedia()
    await media.concatenate(
        [tmp_path / "one.mp4", tmp_path / "two.mp4", tmp_path / "three.mp4"],
        tmp_path / "final.mp4",
        durations=[5, 5, 5],
        transitions=["cut", "crossfade", "dip_to_black"],
    )
    command = media.commands[0]
    filters = command[command.index("-filter_complex") + 1]
    assert "xfade=transition=fade:duration=0.500:offset=4.500" in filters
    assert "xfade=transition=fadeblack:duration=0.500:offset=9.000" in filters
    assert filters.count("acrossfade=d=0.500") == 2
    assert "alimiter=limit=0.84:level=disabled" in filters


async def test_cut_only_edit_uses_lossless_concat_path(tmp_path):
    media = RecordingMedia()
    await media.concatenate(
        [tmp_path / "one.mp4", tmp_path / "two.mp4"],
        tmp_path / "final.mp4",
        durations=[5, 5],
        transitions=["cut", "cut"],
    )
    command = media.commands[0]
    assert "-f" in command and "concat" in command
    assert (tmp_path / "final.concat.txt").exists() is False


async def test_mixed_episode_renders_effects_in_sections(tmp_path):
    media = RecordingMedia()
    shots = [tmp_path / f"shot-{index}.mp4" for index in range(25)]
    transitions = ["fade_in"] + ["cut"] * 23 + ["fade_out"]
    transitions[3] = "slide_left"
    transitions[22] = "slide_right"
    await media.concatenate(shots, tmp_path / "final.mp4", [5] * 25, transitions)

    left, right, final = media.commands
    assert left.count("-i") == right.count("-i") == 2
    assert "transition=slideleft" in left[left.index("-filter_complex") + 1]
    assert "transition=slideright" in right[right.index("-filter_complex") + 1]
    assert final[final.index("-c") + 1] == "copy"
    assert not list(tmp_path.glob("joins-*"))


async def test_picture_fades_keep_scene_timing(tmp_path, monkeypatch):
    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    media = RecordingMedia()
    for fade in ("fade_in", "fade_out"):
        await media.prepare_scene(
            tmp_path / "shot.png", None, tmp_path / "out.mp4",
            5, 1280, 720, 24, picture_fade=fade,
        )
    opening, closing = media.commands
    assert "fade=t=in:st=0:d=0.500000" in opening[opening.index("-filter_complex") + 1]
    assert "fade=t=out:st=4.458333:d=0.500000" in closing[closing.index("-filter_complex") + 1]
    assert all(command[command.index("-t") + 1] == "5" for command in media.commands)


async def test_music_mix_ducks_under_narration_and_limits_peak(tmp_path):
    media = RecordingMedia()
    await media.mix_music(
        tmp_path / "video.mp4", tmp_path / "music.mp3",
        tmp_path / "mixed.mp4", volume=0.2,
    )
    command = media.commands[0]
    filters = command[command.index("-filter_complex") + 1]
    assert "volume=0.2" in filters
    assert "sidechaincompress" in filters
    assert "alimiter=limit=0.84:level=disabled" in filters


def test_toolchain_reports_missing_optional_tools(tmp_path):
    status = MediaToolchain(
        ffmpeg=str(tmp_path / "missing-ffmpeg"),
        ffprobe=str(tmp_path / "missing-ffprobe"),
        piper=str(tmp_path / "missing-piper"),
        piper_model=str(tmp_path / "missing.onnx"),
    ).status()
    assert status.editing_ready is False
    assert status.narration_ready is False


async def test_google_tts_falls_back_to_kokoro_on_quota_error(tmp_path):
    from types import SimpleNamespace

    google = GoogleAIClient("test-key", "planner", "tts")

    async def quota_fail(*_args, **_kwargs):
        from app.google_ai import GoogleAIError

        raise GoogleAIError("Google AI quota is temporarily exhausted", status_code=429)

    google.synthesize_narration = quota_fail
    kokoro_calls = []

    def kokoro_synth(text, destination, voice, style):
        kokoro_calls.append((text, voice, style))
        destination.write_bytes(b"RIFF-kokoro-fallback")
        return destination

    kokoro = SimpleNamespace(voices=("af_bella", "am_michael"), synthesize=kokoro_synth)
    media = MediaToolchain(ffmpeg="ffmpeg", ffprobe="ffprobe", google_ai=google, kokoro=kokoro)
    out = await media.synthesize_narration("Fallback line.", tmp_path / "out.wav")
    assert out.read_bytes() == b"RIFF-kokoro-fallback"
    assert kokoro_calls == [("Fallback line.", "af_bella", None)]


async def test_stills_use_ken_burns_motion_and_crop(tmp_path, monkeypatch):
    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    media = RecordingMedia()
    await media.prepare_scene(
        tmp_path / "shot.png", None, tmp_path / "scene_0000.mp4",
        5, 1920, 1080, 24,
    )
    command = media.commands[0]
    assert "-loop" not in command
    filters = command[command.index("-filter_complex") + 1]
    assert "force_original_aspect_ratio=increase,crop=2880:1620,zoompan=" in filters


def test_trim_wav_silence_removes_leading_and_trailing_dead_air(tmp_path):
    import array
    import wave

    from app.media_toolchain import narration_duration, trim_wav_silence

    wav_path = tmp_path / "padded.wav"
    rate = 16000
    samples = array.array("h")
    for secs, amp in [(0.5, 0), (0.5, 12000), (0.6, 0)]:
        count = round(secs * rate)
        samples.extend([amp if i % 2 == 0 else -amp for i in range(count)])
    with wave.open(str(wav_path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())

    trimmed = trim_wav_silence(wav_path)
    duration = narration_duration(trimmed)
    assert 0.5 < duration < 0.9


async def test_prepare_scene_burns_ass_captions_and_loudnorm_target(tmp_path, monkeypatch):
    import array
    import wave

    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    narration = tmp_path / "voice.wav"
    samples = array.array("h", [8000 if i % 2 == 0 else -8000 for i in range(12800)])
    with wave.open(str(narration), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(samples.tobytes())

    media = RecordingMedia()
    await media.prepare_scene(
        tmp_path / "shot.png", narration, tmp_path / "scene_0001.mp4",
        2.5, 1280, 720, 24, caption_text="Watch this turn around.",
    )
    command = media.commands[0]
    filters = command[command.index("-filter_complex") + 1]
    assert ",ass='" in filters
    assert "loudnorm=I=-14.2:TP=-1.5:LRA=3.5" in filters
    assert not (tmp_path / "scene_0001.ass").exists()


async def test_prepare_scene_framed_card_for_vertical_panel(tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    panel = tmp_path / "panel.png"
    Image.new("RGB", (400, 800), (160, 45, 70)).save(panel)

    media = RecordingMedia()
    await media.prepare_scene(
        panel, None, tmp_path / "scene_0000.mp4",
        4.0, 1920, 1080, 24, framing_mode="auto",
    )
    command = media.commands[0]
    assert str(tmp_path / "scene_0000.card.png") in command
    filters = command[command.index("-filter_complex") + 1]
    assert "zoompan=z='1+0.05*(1-(1-on/" in filters
    assert "eq=contrast=1.03:saturation=1.05" in filters
    assert not (tmp_path / "scene_0000.card.png").exists()


async def test_prepare_scene_hook_grade_and_sfx_mix(tmp_path, monkeypatch):
    from PIL import Image

    from app.sfx import ensure_sfx_file

    monkeypatch.setattr("app.media_toolchain._available", lambda _: True)
    frame = tmp_path / "wide.png"
    Image.new("RGB", (1280, 720), (40, 80, 140)).save(frame)
    sfx_wav = ensure_sfx_file("impact", tmp_path / "sfx")

    media = RecordingMedia()
    await media.prepare_scene(
        frame, None, tmp_path / "scene_0000.mp4",
        3.0, 1280, 720, 24, framing_mode="full_frame",
        sfx_path=sfx_wav, sfx_volume=0.25, is_hook=True,
    )
    command = media.commands[0]
    assert str(sfx_wav) in command
    filters = command[command.index("-filter_complex") + 1]
    assert "zoompan=z='1+0.13*(1-(1-on/" in filters
    assert "vignette=PI/6.5" in filters
    assert "amix=inputs=2:duration=first:normalize=0" in filters
