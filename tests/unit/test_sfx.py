"""Unit tests for procedural SFX synthesis and cue selection."""

from __future__ import annotations

import array
import wave
from pathlib import Path

import pytest
from app.sfx import SAMPLE_RATE, VALID_SFX, ensure_sfx_file, select_scene_sfx


@pytest.mark.parametrize("kind", sorted(VALID_SFX))
def test_ensure_sfx_file_generates_valid_pcm_wav(tmp_path: Path, kind: str) -> None:
    path = ensure_sfx_file(kind, tmp_path)
    assert path.is_file()
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == SAMPLE_RATE
        frames = handle.getnframes()
        assert frames > int(SAMPLE_RATE * 0.05)
        samples = array.array("h")
        samples.frombytes(handle.readframes(frames))
    assert max(abs(s) for s in samples) > 5000
    # Reuses cached file cleanly
    mtime = path.stat().st_mtime_ns
    assert ensure_sfx_file(kind, tmp_path).stat().st_mtime_ns == mtime


def test_ensure_sfx_rejects_unknown_kind(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported SFX"):
        ensure_sfx_file("airhorn", tmp_path)


def test_select_scene_sfx_choreography() -> None:
    hook = select_scene_sfx(0, transition="cut", narration="Run.", duration=2.5)
    assert hook is not None and hook.kind == "impact"

    slide = select_scene_sfx(2, transition="slide_left", narration="Next beat.", duration=3.0)
    assert slide is not None and slide.kind == "whoosh"

    dip = select_scene_sfx(3, transition="dip_to_black", narration="Darkness.", duration=3.0)
    assert dip is not None and dip.kind == "riser"
    assert dip.offset_seconds == pytest.approx(2.15, abs=0.01)

    # Does not stack impact right after impact
    after_impact = select_scene_sfx(
        4, transition="cut", narration="Suddenly it shattered!", duration=2.5, previous_sfx="impact",
    )
    assert after_impact is None or after_impact.kind != "impact"

    drama = select_scene_sfx(
        4, transition="cut", narration="Suddenly it shattered!", duration=2.5, previous_sfx=None,
        style_preset="anime_story",
    )
    assert drama is not None and drama.kind == "impact"

    # Subtle kinetic tick spaced cleanly on still cuts
    tick = select_scene_sfx(1, transition="cut", narration="He kept walking.", duration=2.5, previous_sfx=None)
    assert tick is not None and tick.kind == "snap"
    quiet = select_scene_sfx(2, transition="cut", narration="The rain fell.", duration=2.5, previous_sfx="snap")
    assert quiet is None

    # Style-matched cues from reference breakdowns
    cartoon_open = select_scene_sfx(
        0, transition="cut", narration="It is late.", duration=2.5, style_preset="cartoon_explainer",
    )
    assert cartoon_open is not None and cartoon_open.kind == "snap"
    panel_glide = select_scene_sfx(
        2, transition="cut", narration="Next panel.", duration=2.5, style_preset="panel_scroll",
    )
    assert panel_glide is not None and panel_glide.kind == "whoosh"
    doc_open = select_scene_sfx(
        0, transition="cut", narration="January fourth.", duration=5.0, style_preset="atmospheric_doc",
    )
    assert doc_open is not None and doc_open.kind == "impact"
    doc_calm = select_scene_sfx(
        1, transition="cut", narration="Quiet archive.", duration=5.0, style_preset="atmospheric_doc",
    )
    assert doc_calm is None
