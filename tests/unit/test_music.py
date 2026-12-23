"""Unit tests for procedural ambient music beds."""

from __future__ import annotations

import array
import wave
from pathlib import Path

import pytest
from app.music import SAMPLE_RATE, ensure_music_bed, resolve_music_style


def test_resolve_music_style_mapping() -> None:
    assert resolve_music_style("auto", "cartoon_explainer") == "explainer"
    assert resolve_music_style("auto", "editorial_doc") == "explainer"
    assert resolve_music_style("auto", "atmospheric_doc") == "mystery"
    assert resolve_music_style("auto", "shorts_viral") == "tension"
    assert resolve_music_style("auto", "anime_story") == "drama"
    assert resolve_music_style("auto", "panel_scroll") == "drama"
    assert resolve_music_style("tension", "cartoon_explainer") == "tension"
    assert resolve_music_style("none", "anime_story") is None


@pytest.mark.parametrize("style", ["drama", "explainer", "tension", "mystery"])
def test_ensure_music_bed_creates_loopable_stereo_wav(tmp_path: Path, style: str) -> None:
    path = ensure_music_bed(style, tmp_path)
    assert path.is_file()
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 2
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == SAMPLE_RATE
        frames = handle.getnframes()
        assert frames >= SAMPLE_RATE * 10
        samples = array.array("h")
        samples.frombytes(handle.readframes(frames))
    assert max(abs(s) for s in samples) > 5000
    mtime = path.stat().st_mtime_ns
    assert ensure_music_bed(style, tmp_path).stat().st_mtime_ns == mtime


def test_ensure_music_bed_rejects_unknown_style(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported music style"):
        ensure_music_bed("metal", tmp_path)
