"""Unit tests for the automated 30 fps stickman explainer engine and planner."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from app.explainer_studio import (
    build_brand_tiles,
    build_scene_from_spec,
    make_paper_background,
    parse_color,
    render_explainer_production,
)
from app.google_ai import GoogleAIClient
from app.media_toolchain import _prefer_bundled
from app.music import ensure_music_bed
from app.production_service import approve_script, create_production, start_generation
from app.schemas import AutoProductionRequest


def test_parse_color_and_all_scene_kinds_render_frames() -> None:
    assert parse_color("#2563eb") == (37, 99, 235)
    assert parse_color("green") == (22, 163, 74)
    assert parse_color([10, 20, 30]) == (10, 20, 30)

    tiles, order, symbols = build_brand_tiles([
        {"key": "chrome", "label": "Chrome", "color": "#2563eb", "symbol": "phone"},
        {"key": "firefox", "label": "Firefox", "color": "#f59e0b", "symbol": "battery"},
        {"key": "which", "label": "Which?", "color": "#16a34a", "symbol": "question"},
    ])
    bg = make_paper_background(1280, 720)
    specs = [
        {"kind": "carousel", "start_key": "chrome", "end_key": "firefox"},
        {"kind": "hero_phone", "brand_key": "chrome", "subtitle": "Fast but hungry"},
        {"kind": "stickman", "brand_key": "chrome", "pose": "think", "lines": ["how much", "RAM?"], "accent_word": "RAM", "icon": "warning"},
        {"kind": "bar_chart", "brand_key": "firefox", "title": "Idle RAM", "rows": [{"label": "Chrome", "value": 1200, "display": "1.2 GB", "color": "blue"}]},
        {"kind": "teardown", "brand_key": "firefox", "title": "Firefox, inside", "callouts": [{"part": "Ad blocker", "badge": "built in", "color": "green"}]},
        {"kind": "timeline", "brand_key": "chrome", "title": "Updates", "today": 2026.5, "bars": [{"label": "Chrome", "start": 2022, "end": 2030, "tag": "8 yrs", "color": "blue", "dotted": True}]},
        {"kind": "verdict", "brand_key": "which", "title": "Verdict", "tiers": [{"pill": "Best", "body": "Firefox", "color": "green"}]},
        {"kind": "unknown_kind", "brand_key": "chrome"},  # safe fallback
    ]
    for idx, spec in enumerate(specs):
        sc = build_scene_from_spec(f"s_{idx}", spec, "Sample narration line.", tiles, order, symbols)
        out = sc.renderer(bg.copy(), 1.2, 4.0, 0.5)
        assert out.size == (1280, 720)


@pytest.mark.asyncio
async def test_google_ai_plan_explainer_returns_validated_production() -> None:
    payload = {
        "title": "Which Browser Saves the Most RAM?",
        "brief": "Compare memory use across browsers.",
        "brands": [
            {"key": "chrome", "label": "Chrome", "color": "#2563eb", "symbol": "phone"},
            {"key": "firefox", "label": "Firefox", "color": "#f59e0b", "symbol": "phone"},
            {"key": "which", "label": "Which?", "color": "#16a34a", "symbol": "question"},
        ],
        "scenes": [
            {"title": "Intro", "narration": "Chrome. Every browser claims to be light.", "duration_seconds": 4.0, "brand_key": "chrome", "kind": "carousel", "spec_json": json.dumps({"start_key": "chrome", "end_key": "firefox"})},
            {"title": "RAM", "narration": "Let's compare typical RAM.", "duration_seconds": 6.0, "brand_key": "chrome", "kind": "bar_chart", "spec_json": json.dumps({"title": "Typical RAM", "rows": [{"label": "Chrome", "value": 1200, "display": "1.2 GB", "color": "#2563eb"}]})},
            {"title": "Question", "narration": "So why does it spike?", "duration_seconds": 4.0, "brand_key": "firefox", "kind": "stickman", "spec_json": json.dumps({"pose": "think", "lines": ["why does RAM", "spike?"], "accent_word": "RAM"})},
            {"title": "Timeline", "narration": "Track the releases.", "duration_seconds": 5.0, "brand_key": "chrome", "kind": "timeline", "spec_json": json.dumps({"title": "History", "today": 2026.5, "bars": [{"label": "Firefox", "start": 2022, "end": 2030, "tag": "8 yrs", "color": "#f59e0b"}]})},
            {"title": "Verdict", "narration": "Here is our read.", "duration_seconds": 5.0, "brand_key": "which", "kind": "verdict", "spec_json": json.dumps({"title": "Our read", "tiers": [{"pill": "Lightest", "body": "Firefox", "color": "#16a34a"}]})},
        ],
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("test-key", "planner", "tts", client=client)
        prod, spec_json = await google.plan_explainer(
            AutoProductionRequest(idea="Which browser saves the most RAM?", render_engine="explainer", duration_seconds=60)
        )
    assert prod.render_engine == "explainer"
    assert prod.fps == 30
    assert len(prod.scenes) == 5
    parsed_spec = json.loads(spec_json)
    assert len(parsed_spec["brands"]) == 3


def test_start_generation_skips_remote_batch_for_explainer(db) -> None:
    fake_media = SimpleNamespace(
        kokoro_voices=(),
        status=lambda: SimpleNamespace(to_dict=lambda: {"editing_ready": True, "narration_ready": True}),
    )
    state = SimpleNamespace(
        db=db, media=fake_media, runtime=SimpleNamespace(),
        providers={}, reference_storage=SimpleNamespace(configured=False),
    )
    from app.schemas import ProductionCreateRequest

    payload = ProductionCreateRequest(
        title="Test Explainer",
        brief="Brief",
        script="Line one.",
        render_engine="explainer",
        explainer_spec=json.dumps({"brands": [{"key": "a", "label": "A", "color": "#2563eb"}]}),
        fps=30,
        scenes=[{"title": "S1", "narration": "Line one.", "visual_prompt": json.dumps({"kind": "stickman", "brand_key": "a"}), "duration_seconds": 4.0}],
    )
    created = create_production(state, payload)
    approve_script(state, created["id"])
    started = start_generation(state, created["id"])
    assert started["status"] == "ready_to_assemble"
    assert started["generation_batch_id"] is None
    assert all(s["status"] == "completed" for s in started["scenes"])


@pytest.mark.asyncio
async def test_render_explainer_production_smoke(tmp_path: Path) -> None:
    ffmpeg = _prefer_bundled("ffmpeg", "ffmpeg.exe")
    bed = ensure_music_bed("explainer", tmp_path / "music")
    out = tmp_path / "final.mp4"
    await render_explainer_production(
        [
            ({"title": "Intro", "narration": "", "visual_prompt": json.dumps({"kind": "carousel", "start_key": "a", "end_key": "b"})}, 1.0, None),
            ({"title": "Chart", "narration": "", "visual_prompt": json.dumps({"kind": "bar_chart", "brand_key": "b", "title": "Score", "rows": [{"label": "A", "value": 10, "display": "10", "color": "#2563eb"}]})}, 1.0, None),
        ],
        {"brands": [{"key": "a", "label": "Alpha", "color": "#2563eb"}, {"key": "b", "label": "Beta", "color": "#16a34a"}]},
        out,
        ffmpeg,
        tmp_path / "work",
        target_width=1280,
        target_height=720,
        fps=30,
        sfx_enabled=True,
        music_path=bed,
        music_volume=0.12,
    )
    assert out.is_file() and out.stat().st_size > 10_000
