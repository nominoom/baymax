"""Baymax host adapters: HTTP client to Baymax loopback host using per-module bearer token."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

import httpx

from baymax_discord.ports import AIProvider, HostBridge, ModuleEvent, SecretStore


class BaymaxEnvSecretStore(SecretStore):
    """Reads secrets passed securely from Baymax host via child process environment variables."""

    def __init__(self, env_overrides: Optional[Dict[str, str]] = None) -> None:
        self._overrides = dict(env_overrides or {})

    def get_secret(self, key: str) -> Optional[str]:
        val = self._overrides.get(key) or os.environ.get(key)
        return val.strip() if val and val.strip() else None

    def set_secret(self, key: str, value: str) -> bool:
        self._overrides[key] = value
        return True

    def delete_secret(self, key: str) -> bool:
        self._overrides.pop(key, None)
        return True


class BaymaxAIProvider(AIProvider):
    """Routes opt-in guild AI inference through Baymax host's budgeted /api/modules/{id}/ai/complete endpoint."""

    def __init__(self, host_url: str, module_token: str, module_id: str = "discord") -> None:
        self._host_url = host_url.rstrip("/")
        self._token = module_token
        self._module_id = module_id

    @property
    def enabled(self) -> bool:
        return bool(self._host_url and self._token)

    async def complete(
        self,
        *,
        system_prompt: str,
        user_content: str,
        guild_id: Optional[str] = None,
        max_tokens: int = 400,
    ) -> Dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}"}
        payload = {
            "system_prompt": system_prompt,
            "user_content": user_content,
            "guild_id": guild_id,
            "max_tokens": max_tokens,
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{self._host_url}/api/modules/{self._module_id}/ai/complete",
                headers=headers,
                json=payload,
            )
            if resp.status_code != 200:
                return {"ok": False, "error": f"Baymax AI bridge error ({resp.status_code})"}
            return resp.json()


class BaymaxHTTPBridge(HostBridge):
    """Communicates with Baymax host over loopback HTTP using the per-module bearer token."""

    def __init__(
        self,
        host_url: str,
        module_token: str,
        module_id: str = "discord",
        event_sink: Optional[Callable[[ModuleEvent], None]] = None,
    ) -> None:
        self._host_url = host_url.rstrip("/")
        self._token = module_token
        self._module_id = module_id
        self._event_sink = event_sink

    @property
    def connected_to_host(self) -> bool:
        return bool(self._host_url and self._token)

    async def notify(
        self,
        *,
        title: str,
        message: str,
        severity: str = "info",
        guild_id: Optional[str] = None,
    ) -> bool:
        await self.publish_event(
            ModuleEvent(
                event_type="notification",
                severity=severity,
                summary=f"{title}: {message}",
                guild_id=guild_id,
            )
        )
        return True

    async def audit(
        self,
        *,
        action: str,
        details: str,
        severity: str = "info",
        guild_id: Optional[str] = None,
    ) -> bool:
        await self.publish_event(
            ModuleEvent(
                event_type="mod_action",
                severity=severity,
                summary=f"{action}: {details}",
                guild_id=guild_id,
            )
        )
        return True

    async def call_host_tool(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        # Only explicitly allowed host tools (e.g. minecraft bridge) are callable by the module
        headers = {"Authorization": f"Bearer {self._token}"}
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{self._host_url}/api/modules/{self._module_id}/host-tool/{tool_id}",
                headers=headers,
                json={"arguments": arguments},
            )
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "error": {
                        "code": f"http_{resp.status_code}",
                        "message": f"Host tool call failed ({resp.status_code}).",
                        "hint": "Verify Baymax host is running and bridge permissions allow this tool.",
                        "retryable": resp.status_code >= 500,
                    },
                }
            return resp.json()

    async def publish_event(self, event: ModuleEvent) -> None:
        if not event.timestamp:
            event.timestamp = datetime.now(timezone.utc).isoformat()
        if self._event_sink is not None:
            self._event_sink(event)
