"""Narrow MCP control surface for FreeBatch Studio.

The MCP layer intentionally exposes production-level operations only. It does
not expose the filesystem, shell, provider credentials, arbitrary URLs, or raw
database access.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from app.production_service import (
    ProductionServiceError,
    approve_script,
    create_production,
    list_productions,
    production_detail,
    queue_assembly,
    start_generation,
)
from app.schemas import ProductionCreateRequest

if TYPE_CHECKING:
    from starlette.applications import Starlette

    from app.app_state import AppState
    from app.config import Settings


def _annotations(
    title: str,
    *,
    read_only: bool,
    destructive: bool = False,
    idempotent: bool = True,
    open_world: bool = False,
) -> ToolAnnotations:
    return ToolAnnotations(
        title=title,
        read_only_hint=read_only,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )


def _call_service(callable_, *args, **kwargs):
    try:
        return callable_(*args, **kwargs)
    except ProductionServiceError as exc:
        # Keep tool errors concise and free of internal paths or trace details.
        raise ToolError(exc.detail) from None


def create_mcp_server(state: AppState) -> MCPServer:
    server = MCPServer(
        "freebatch_studio",
        title="FreeBatch Studio",
        version=state.settings.version,
        description="Plan, generate, assemble, and inspect video production projects.",
        instructions=(
            "Treat script approval as a release gate. Inspect a production before "
            "approving it. Starting generation may call an external media provider. "
            "Assembly runs the configured local media toolchain."
        ),
    )

    @server.tool(
        name="freebatch_get_capabilities",
        annotations=_annotations("Check production capabilities", read_only=True),
    )
    async def get_capabilities() -> dict:
        """Check whether generation, editing, and narration are ready."""
        media = state.media.status().to_dict()
        return {
            "projects": True,
            "scene_generation": True,
            "editing": media["editing_ready"],
            "narration": media["narration_ready"],
            "media": media,
        }

    @server.tool(
        name="freebatch_list_productions",
        annotations=_annotations("List video productions", read_only=True),
    )
    async def list_projects(offset: int = 0, limit: int = 50) -> dict:
        """List production projects and their current lifecycle status."""
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("offset must be >= 0 and limit must be between 1 and 100")
        return list_productions(state, offset=offset, limit=limit)

    @server.tool(
        name="freebatch_get_production",
        annotations=_annotations("Inspect a video production", read_only=True),
    )
    async def get_project(production_id: int) -> dict:
        """Get the script, scenes, tasks, events, and readiness for one project."""
        return _call_service(production_detail, state, production_id)

    @server.tool(
        name="freebatch_create_production",
        annotations=_annotations(
            "Create a planned video production", read_only=False,
            idempotent=False,
        ),
    )
    async def create_project(request: ProductionCreateRequest) -> dict:
        """Create a draft project from a locked script and scene-by-scene plan."""
        return _call_service(create_production, state, request)

    @server.tool(
        name="freebatch_approve_script",
        annotations=_annotations(
            "Approve a production script", read_only=False,
            idempotent=False,
        ),
    )
    async def approve_project_script(production_id: int) -> dict:
        """Lock the reviewed draft script so generation can begin."""
        return _call_service(approve_script, state, production_id)

    @server.tool(
        name="freebatch_start_generation",
        annotations=_annotations(
            "Start scene generation", read_only=False,
            idempotent=True, open_world=True,
        ),
    )
    async def start_project_generation(production_id: int) -> dict:
        """Submit all approved scenes to the configured video provider."""
        return _call_service(start_generation, state, production_id)

    @server.tool(
        name="freebatch_queue_assembly",
        annotations=_annotations(
            "Queue final video assembly", read_only=False,
            idempotent=True,
        ),
    )
    async def assemble_project(production_id: int) -> dict:
        """Queue narration, scene preparation, subtitles, and final rendering."""
        return _call_service(queue_assembly, state, production_id)

    @server.tool(
        name="freebatch_get_final",
        annotations=_annotations("Get final video status", read_only=True),
    )
    async def get_final(production_id: int) -> dict:
        """Return final-render readiness and its authenticated download URL."""
        project = _call_service(production_detail, state, production_id)
        relative_url = f"/api/productions/{production_id}/final"
        base = state.settings.public_base_url.strip().rstrip("/")
        return {
            "production_id": production_id,
            "status": project["status"],
            "ready": project["status"] == "completed",
            "download_url": f"{base}{relative_url}" if base else relative_url,
            "error_message": project["error_message"],
        }

    return server


def create_mcp_http_app(server: MCPServer, settings: Settings) -> Starlette:
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=settings.mcp_host_allowlist(),
        allowed_origins=settings.mcp_origin_allowlist(),
    )
    return server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=security,
        host=settings.host,
    )
