"""Google AI production planning and narration tests (no live network)."""

from __future__ import annotations

import base64
import json
import wave

import httpx
import pytest

from app.google_ai import GoogleAIClient, GoogleAIError
from app.schemas import AutoProductionRequest
from app.script_timing import script_shots


def _plan() -> dict:
    return {
        "title": "The remembered rain",
        "brief": "A hopeful cinematic story.",
        "script": "The city had forgotten rain. One seed changed everything.",
        "aspect_ratio": "16:9",
        "resolution": "1080p",
        "fps": 24,
        "language": "en",
        "target_duration_seconds": 20,
        "scenes": [
            {
                "title": "The drought",
                "narration": "The city had forgotten rain.",
                "visual_prompt": "Wide cinematic view of a dry futuristic city at dawn",
                "duration_seconds": 10,
                "transition": "cut",
            },
            {
                "title": "The seed",
                "narration": "One seed changed everything.",
                "visual_prompt": "Close shot of a seed touching soil as rain begins",
                "duration_seconds": 10,
                "transition": "crossfade",
            },
        ],
    }


@pytest.mark.asyncio
async def test_plans_structured_production_and_keeps_key_in_header():
    seen = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [
                {"text": json.dumps(_plan())},
            ]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("secret-test-key", "planner", "tts", client=client)
        result = await google.plan_production(AutoProductionRequest(
            idea="A seed brings back rain", duration_seconds=20,
        ))
    assert result.title == "The remembered rain"
    assert len(result.scenes) == 2
    assert seen["key"] == "secret-test-key"
    assert "secret-test-key" not in seen["url"]


@pytest.mark.asyncio
async def test_planner_preview_uses_the_scene_narration_in_order():
    plan = _plan()
    plan["script"] = "An unrelated draft narration."
    plan["scenes"].insert(1, {
        "title": "Silent reaction",
        "narration": "",
        "visual_prompt": "Close-up of a child listening to the first drop.",
        "duration_seconds": 4,
    })

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompt = body["contents"][0]["parts"][0]["text"]
        assert "Visuals mode: stills" in prompt
        assert "show a specific problem or comparison" in prompt
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [
                {"thought": True, "text": "Drafting."},
                {"text": json.dumps(plan)},
            ]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("test-key", "planner", "tts", client=client)
        production = await google.plan_production(
            AutoProductionRequest(idea="A seed brings back rain", visuals_mode="stills"),
        )
    assert production.script == "The city had forgotten rain.\n\nOne seed changed everything."
    assert production.scenes[1].narration == ""


@pytest.mark.asyncio
async def test_planner_assigns_saved_cast_by_scene():
    plan = _plan()
    plan["scenes"][0]["character_reference_ids"] = []
    plan["scenes"][1]["character_reference_ids"] = [17, 26]
    cast = [
        {"id": 17, "name": "Amara", "appearance": "Gold eyes"},
        {"id": 26, "name": "Kofi", "appearance": "Silver coat"},
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompt = body["contents"][0]["parts"][0]["text"]
        assert '"name": "Amara"' in prompt and '"name": "Kofi"' in prompt
        schema = body["generationConfig"]["responseJsonSchema"]
        assert "character_reference_ids" in schema["properties"]["scenes"]["items"]["required"]
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(plan)}]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("test-key", "planner", "tts", client=client)
        result = await google.plan_production(
            AutoProductionRequest(idea="Amara and Kofi plant a seed"), cast=cast,
        )
    assert [scene.character_reference_ids for scene in result.scenes] == [[], [17, 26]]


@pytest.mark.asyncio
async def test_script_fit_preserves_spoken_words_across_planner_requests():
    paragraphs = [f"Part {number} " + "The rain falls quietly across the open street. " * 4 for number in range(1, 21)]
    prompts = [
        f"Rain inked in blue. Panel {number}. " + "Show the reflected skyline in detail. " * 70
        for number in range(1, 21)
    ]
    script = "# The Rain\n**VISUAL STYLE:** Hand-inked manhwa.\n" + "\n\n".join(
        f"**IMAGE PROMPT:** {prompt}\n**NARRATOR:**\n{paragraph}"
        for prompt, paragraph in zip(prompts, paragraphs, strict=True)
    )
    script += '\n**ON SCREEN:** One year earlier.\n**DIALOGUE — NARA:**\n"I am still here."'
    assert len(script) > 50_000
    batches = []

    async def handler(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["contents"][0]["parts"][0]["text"]
        assert "new step or section" in prompt
        shots = json.loads(prompt.rsplit("\nShots: ", 1)[1])
        batches.append(shots)
        visuals = [{
            "shot_number": shot["shot_number"], "title": "Rain", "visual_prompt": "A rainy street",
            "negative_prompt": "",
            "transition": "slide_left" if shot["shot_number"] == 19 else "cut",
            "narration": "Rewritten by the planner.",
        } for shot in shots]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps({
            "title": "The Rain", "brief": "A mystery", "scenes": visuals,
        })}]}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("test-key", "planner", "tts", client=client)
        production = await google.plan_production(AutoProductionRequest(
            script=script, fit_script=True, edit_style="explainer",
        ))

    assert len(batches) > 1
    assert production.target_duration_seconds > 90
    assert all("Hand-inked manhwa." in scene.visual_prompt for scene in production.scenes)
    assert production.scenes[0].visual_prompt.startswith("Rain inked in blue.")
    assert any(scene.visual_prompt.startswith(prompts[-1].strip()) for scene in production.scenes)
    assert production.scenes[18].transition == "slide_left"
    assert production.script.split() == (" ".join(paragraphs) + ' "I am still here."').split()
    assert [scene.narration for scene in production.scenes] == [shot.narration for shot in script_shots(script)]


