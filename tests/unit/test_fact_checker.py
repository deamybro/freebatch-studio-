"""Unit tests for automated fact-checking, grounding citations, and sources export."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from app.fact_checker import (
    audit_script_locally,
    extract_grounding_sources,
    format_sources_txt,
    normalize_fact_check_report,
    write_sources_txt,
)
from app.google_ai import GoogleAIClient


def test_audit_script_locally_flags_numeric_claims() -> None:
    report = audit_script_locally(
        "Truck battery test",
        "Your truck spends 95% of its life parked. Studies show $12,000 savings since 2022.",
    )
    assert report["overall_status"] == "needs_review"
    assert report["grounded"] is False
    assert len(report["claims"]) >= 1

    fiction = audit_script_locally("Fantasy tale", "The silver knight walked into the silent mist.")
    assert fiction["overall_status"] == "fiction_or_opinion"
    assert fiction["claims"] == []


def test_extract_grounding_and_normalize_report(tmp_path: Path) -> None:
    response = {
        "candidates": [{
            "groundingMetadata": {
                "groundingChunks": [
                    {"web": {"title": "NOAA Climate", "uri": "https://www.noaa.gov/data"}},
                    {"web": {"title": "Duplicate", "uri": "https://www.noaa.gov/data"}},
                    {"web": {"title": "Bad scheme", "uri": "javascript:alert(1)"}},
                ],
            },
        }],
    }
    sources = extract_grounding_sources(response)
    assert sources == [{"title": "NOAA Climate", "url": "https://www.noaa.gov/data"}]

    raw = '```json\n{"overall_status":"verified","summary":"Checks out.","claims":[{"claim":"Earth orbits Sun","verdict":"verified","correction":"","evidence_note":"Basic astronomy"}]}\n```'
    report = normalize_fact_check_report(raw, sources=sources, grounded=True, model="gemini-test")
    assert report["overall_status"] == "verified"
    assert report["grounded"] is True
    assert len(report["sources"]) == 1

    txt = format_sources_txt(report, "Space Facts")
    assert "NOAA Climate: https://www.noaa.gov/data" in txt
    assert "[VERIFIED] Earth orbits Sun" in txt
    out = write_sources_txt(report, "Space Facts", tmp_path / "sources.txt")
    assert out is not None and out.is_file()


@pytest.mark.asyncio
async def test_google_ai_fact_check_uses_search_grounding_and_falls_back() -> None:
    seen_tools: list[bool] = []

    async def handler_grounded(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_tools.append("tools" in body)
        return httpx.Response(200, json={
            "candidates": [{
                "content": {"parts": [{"text": json.dumps({
                    "overall_status": "needs_review",
                    "summary": "One date needs nuance.",
                    "claims": [{
                        "claim": "Cicada 3301 started in 2012",
                        "verdict": "verified",
                        "correction": "",
                        "evidence_note": "First puzzle posted January 4, 2012.",
                    }],
                })}]},
                "groundingMetadata": {
                    "groundingChunks": [{"web": {"title": "Wikipedia", "uri": "https://en.wikipedia.org/wiki/Cicada_3301"}}],
                },
            }],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_grounded)) as client:
        google = GoogleAIClient("k", "planner", "tts", client=client)
        report = await google.fact_check_script(title="Cicada", script="Cicada 3301 started in 2012.")
    assert seen_tools == [True]
    assert report["grounded"] is True
    assert report["sources"][0]["title"] == "Wikipedia"

    # Fallback when grounding tool returns 400
    async def handler_fallback(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "tools" in body:
            return httpx.Response(400, json={"error": {"message": "tools unsupported"}})
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps({
                "overall_status": "verified",
                "summary": "Consistent.",
                "claims": [],
            })}]}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_fallback)) as client:
        google = GoogleAIClient("k", "planner", "tts", client=client)
        fallback = await google.fact_check_script(title="Test", script="Simple statement.")
    assert fallback["grounded"] is False
    assert fallback["overall_status"] == "verified"
