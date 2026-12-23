"""Unit tests for deterministic Pillow HUD overlays and explainer data slides."""

from __future__ import annotations

from pathlib import Path

from app.captions import write_scene_ass
from app.cards import (
    ChartBar,
    extract_hud_spec,
    render_explainer_card,
    render_hud_overlay,
    strip_hud_tags,
)
from PIL import Image


def test_extract_and_strip_hud_tags() -> None:
    spec = extract_hud_spec("[SYSTEM: Aria Vance | 2%]")
    assert spec is not None
    assert spec.badge == "SYSTEM"
    assert spec.headline == "Aria Vance"
    assert spec.highlight == "2%"
    assert strip_hud_tags("[CHAPTER: Day 30] Ten thousand dollars says she fails.") == (
        "Ten thousand dollars says she fails."
    )
    assert extract_hud_spec("Regular scene title", "No bracket markers here.") is None


def test_render_hud_overlay_and_explainer_card(tmp_path: Path) -> None:
    src = tmp_path / "base.png"
    Image.new("RGB", (1280, 720), (30, 42, 68)).save(src)
    hud_out = render_hud_overlay(src, tmp_path / "hud.png", extract_hud_spec("[TRUTH: Spoken out loud | 2%]"))
    assert hud_out.is_file()
    with Image.open(hud_out) as im:
        assert im.size == (1280, 720)
        # Ensure pixels in the HUD box changed from the uniform base color
        assert im.getpixel((90, 80)) != (30, 42, 68)

    chart_out = render_explainer_card(
        tmp_path / "chart.png",
        1280,
        720,
        title="Intel Macs: last macOS is Tahoe",
        accent_word="Tahoe",
        chapter="Apple",
        bars=[
            ChartBar("ASUS", 15.6, "15.6%", (28, 36, 48)),
            ChartBar("Apple", 17.4, "17.4%", (100, 116, 139)),
            ChartBar("HP", 25.6, "25.6%", (37, 99, 235)),
        ],
        footnote="Sample comparison · verified test data",
    )
    assert chart_out.is_file()
    with Image.open(chart_out) as im:
        assert im.size == (1280, 720)


def test_cinematic_caption_style_sentence_case_and_strips_hud(tmp_path: Path) -> None:
    ass_path = write_scene_ass(
        "[SYSTEM: Truth | 2%] Ten thousand dollars says she fails.",
        tmp_path / "cine.ass",
        duration=3.5,
        width=1280,
        height=720,
        caption_style="cinematic",
    )
    assert ass_path is not None
    content = ass_path.read_text(encoding="utf-8")
    assert "SYSTEM" not in content
    assert "Ten thousand dollars says she fails." in content
    assert "TEN THOUSAND" not in content


def test_callout_pill_badge_extracts_strips_and_renders(tmp_path: Path) -> None:
    spec = extract_hud_spec("[CALLOUT: Palmetto Bug | Bug] Why they climb drains.")
    assert spec is not None
    assert spec.badge == "CALLOUT"
    assert spec.accent == "callout"
    assert spec.headline == "Palmetto Bug"
    assert spec.highlight == "Bug"
    assert strip_hud_tags("[CALLOUT: Once a Week | Week] Pour water down the drain.") == (
        "Pour water down the drain."
    )
    out = tmp_path / "callout.png"
    from app.cards import render_hud_layer

    render_hud_layer(out, 1280, 720, spec)
    assert out.is_file()
    with Image.open(out) as im:
        assert im.size == (1280, 720)
        assert im.mode == "RGBA"
        # Pill sits in upper-left with opaque white fill
        assert im.getpixel((110, 62))[3] > 200


def test_new_reference_overlays_stat_lower_evidence_source(tmp_path: Path) -> None:
    from app.cards import render_hud_layer

    cases = (
        ("[STAT: 13,000 meters = 8.08 miles]", "stat", (640, 540)),
        ("[LOWER: Nate Krieger | Producer, Vox]", "lower", (120, 540)),
        ("[EVIDENCE: 04 Jan 2012 | There is a message hidden.]", "evidence", (120, 120)),
        ("[SOURCE: Archive Press | Highlighted historical quote]", "source", (900, 100)),
    )
    for tag, accent, probe_xy in cases:
        spec = extract_hud_spec(tag)
        assert spec is not None and spec.accent == accent
        assert strip_hud_tags(f"{tag} Spoken narration.") == "Spoken narration."
        dest = tmp_path / f"{accent}.png"
        render_hud_layer(dest, 1280, 720, spec)
        with Image.open(dest) as im:
            assert im.size == (1280, 720)
            assert im.getpixel(probe_xy)[3] > 150
