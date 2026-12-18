"""Standalone adapters: .env/keyring secrets, direct OpenAI or disabled AI, NullHostBridge, SystemClock."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import httpx
import keyring

from baymax_discord.ports import AIProvider, Clock, HostBridge, ModuleEvent, SecretStore

STANDALONE_KEYRING_SERVICE = "BaymaxDiscordStandalone"


class EnvKeyringSecretStore(SecretStore):
    """Reads secrets from environment first, falling back to OS keyring (never logged)."""

    def __init__(self, env_overrides: Optional[Dict[str, str]] = None) -> None:
        self._overrides = dict(env_overrides or {})

    def get_secret(self, key: str) -> Optional[str]:
        if key in self._overrides and self._overrides[key]:
            return self._overrides[key]
        env_val = os.environ.get(key)
        if env_val and env_val.strip():
            return env_val.strip()
        try:
            kr = keyring.get_password(STANDALONE_KEYRING_SERVICE, key)
            return kr.strip() if kr and kr.strip() else None
        except Exception:
            return None

    def set_secret(self, key: str, value: str) -> bool:
        try:
            keyring.set_password(STANDALONE_KEYRING_SERVICE, key, value)
            return True
        except Exception:
            return False

    def delete_secret(self, key: str) -> bool:
        try:
            keyring.delete_password(STANDALONE_KEYRING_SERVICE, key)
            return True
        except Exception:
            return False


class StandaloneAIProvider(AIProvider):
    """Uses direct OpenAI API key if configured, otherwise degrades gracefully as disabled."""

    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-5.4-mini") -> None:
        self._api_key = (api_key or "").strip()
        self._model = model

    @property
    def enabled(self) -> bool:
        return bool(self._api_key)

    async def complete(
        self,
        *,
        system_prompt: str,
        user_content: str,
        guild_id: Optional[str] = None,
        max_tokens: int = 400,
    ) -> Dict[str, Any]:
        if not self._api_key:
            return {"ok": False, "error": "AI is disabled in standalone mode (no STANDALONE_OPENAI_API_KEY configured)."}
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "max_completion_tokens": max_tokens,
        }
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload)
            if resp.status_code != 200:
                return {"ok": False, "error": f"OpenAI API error ({resp.status_code})"}
            data = resp.json()
        text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return {"ok": True, "text": text.strip(), "usage": data.get("usage") or {}}


class NullHostBridge(HostBridge):
    """Standalone HostBridge: publishes events only to local SSE subscribers; host-only calls degrade cleanly."""

    def __init__(self, event_sink: Optional[Callable[[ModuleEvent], None]] = None) -> None:
        self._event_sink = event_sink
        self.published_events: List[ModuleEvent] = []

    @property
    def connected_to_host(self) -> bool:
        return False

    async def notify(
        self,
        *,
        title: str,
        message: str,
        severity: str = "info",
        guild_id: Optional[str] = None,
    ) -> bool:
        await self.publish_event(
            ModuleEvent(event_type="notification", severity=severity, summary=f"{title}: {message}", guild_id=guild_id)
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
        return True

    async def call_host_tool(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": "host_unavailable",
                "message": f"Baymax host tool '{tool_id}' is unavailable in standalone mode.",
                "hint": "Plug this module into Baymax to enable host tool bridges.",
                "retryable": False,
            },
        }

    async def publish_event(self, event: ModuleEvent) -> None:
        if not event.timestamp:
            event.timestamp = datetime.now(timezone.utc).isoformat()
        self.published_events.append(event)
        if len(self.published_events) > 200:
            self.published_events = self.published_events[-200:]
        if self._event_sink is not None:
            self._event_sink(event)


class SystemClock(Clock):
    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()
