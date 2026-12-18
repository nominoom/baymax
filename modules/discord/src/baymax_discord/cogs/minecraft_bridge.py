"""Minecraft Bridge Cog: uses Baymax host minecraft.* tools when plugged in, degrades cleanly when standalone."""
from __future__ import annotations

from typing import Any, Dict

from baymax_discord.ports import HostBridge


class MinecraftBridgeService:
    def __init__(self, host_bridge: HostBridge, standalone_rcon_host: str = "") -> None:
        self.host_bridge = host_bridge
        self.standalone_rcon_host = standalone_rcon_host

    async def get_server_status(self) -> Dict[str, Any]:
        if self.host_bridge.connected_to_host:
            return await self.host_bridge.call_host_tool("minecraft.read_logs", {})
        if not self.standalone_rcon_host:
            return {
                "ok": False,
                "mode": "standalone",
                "message": "Baymax host not connected and standalone RCON host not configured.",
            }
        return {"ok": True, "mode": "standalone_rcon", "host": self.standalone_rcon_host}
