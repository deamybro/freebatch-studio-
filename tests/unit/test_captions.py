"""Unit tests for ASS word-highlighted subtitle generation."""

from __future__ import annotations

import array
import wave
from pathlib import Path

from app.captions import ass_timestamp, scene_ass_events, speech_bounds, write_scene_ass


def _write_pcm_wav(path: Path, segments: list[tuple[float, int]], rate: int = 16000) -> Path:
    samples = array.array("h")
    for seconds, amp in segments:
        count = max(1, round(seconds * rate))
        samples.extend([amp if i % 2 == 0 else -amp for i in range(count)])
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())
    return path


def test_ass_timestamp_formats_centiseconds():
    assert ass_timestamp(0.0) == "0:00:00.00"
    assert ass_timestamp(-0.5) == "0:00:00.00"
    assert ass_timestamp(65.254) == "0:01:05.25"
    assert ass_timestamp(3661.5) == "1:01:01.50"


def test_speech_bounds_detects_active_pcm_window(tmp_path):
    wav_path = _write_pcm_wav(
        tmp_path / "speech.wav",
        [(0.3, 0), (0.6, 10000), (0.3, 0)],
    )
    start, end = speech_bounds(wav_path, 2.0)
    assert 0.25 <= start <= 0.35
    assert 0.85 <= end <= 1.0
    assert speech_bounds(None, 2.5) == (0.0, 2.5)


def test_scene_ass_events_highlights_active_word_in_gold():
    events = scene_ass_events("One two three four.", 0.0, 0.0, 2.0)
    assert len(events) == 4
    assert all(line.startswith("Dialogue: 0,") for line in events)
    assert any(r"{\c&H0000D7FF&}ONE{\c&H00FFFFFF&} TWO THREE FOUR." in line for line in events)
    assert any(r"ONE {\c&H0000D7FF&}TWO{\c&H00FFFFFF&} THREE FOUR." in line for line in events)
    assert scene_ass_events("   ", 0.0, 0.0, 2.0) == []


def test_write_scene_ass_creates_styled_subtitles(tmp_path):
    wav_path = _write_pcm_wav(tmp_path / "voice.wav", [(0.1, 0), (0.9, 9000), (0.1, 0)])
    out = write_scene_ass(
        "She drew the blade.",
        tmp_path / "captions.ass",
        2.0,
        1280,
        720,
        wav_path=wav_path,
    )
    assert out is not None and out.is_file()
    content = out.read_text(encoding="utf-8")
    assert "PlayResX: 1280" in content
    assert "PlayResY: 720" in content
    assert "Dialogue: 0," in content
    assert r"{\c&H0000D7FF&}" in content
    assert write_scene_ass("   ", tmp_path / "empty.ass", 2.0, 1280, 720) is None


def test_anime_accent_caption_style_compact_caps_gold_highlight(tmp_path):
    out = write_scene_ass(
        "Going to be the eighth.",
        tmp_path / "anime.ass",
        2.4,
        1280,
        720,
        caption_style="anime_accent",
    )
    assert out is not None and out.is_file()
    content = out.read_text(encoding="utf-8")
    assert "Style: Default,Arial,32," in content
    assert "GOING TO BE THE" in content
    assert r"{\c&H0000D7FF&}" in content


def test_vertical_shorts_uses_safe_zone_margin_and_shorts_clean(tmp_path):
    out = write_scene_ass(
        "Your truck spends 95% parked.",
        tmp_path / "short.ass",
        3.0,
        1080,
        1920,
        caption_style="shorts_clean",
    )
    assert out is not None and out.is_file()
    content = out.read_text(encoding="utf-8")
    # 27% of 1920 = 518 px bottom safe zone so Shorts UI never covers captions
    assert ",518,1\n" in content
    assert "YOUR TRUCK SPENDS" in content
