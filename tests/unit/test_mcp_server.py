"""MCP surface tests use the official in-memory client."""

from __future__ import annotations

import json

import pytest
from app.app_state import AppState
from app.mcp_server import create_mcp_server
from mcp import Client


def _tool_json(result) -> dict:
    if result.structured_content:
        return result.structured_content
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_mcp_tools_are_narrow_and_annotated(settings):
    state = AppState(settings)
    server = create_mcp_server(state)

    async with Client(server) as client:
        result = await client.list_tools()

    tools = {tool.name: tool for tool in result.tools}
    assert set(tools) == {
        "freebatch_get_capabilities",
        "freebatch_list_productions",
        "freebatch_get_production",
        "freebatch_create_production",
        "freebatch_approve_script",
        "freebatch_start_generation",
        "freebatch_queue_assembly",
        "freebatch_get_final",
    }
    assert tools["freebatch_get_production"].annotations.read_only_hint is True
    generation = tools["freebatch_start_generation"].annotations
    assert generation.read_only_hint is False
    assert generation.open_world_hint is True
    assert generation.destructive_hint is False


@pytest.mark.asyncio
async def test_mcp_can_create_and_read_production(settings):
    state = AppState(settings)
    server = create_mcp_server(state)
    request = {
        "request": {
            "title": "MCP test film",
            "brief": "A compact test",
            "script": "A new signal appears.",
            "aspect_ratio": "16:9",
            "resolution": "720p",
            "fps": 24,
            "language": "en",
            "scenes": [
                {
                    "title": "Signal",
                    "narration": "A new signal appears.",
                    "visual_prompt": "A blue radio signal crosses a dark observatory",
                    "duration_seconds": 5,
                    "transition": "cut",
                }
            ],
        }
    }

    async with Client(server) as client:
        created = await client.call_tool("freebatch_create_production", request)
        assert created.is_error is False
        project = _tool_json(created)
        fetched = await client.call_tool(
            "freebatch_get_production", {"production_id": project["id"]},
        )

    assert fetched.is_error is False
    fetched_project = _tool_json(fetched)
    assert fetched_project["title"] == "MCP test film"
    assert fetched_project["status"] == "draft"
    assert len(fetched_project["scenes"]) == 1


@pytest.mark.asyncio
async def test_mcp_rejects_generation_before_approval(settings):
    state = AppState(settings)
    project_id = state.db.create_production(
        "Draft", None, "16:9", "720p", 24, "en", None, 5,
        "Draft narration",
        [{"visual_prompt": "A clear cinematic landscape", "duration_seconds": 5}],
    )
    server = create_mcp_server(state)

    async with Client(server) as client:
        result = await client.call_tool(
            "freebatch_start_generation", {"production_id": project_id},
        )

    assert result.is_error is True
    assert "approve the script" in result.content[0].text.lower()