@pytest.mark.asyncio
async def test_saves_narration_atomically(tmp_path):
    samples = b"\x01\x00" * 64

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/interactions")
        payload = json.loads(request.content)
        spoken = payload["input"][0]["content"][0]
        assert spoken["text"] == "Hello"
        assert spoken["annotations"][0]["style"] == "Warm and calm"
        return httpx.Response(200, json={
            "status": "completed",
            "steps": [{"type": "model_output", "content": [{
                "type": "audio", "mime_type": "audio/L16;rate=24000",
                "data": base64.b64encode(samples).decode(),
            }]}],
        })

    destination = tmp_path / "narration.wav"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("key", "planner", "gemini-3.8-flash-lite-tts", client=client)
        await google.synthesize_narration("Hello", destination, style="Warm and calm")
    with wave.open(str(destination), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.readframes(wav.getnframes()) == samples
    assert not destination.with_suffix(".wav.part").exists()


@pytest.mark.asyncio
async def test_auth_failure_is_sanitized():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": "bad secret key"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("do-not-leak", "planner", "tts", client=client)
        with pytest.raises(GoogleAIError) as caught:
            await google.verify()
    assert "do-not-leak" not in str(caught.value)
    assert "bad secret key" not in str(caught.value)


@pytest.mark.asyncio
async def test_falls_back_when_primary_model_is_unavailable(monkeypatch):
    monkeypatch.setattr("app.google_ai.asyncio.sleep", lambda delay: _no_wait())
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "/planner:" in str(request.url):
            return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "ready"}]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient(
            "key", "planner", "tts", client=client,
            planning_fallback_model="fallback",
        )
        result = await google.verify()
    assert result["model"] == "fallback"
    assert any("/fallback:" in url for url in seen)


@pytest.mark.asyncio
async def test_falls_back_on_429_rate_limit(monkeypatch):
    monkeypatch.setattr("app.google_ai.asyncio.sleep", lambda delay: _no_wait())
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "/planner:" in str(request.url):
            return httpx.Response(429, headers={"retry-after": "30"}, json={"error": {"status": "RESOURCE_EXHAUSTED"}})
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(_plan())}]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient(
            "key", "planner", "tts", client=client,
            planning_fallback_model="fallback",
        )
        result = await google.plan_production(AutoProductionRequest(
            idea="A seed brings back rain", duration_seconds=20,
        ))
    assert result.title == "The remembered rain"
    assert any("/fallback:" in url for url in seen)


@pytest.mark.asyncio
async def test_plan_accepts_cast_even_if_scenes_omit_cast_ids():
    plan = _plan()
    plan["scenes"][0]["character_reference_ids"] = []
    plan["scenes"][1]["character_reference_ids"] = []
    cast = [{"id": 17, "name": "Amara", "appearance": "Gold eyes"}]

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(plan)}]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("test-key", "planner", "tts", client=client)
        result = await google.plan_production(
            AutoProductionRequest(idea="Rain over an empty city"), cast=cast,
        )
    assert len(result.scenes) == 2


async def _no_wait():
    return None


def test_script_shots_snappy_mode_splits_into_short_beats():
    script = (
        "First shot races into the storm without warning. "
        "Second beat reveals the hidden map inside the iron box. "
        "Third beat forces every rival captain to draw steel at midnight."
    )
    default_shots = script_shots(script, snappy=False)
    snappy_shots = script_shots(script, snappy=True)
    assert len(snappy_shots) >= len(default_shots)
    assert all(len(shot.narration.split()) <= 11 for shot in snappy_shots)
    assert all(shot.duration_seconds >= 2 for shot in snappy_shots)


@pytest.mark.asyncio
async def test_plan_production_includes_style_preset_and_stills_pacing():
    captured: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(_plan())}]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        google = GoogleAIClient("test-key", "planner", "tts", client=client)
        result = await google.plan_production(
            AutoProductionRequest(
                idea="A lone knight challenges the sky tower",
                visuals_mode="stills",
                style_preset="anime_story",
                snappy_pacing=True,
            ),
            cast=[{"id": 1, "name": "Kael", "appearance": "Scarlet scarf"}],
        )
    assert len(result.scenes) == 2
    assert "Original Illustrated Series (Anime / Manhwa)" in captured[0]
    assert "Never use the word \\\"recap\\\"" in captured[0] or "recap" in captured[0].lower()
    assert "2-4 seconds" in captured[0]
