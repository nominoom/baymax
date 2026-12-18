"""Optional Owner Console (default OFF, Baymax mode only, strict numeric Discord ID allowlist & idle auto-disable)."""
from __future__ import annotations

from typing import Any, Dict, List, Set

from baymax_discord.ports import Clock, HostBridge


class OwnerConsoleGuard:
    """Enforces strict isolation for the optional remote Owner Console.

    Guarantees:
    1. Disabled by default (`enabled=False`).
    2. Requires Baymax host mode (`host_bridge.connected_to_host == True`).
    3. Exact numeric Discord user ID allowlist check — NO other Discord user can ever trigger it.
    4. Auto-disables after `idle_timeout_minutes` of inactivity.
    5. Per-user rate limit + full audit logging.
    """

    def __init__(
        self,
        host_bridge: HostBridge,
        clock: Clock,
        owner_discord_ids: List[str],
        *,
        enabled: bool = False,
        idle_timeout_minutes: int = 30,
        min_interval_seconds: float = 3.0,
    ) -> None:
        self.host_bridge = host_bridge
        self.clock = clock
        self.owner_ids: Set[str] = {str(x).strip() for x in owner_discord_ids if str(x).strip().isdigit()}
        self.enabled: bool = bool(enabled)
        self.idle_timeout_seconds: float = max(60.0, float(idle_timeout_minutes) * 60.0)
        self.min_interval_seconds: float = min_interval_seconds
        self._last_activity_mono: float = clock.monotonic()
        self._last_cmd_mono: float = -1e9
        self.audit_log: List[Dict[str, Any]] = []

    def authorize_request(self, discord_user_id: str, command_text: str) -> Dict[str, Any]:
        now = self.clock.monotonic()
        uid = str(discord_user_id).strip()

        if not self.enabled:
            return {"allowed": False, "reason": "owner_console_disabled"}
        if not self.host_bridge.connected_to_host:
            return {"allowed": False, "reason": "baymax_mode_required"}
        if uid not in self.owner_ids:
            self.audit_log.append({"user_id": uid, "allowed": False, "reason": "unauthorized_user_id"})
            return {"allowed": False, "reason": "unauthorized_user_id"}
        if (now - self._last_activity_mono) > self.idle_timeout_seconds:
            self.enabled = False
            self.audit_log.append({"user_id": uid, "allowed": False, "reason": "idle_auto_disabled"})
            return {"allowed": False, "reason": "idle_auto_disabled"}
        if (now - self._last_cmd_mono) < self.min_interval_seconds:
            return {"allowed": False, "reason": "rate_limited"}

        self._last_activity_mono = now
        self._last_cmd_mono = now
        self.audit_log.append({"user_id": uid, "allowed": True, "command_preview": command_text[:80]})
        return {"allowed": True, "reason": "ok"}
