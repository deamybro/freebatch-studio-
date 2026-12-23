"""Unit tests for dialogue parsing, voice casting, and WAV segment stitching."""

from __future__ import annotations

import array
import math
import wave
from pathlib import Path

from app.captions import write_scene_ass
from app.voices import (
    build_production_cast,
    parse_dialogue_segments,
    stitch_wav_segments,
    strip_speaker_labels,
)


def _tone_wav(path: Path, rate: int = 24000, seconds: float = 0.2, freq: float = 440.0) -> Path:
    total = int(rate * seconds)
    samples = array.array(
        "h",
        (int(12000 * math.sin(2.0 * math.pi * freq * i / rate)) for i in range(total)),
    )
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        handle.writeframes(samples.tobytes())
    return path


def test_parse_dialogue_segments_extracts_speakers_and_ignores_noise() -> None:
    text = (
        'NARRATOR: The door creaked open. KAI: "Stay behind me!" '
        "Elena: We're out of time."
    )
    assert parse_dialogue_segments(text) == [
        (None, "The door creaked open."),
        ("KAI", "Stay behind me!"),
        ("ELENA", "We're out of time."),
    ]
    assert strip_speaker_labels(text) == "The door creaked open. Stay behind me! We're out of time."

    # Non-dialogue labels and URLs stay untouched
    plain = "Note: Check https://example.com at Scene 1: nothing changed."
    assert parse_dialogue_segments(plain) == [(None, plain)]


def test_build_production_cast_assigns_distinct_stable_voices() -> None:
    scenes = [
        {"narration": "KAI: Watch out! ELENA: I see it."},
        {"narration": "NARRATOR: Smoke rose. KAI: Run now!"},
    ]
    cast = build_production_cast(
        scenes,
        default_google_voice="Kore",
        selected_kokoro="af_bella",
        available_kokoro=("af_bella", "am_adam", "bf_emma", "bm_george"),
    )
    assert list(cast.keys()) == ["KAI", "ELENA"]
    assert cast["KAI"]["google_voice"] != "Kore"
    assert cast["ELENA"]["google_voice"] != cast["KAI"]["google_voice"]
    assert cast["KAI"]["kokoro_voice"] != "af_bella"
    assert cast["ELENA"]["kokoro_voice"] != cast["KAI"]["kokoro_voice"]
    assert cast["KAI"]["color_index"] != cast["ELENA"]["color_index"]


def test_stitch_wav_segments_resamples_and_adds_pause(tmp_path: Path) -> None:
    w1 = _tone_wav(tmp_path / "a.wav", rate=24000, seconds=0.2)
    w2 = _tone_wav(tmp_path / "b.wav", rate=16000, seconds=0.2, freq=660.0)
    out = stitch_wav_segments([w1, w2], tmp_path / "stitched.wav", pause_seconds=0.1)
    assert out.is_file()
    with wave.open(str(out), "rb") as handle:
        assert handle.getframerate() == 24000
        assert handle.getnchannels() == 1
        duration = handle.getnframes() / handle.getframerate()
    assert 0.48 <= duration <= 0.52


def test_captions_strip_speaker_tags_and_tint_active_speaker(tmp_path: Path) -> None:
    wav = _tone_wav(tmp_path / "dialog.wav", rate=24000, seconds=1.5)
    ass_path = write_scene_ass(
        "KAI: Don't move! ELENA: Too late.",
        tmp_path / "dialog.ass",
        duration=2.0,
        width=1280,
        height=720,
        wav_path=wav,
        speaker_colors={"KAI": 1, "ELENA": 2},
    )
    assert ass_path is not None
    content = ass_path.read_text(encoding="utf-8")
    assert "KAI:" not in content
    assert "ELENA:" not in content
    assert "&H00FFE066&" in content
    assert "&H008CA8FF&" in content
