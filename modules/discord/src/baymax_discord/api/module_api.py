"""Module API v1 FastAPI server (bound to 127.0.0.1, Bearer token auth on /module/v1/*)."""
from __future__ import annotations

import asyncio
import hmac
import json
from dataclasses import asdict
from typing import Any, Callable, Coroutine, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from baymax_discord import __version__
from baymax_discord.config import DiscordModuleConfig, MANIFEST_PATH
from baymax_discord.core.logging import log_buffer
from baymax_discord.ports import ModuleEvent


class ToolInvokeRequest(BaseModel):
    arguments: Dict[str, Any] = {}
    request_id: Optional[str] = None


class ModuleRuntimeState:
    """Shared in-process state between the Discord client and the Module API v1 HTTP server."""

    def __init__(self, config: DiscordModuleConfig) -> None:
        self.config = config
        self.token = config.ensure_module_token()
        self.status: str = "starting"  # starting | ready | degraded | stopped
        self.paused: bool = False
        self.gateway_connected: bool = False
        self.latency_ms: Optional[float] = None
        self.guild_count: int = 0
        self.warnings: List[str] = []
        self.bot: Any = None
        self._event_subscribers: List[asyncio.Queue[Dict[str, Any]]] = []
        self._tool_handlers: Dict[str, Callable[[Dict[str, Any]], Coroutine[Any, Any, Dict[str, Any]]]] = {}
        self._lifecycle_callbacks: Dict[str, Callable[[], Coroutine[Any, Any, None]]] = {}

    def register_tool_handler(
        self,
        tool_id: str,
        handler: Callable[[Dict[str, Any]], Coroutine[Any, Any, Dict[str, Any]]],
    ) -> None:
        self._tool_handlers[tool_id] = handler

    def register_lifecycle_callback(
        self,
        action: str,
        cb: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        self._lifecycle_callbacks[action] = cb

    def emit_event(self, event: ModuleEvent) -> None:
        payload = asdict(event)
        for q in list(self._event_subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    def subscribe_events(self) -> asyncio.Queue[Dict[str, Any]]:
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._event_subscribers.append(q)
        return q

    def unsubscribe_events(self, q: asyncio.Queue[Dict[str, Any]]) -> None:
        if q in self._event_subscribers:
            self._event_subscribers.remove(q)

    def load_manifest(self) -> Dict[str, Any]:
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    def health_payload(self) -> Dict[str, Any]:
        warns = list(self.warnings)
        if self.paused:
            warns.append("Outbound Discord actions are paused (Emergency STOP / lifecycle pause).")
        return {
            "status": self.status,
            "paused": self.paused,
            "gateway_connected": self.gateway_connected,
            "latency_ms": self.latency_ms,
            "guild_count": self.guild_count,
            "warnings": warns,
            "version": __version__,
            "mode": "baymax" if self.config.is_baymax_mode else "standalone",
        }


def create_module_api_app(runtime: ModuleRuntimeState) -> FastAPI:
    app = FastAPI(title="Baymax Discord Module API v1", version=__version__)

    def _require_bearer(authorization: Optional[str] = Header(default=None)) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer module token")
        provided = authorization[7:].strip()
        if not hmac.compare_digest(provided, runtime.token):
            raise HTTPException(status_code=401, detail="Invalid module token")

    @app.get("/module/v1/manifest", dependencies=[Depends(_require_bearer)])
    async def get_manifest():
        return runtime.load_manifest()

    @app.get("/module/v1/health", dependencies=[Depends(_require_bearer)])
    async def get_health():
        return runtime.health_payload()

    @app.post("/module/v1/lifecycle/{action}", dependencies=[Depends(_require_bearer)])
    async def post_lifecycle(action: str):
        act = action.strip().lower()
        if act not in ("start", "stop", "restart", "pause", "resume"):
            raise HTTPException(status_code=400, detail="Invalid lifecycle action")
        if act == "pause":
            runtime.paused = True
        elif act == "resume":
            runtime.paused = False
        elif act == "stop":
            runtime.status = "stopped"
        cb = runtime._lifecycle_callbacks.get(act)
        if cb is not None:
            await cb()
        return {"ok": True, "action": act, "status": runtime.status, "paused": runtime.paused}

    @app.get("/module/v1/config", dependencies=[Depends(_require_bearer)])
    async def get_config():
        return runtime.config.export_public_config()

    @app.put("/module/v1/config", dependencies=[Depends(_require_bearer)])
    async def put_config(body: Dict[str, Any]):
        updated = runtime.config.apply_public_config(body or {})
        return updated

    @app.get("/module/v1/tools", dependencies=[Depends(_require_bearer)])
    async def get_tools():
        manifest = runtime.load_manifest()
        return {"tools": manifest.get("tools", [])}

    @app.post("/module/v1/tools/{tool_id}/invoke", dependencies=[Depends(_require_bearer)])
    async def invoke_tool(tool_id: str, req: ToolInvokeRequest):
        if runtime.paused:
            return {
                "ok": False,
                "error": {
                    "code": "module_paused",
                    "message": "Discord module is currently paused (Emergency STOP).",
                    "hint": "Resume the module or clear Emergency STOP before invoking actions.",
                    "retryable": False,
                },
            }
        handler = runtime._tool_handlers.get(tool_id)
        if handler is None:
            return {
                "ok": False,
                "error": {
                    "code": "tool_not_found",
                    "message": f"Tool '{tool_id}' is not registered in this module.",
                    "hint": "Inspect GET /module/v1/tools for valid tool IDs.",
                    "retryable": False,
                },
            }
        try:
            result = await handler(req.arguments or {})
            return {"ok": True, "result": result, "request_id": req.request_id}
        except Exception as exc:
            return {
                "ok": False,
                "error": {
                    "code": "execution_error",
                    "message": str(exc),
                    "hint": "Check module logs for details.",
                    "retryable": False,
                },
            }

    @app.get("/module/v1/events", dependencies=[Depends(_require_bearer)])
    async def stream_events(request: Request):
        q = runtime.subscribe_events()

        async def _gen():
            try:
                yield f"data: {json.dumps({'event_type': 'connected', 'severity': 'info', 'summary': 'Subscribed to module events'})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(ev)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                runtime.unsubscribe_events(q)

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.get("/module/v1/logs", dependencies=[Depends(_require_bearer)])
    async def stream_logs(request: Request):
        q = log_buffer.subscribe()

        async def _gen():
            try:
                for line in list(log_buffer.lines)[-40:]:
                    yield f"data: {json.dumps(line)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        entry = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(entry)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                log_buffer.unsubscribe(q)

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.get("/dashboard/")
    async def dashboard_placeholder():
        h = runtime.health_payload()
        return HTMLResponse(
            f"<html><body style='font-family:sans-serif;background:#0b1120;color:#e2e8f0;padding:24px'>"
            f"<h2>Baymax Discord Module Dashboard</h2>"
            f"<p>Status: <b>{h['status']}</b> | Mode: <b>{h['mode']}</b> | Guilds: <b>{h['guild_count']}</b></p>"
            f"<p>Full React dashboard UI ships in Phase 2.</p></body></html>"
        )

    return app
