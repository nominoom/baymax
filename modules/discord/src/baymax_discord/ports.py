"""Ports (Hexagonal Interfaces) — the bot core depends ONLY on these abstractions."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@dataclass
class ModuleEvent:
    event_type: str
    severity: str  # info | warning | error | critical
    summary: str
    guild_id: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)
    timestamp: Optional[str] = None


@runtime_checkable
class SecretStore(Protocol):
    def get_secret(self, key: str) -> Optional[str]: ...
    def set_secret(self, key: str, value: str) -> bool: ...
    def delete_secret(self, key: str) -> bool: ...


@runtime_checkable
class AIProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def complete(
        self,
        *,
        system_prompt: str,
        user_content: str,
        guild_id: Optional[str] = None,
        max_tokens: int = 400,
    ) -> Dict[str, Any]: ...


@runtime_checkable
class HostBridge(Protocol):
    @property
    def connected_to_host(self) -> bool: ...

    async def notify(
        self,
        *,
        title: str,
        message: str,
        severity: str = "info",
        guild_id: Optional[str] = None,
    ) -> bool: ...

    async def audit(
        self,
        *,
        action: str,
        details: str,
        severity: str = "info",
        guild_id: Optional[str] = None,
    ) -> bool: ...

    async def call_host_tool(
        self,
        tool_id: str,
        arguments: Dict[str, Any],
    ) -> Dict[str, Any]: ...

    async def publish_event(self, event: ModuleEvent) -> None: ...


@runtime_checkable
class Clock(Protocol):
    def now_utc(self) -> datetime: ...
    def monotonic(self) -> float: ...
