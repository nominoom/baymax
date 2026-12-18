"""MCP (Model Context Protocol) Client for Baymax — stdio & HTTP tool discovery + safe TOOL_REGISTRY mapping.

Security guarantees:
- Discovered MCP tools default to the Protected permission tier until the user explicitly marks the server `trusted=True`.
- All MCP tool executions run through Baymax's standard approval, audit log, parameter-hash, and Emergency STOP pipeline.
- All MCP tool outputs are prefixed `mcp.` so `is_untrusted_data_tool("mcp.*")` wraps them in `<untrusted_external_data>` and taints the task.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from backend.core.config import logger
from backend.db.database import McpServerConfig, utc_now


class McpDynamicInput(BaseModel):
    model_config = ConfigDict(extra="allow")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", (text or "").strip().lower()).strip("_") or "tool"


async def _rpc_http(url: str, method: str, params: Dict[str, Any], timeout: float = 15.0) -> Dict[str, Any]:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=payload, headers={"Content-Type": "application/json"})
        if resp.status_code != 200:
            raise RuntimeError(f"MCP HTTP server returned {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
    if "error" in data and data["error"]:
        raise RuntimeError(f"MCP error: {data['error']}")
    return data.get("result") or {}


async def _rpc_stdio(
    command: str,
    args: List[str],
    method: str,
    params: Dict[str, Any],
    timeout: float = 15.0,
) -> Dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        command,
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n"
        stdout, stderr = await asyncio.wait_for(proc.communicate(req.encode("utf-8")), timeout=timeout)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
    line = (stdout.decode("utf-8", errors="replace").strip().splitlines() or ["{}"])[-1]
    data = json.loads(line)
    if "error" in data and data["error"]:
        raise RuntimeError(f"MCP stdio error: {data['error']}")
    return data.get("result") or {}


async def discover_mcp_server_tools(server: McpServerConfig) -> List[Dict[str, Any]]:
    """Call `tools/list` on a configured stdio or HTTP MCP server."""
    transport = (server.transport or "http").strip().lower()
    if transport == "http":
        res = await _rpc_http(server.command_or_url, "tools/list", {})
    elif transport == "stdio":
        try:
            args = json.loads(server.args_json or "[]")
        except Exception:
            args = []
        res = await _rpc_stdio(server.command_or_url, list(args), "tools/list", {})
    else:
        raise ValueError(f"Unsupported MCP transport: {transport}")

    tools = res.get("tools") if isinstance(res, dict) else []
    return [t for t in (tools or []) if isinstance(t, dict) and t.get("name")]


async def call_mcp_server_tool(
    server: McpServerConfig,
    tool_name: str,
    arguments: Dict[str, Any],
) -> Dict[str, Any]:
    """Call `tools/call` on a configured MCP server."""
    transport = (server.transport or "http").strip().lower()
    params = {"name": tool_name, "arguments": arguments}
    if transport == "http":
        res = await _rpc_http(server.command_or_url, "tools/call", params)
    elif transport == "stdio":
        try:
            args = json.loads(server.args_json or "[]")
        except Exception:
            args = []
        res = await _rpc_stdio(server.command_or_url, list(args), "tools/call", params)
    else:
        raise ValueError(f"Unsupported MCP transport: {transport}")
    return {"mcp_server": server.name, "tool": tool_name, "result_untrusted": res}


def register_mcp_tools_in_registry(db: Session) -> List[str]:
    """Sync all enabled MCP servers' discovered tools into TOOL_REGISTRY.

    Default tier is Protected unless `server.trusted == True` (then Managed).
    """
    from backend.agents.tools import TOOL_REGISTRY, ToolDefinition, invalidate_tool_schema_cache

    # Remove stale mcp.* tools before re-registering
    stale = [tid for tid in list(TOOL_REGISTRY.keys()) if tid.startswith("mcp.")]
    for tid in stale:
        TOOL_REGISTRY.pop(tid, None)

    registered: List[str] = []
    servers = db.query(McpServerConfig).filter(McpServerConfig.enabled == True).all()
    for srv in servers:
        try:
            tools_list = json.loads(srv.discovered_tools_json or "[]")
        except Exception:
            tools_list = []
        srv_slug = _slug(srv.name)
        tier = "managed" if bool(srv.trusted) else "protected"

        for t in tools_list:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            raw_name = str(t["name"])
            tid = f"mcp.{srv_slug}.{_slug(raw_name)}"
            desc = str(t.get("description") or f"MCP tool '{raw_name}' on server '{srv.name}'.")

            def _make_handler(server_id: str, target_tool: str):
                async def _handler(params: Dict[str, Any], _db: Any = None) -> Dict[str, Any]:
                    from backend.db.database import SessionLocal

                    with SessionLocal() as sdb:
                        srow = sdb.query(McpServerConfig).filter(McpServerConfig.id == server_id).first()
                        if not srow or not srow.enabled:
                            raise PermissionError(f"MCP server '{server_id}' is disabled or removed.")
                        return await call_mcp_server_tool(srow, target_tool, params)

                return _handler

            TOOL_REGISTRY[tid] = ToolDefinition(
                id=tid,
                name=f"MCP: {srv.name} / {raw_name}",
                description=(
                    f"{desc} [MCP server: {srv.name}; tier: {tier}; output treated as untrusted external data.]"
                ),
                permission_level=tier,
                input_model=McpDynamicInput,
                output_schema={"mcp_server": "str", "tool": "str", "result_untrusted": "any"},
                handler=_make_handler(srv.id, raw_name),
                side_effect_class="external_write" if not srv.trusted else "read_only",
                timeout_seconds=20,
                retry_eligible=False,
            )
            registered.append(tid)

    invalidate_tool_schema_cache()
    return registered
