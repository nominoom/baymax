"""Fake Discord harness (Guilds, Roles, Members, Permissions, Channels, FakeClock) for offline cog testing."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional


class FakeClock:
    def __init__(self, start_utc: Optional[datetime] = None) -> None:
        self._now = start_utc or datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        self._mono = 1000.0

    def now_utc(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)
        self._mono += seconds


@dataclass
class FakePermissions:
    administrator: bool = False
    manage_guild: bool = False
    manage_roles: bool = False
    manage_channels: bool = False
    kick_members: bool = False
    ban_members: bool = False
    moderate_members: bool = False
    manage_messages: bool = False


@dataclass
class FakeRole:
    id: int
    name: str
    position: int


@dataclass
class FakeGuild:
    id: int
    name: str
    owner_id: int
    unbanned_ids: List[int] = field(default_factory=list)

    async def unban(self, target: Any, reason: str = "") -> None:
        self.unbanned_ids.append(int(getattr(target, "id", 0)))


@dataclass
class FakeMember:
    id: int
    name: str
    guild: FakeGuild
    top_role: FakeRole
    roles: List[FakeRole] = field(default_factory=list)
    guild_permissions: FakePermissions = field(default_factory=FakePermissions)
    actions_received: List[str] = field(default_factory=list)
    dms_received: List[str] = field(default_factory=list)

    async def send(self, content: str) -> None:
        self.dms_received.append(content)

    async def timeout(self, until: Any, reason: str = "") -> None:
        self.actions_received.append(f"timeout:{reason}")

    async def kick(self, reason: str = "") -> None:
        self.actions_received.append(f"kick:{reason}")

    async def ban(self, reason: str = "", delete_message_days: int = 0) -> None:
        self.actions_received.append(f"ban:{reason}")
