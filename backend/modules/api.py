"""Generic Module Host APIRouter: lifecycle, config, SSE logs/events, budgeted AI bridge & authenticated UI reverse proxy."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.ai.openai_client import (
    DEFAULT_OPENAI_MODEL,
    enforce_background_budget_limit,
    get_openai_api_key,
    openai_engine,
    record_openai_usage,
)
from backend.db.database import get_db
from backend.modules.registry import module_registry
from backend.modules.supervisor import module_supervisor

router = APIRouter(tags=["modules"])


class ModuleAICompleteRequest(BaseModel):
    system_prompt: str
    user_content: str
    guild_id: Optional[str] = None
    max_tokens: int = 400


@router.get("/api/modules")
async def list_installed_modules():
    return {"modules": module_supervisor.list_modules()}


@router.get("/api/modules/{module_id}")
async def get_module_detail(module_id: str):
    st = module_supervisor.get_module_status(module_id)
    if st.get("state") == "not_installed":
        raise HTTPException(status_code=404, detail=f"Module '{module_id}' not installed.")
    return st


@router.post("/api/modules/{module_id}/enable")
async def enable_module(module_id: str, db: Session = Depends(get_db)):
    if not module_registry.get_entry(module_id):
        raise HTTPException(status_code=404, detail=f"Module '{module_id}' not installed.")
    module_registry.set_enabled(module_id, True, db=db)
    return await module_supervisor.start_module(module_id)


@router.post("/api/modules/{module_id}/disable")
async def disable_module(module_id: str, db: Session = Depends(get_db)):
    module_registry.set_enabled(module_id, False, db=db)
    return await module_supervisor.stop_module(module_id)


@router.post("/api/modules/{module_id}/start")
async def start_module(module_id: str):
    try:
        return await module_supervisor.start_module(module_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/modules/{module_id}/stop")
async def stop_module(module_id: str):
    return await module_supervisor.stop_module(module_id)


@router.post("/api/modules/{module_id}/restart")
async def restart_module(module_id: str):
    await module_supervisor.stop_module(module_id)
    return await module_supervisor.start_module(module_id)


@router.put("/api/modules/{module_id}/config")
async def update_module_config(module_id: str, body: Dict[str, Any], db: Session = Depends(get_db)):
    if not module_registry.get_entry(module_id):
        raise HTTPException(status_code=404, detail=f"Module '{module_id}' not installed.")
    saved = module_registry.save_config(module_id, body or {}, db=db)
    mp = module_supervisor.get_managed(module_id)
    if mp and mp.state in ("running", "degraded"):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.put(
                    f"{mp.base_url}/module/v1/config",
                    headers={"Authorization": f"Bearer {mp.token}"},
                    json=saved,
                )
        except Exception:
            pass
    return {"id": module_id, "config": saved}


@router.get("/api/modules/{module_id}/logs")
async def get_module_logs(module_id: str):
    return {"id": module_id, "lines": module_supervisor.get_logs(module_id)}


@router.post("/api/modules/{module_id}/ai/complete")
async def module_ai_complete(module_id: str, req: ModuleAICompleteRequest, db: Session = Depends(get_db)):
    """Budgeted AI inference proxy for modules, logged under feature `module:<id>`."""
    enforce_background_budget_limit(db)
    api_key = get_openai_api_key()
    if not api_key:
        raise HTTPException(status_code=503, detail="OpenAI API key is not configured in Baymax.")

    client = await openai_engine.get_client(api_key, timeout_seconds=25.0)
    model = DEFAULT_OPENAI_MODEL
    resp = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": req.system_prompt[:4000]},
            {"role": "user", "content": req.user_content[:6000]},
        ],
        max_completion_tokens=max(32, min(1000, int(req.max_tokens or 400))),
    )
    text = (resp.choices[0].message.content or "").strip()
    usage = getattr(resp, "usage", None)
    in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
    out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
    record_openai_usage(
        db=db,
        model=model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        usage_source="background",
        usage_feature=f"module:{module_id}",
    )
    return {"ok": True, "text": text, "usage": {"input_tokens": in_tok, "output_tokens": out_tok}}


@router.api_route("/modules/{module_id}/ui/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy_module_ui(module_id: str, path: str, request: Request):
    """Authenticated reverse proxy to the module's embedded dashboard, injecting owner identity server-side."""
    mp = module_supervisor.get_managed(module_id)
    if not mp or mp.state not in ("running", "degraded", "starting"):
        raise HTTPException(status_code=503, detail=f"Module '{module_id}' is not running.")

    target_url = f"{mp.base_url}/{path.lstrip('/')}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

    fwd_headers = {
        "X-Baymax-Embedded": "1",
        "X-Baymax-Owner": "1",
        "X-Baymax-Module-Token": mp.token,
    }
    if request.headers.get("content-type"):
        fwd_headers["Content-Type"] = request.headers["content-type"]

    body = await request.body()
    async with httpx.AsyncClient(timeout=15.0) as client:
        upstream = await client.request(
            method=request.method,
            url=target_url,
            headers=fwd_headers,
            content=body if body else None,
        )
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type"),
    )
