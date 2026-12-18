"""MCP Server Management & Discovery Router."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import McpServerConfig, get_db
from backend.integrations.mcp_client import (
    discover_mcp_server_tools,
    register_mcp_tools_in_registry,
)

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


class McpServerCreateRequest(BaseModel):
    name: str
    transport: str = "http"  # http | stdio
    command_or_url: str
    args: List[str] = []
    trusted: bool = False
    enabled: bool = True


class McpServerUpdateRequest(BaseModel):
    name: Optional[str] = None
    command_or_url: Optional[str] = None
    args: Optional[List[str]] = None
    trusted: Optional[bool] = None
    enabled: Optional[bool] = None


def _serialize_mcp(s: McpServerConfig) -> Dict[str, Any]:
    try:
        args = json.loads(s.args_json or "[]")
    except Exception:
        args = []
    try:
        tools = json.loads(s.discovered_tools_json or "[]")
    except Exception:
        tools = []
    return {
        "id": s.id,
        "name": s.name,
        "transport": s.transport,
        "command_or_url": s.command_or_url,
        "args": args,
        "trusted": bool(s.trusted),
        "enabled": bool(s.enabled),
        "discovered_tools": tools,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


@router.get("/servers")
async def list_mcp_servers(db: Session = Depends(get_db)):
    rows = db.query(McpServerConfig).order_by(McpServerConfig.created_at.desc()).all()
    return {"servers": [_serialize_mcp(r) for r in rows]}


@router.post("/servers")
async def create_mcp_server(req: McpServerCreateRequest, db: Session = Depends(get_db)):
    tr = req.transport.strip().lower()
    if tr not in ("http", "stdio"):
        raise HTTPException(status_code=400, detail="transport must be 'http' or 'stdio'")
    srv = McpServerConfig(
        name=req.name.strip()[:120],
        transport=tr,
        command_or_url=req.command_or_url.strip(),
        args_json=json.dumps(req.args or []),
        trusted=bool(req.trusted),
        enabled=bool(req.enabled),
    )
    db.add(srv)
    db.commit()
    db.refresh(srv)
    register_mcp_tools_in_registry(db)
    return _serialize_mcp(srv)


@router.patch("/servers/{server_id}")
async def update_mcp_server(server_id: str, req: McpServerUpdateRequest, db: Session = Depends(get_db)):
    srv = db.query(McpServerConfig).filter(McpServerConfig.id == server_id).first()
    if not srv:
        raise HTTPException(status_code=404, detail="MCP server not found")
    if req.name is not None:
        srv.name = req.name.strip()[:120]
    if req.command_or_url is not None:
        srv.command_or_url = req.command_or_url.strip()
    if req.args is not None:
        srv.args_json = json.dumps(req.args)
    if req.trusted is not None:
        srv.trusted = bool(req.trusted)
    if req.enabled is not None:
        srv.enabled = bool(req.enabled)
    db.commit()
    db.refresh(srv)
    register_mcp_tools_in_registry(db)
    return _serialize_mcp(srv)


@router.post("/servers/{server_id}/discover")
async def discover_mcp_server(server_id: str, db: Session = Depends(get_db)):
    srv = db.query(McpServerConfig).filter(McpServerConfig.id == server_id).first()
    if not srv:
        raise HTTPException(status_code=404, detail="MCP server not found")
    tools = await discover_mcp_server_tools(srv)
    srv.discovered_tools_json = json.dumps(tools)
    db.commit()
    registered = register_mcp_tools_in_registry(db)
    return {"server": _serialize_mcp(srv), "registered_tool_ids": registered}


@router.delete("/servers/{server_id}")
async def delete_mcp_server(server_id: str, db: Session = Depends(get_db)):
    srv = db.query(McpServerConfig).filter(McpServerConfig.id == server_id).first()
    if not srv:
        raise HTTPException(status_code=404, detail="MCP server not found")
    db.delete(srv)
    db.commit()
    register_mcp_tools_in_registry(db)
    return {"deleted": True, "id": server_id}
