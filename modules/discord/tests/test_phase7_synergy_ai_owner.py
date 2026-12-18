"""Phase 7 tests: Baymax synergy tools, Minecraft bridge degradation, Opt-in AI safety/redaction, and Owner Console isolation."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import pytest

from baymax_discord.adapters.standalone import NullHostBridge
from baymax_discord.cogs.ai import GuildAIService, redact_for_ai, sanitize_ai_output
from baymax_discord.cogs.minecraft_bridge import MinecraftBridgeService
from baymax_discord.cogs.owner_console import OwnerConsoleGuard
from baymax_discord.config import MANIFEST_PATH
from fake_discord import FakeClock


class _FakeAI:
    enabled = True

    def __init__(self) -> None:
        self.last_user_content = ""

    async def complete(self, *, system_prompt: str, user_content: str, guild_id: Optional[str] = None, max_tokens: int = 400) -> Dict[str, Any]:
        self.last_user_content = user_content
        return {"ok": True, "text": "Hello @everyone and <@&12345> check the FAQ!"}


class _FakeConnectedBridge:
    connected_to_host = True

    async def call_host_tool(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "tool": tool_id, "online": True, "tps": 20.0}


@pytest.mark.asyncio
async def test_manifest_has_all_10_synergy_tools_and_minecraft_bridge():
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    tool_ids = {t["id"] for t in data["tools"]}
    for expected in (
        "list_guilds", "server_overview", "recent_mod_actions", "search_cases",
        "list_open_tickets", "ticket_summary", "send_announcement", "moderate_member",
        "toggle_raid_mode", "close_ticket",
    ):
        assert expected in tool_ids

    # Standalone Minecraft bridge degrades cleanly
    mc_standalone = MinecraftBridgeService(NullHostBridge())
    st = await mc_standalone.get_server_status()
    assert st["ok"] is False and st["mode"] == "standalone"

    # Connected Baymax bridge calls host tool
    mc_baymax = MinecraftBridgeService(_FakeConnectedBridge())  # type: ignore[arg-type]
    st2 = await mc_baymax.get_server_status()
    assert st2["ok"] is True and st2["tps"] == 20.0


@pytest.mark.asyncio
async def test_guild_ai_opt_in_redaction_and_ping_sanitization():
    ai_mock = _FakeAI()
    svc = GuildAIService(ai_mock)

    # Disabled by default
    r_off = await svc.answer_faq("g1", "How do I join?")
    assert r_off["ok"] is False

    # Enable for g1 -> PII/secrets redacted, content wrapped as untrusted, @everyone & role pings neutralized
    svc.enabled_guilds.add("g1")
    svc.faq_docs["g1"] = ["Join via /verify."]
    r_on = await svc.answer_faq("g1", "My email is alice@uni.edu and key is sk-proj-1234567890abcdef123456")
    assert r_on["ok"] is True
    assert "alice@uni.edu" not in ai_mock.last_user_content
    assert "sk-proj-" not in ai_mock.last_user_content
    assert "<untrusted_discord_content>" in ai_mock.last_user_content
    assert "@everyone" not in r_on["answer"]
    assert "<@&12345>" not in r_on["answer"]

    # Suggest-only mod flag never punishes
    flag = await svc.suggest_moderation_flag("g1", "suspicious text")
    assert flag["entry"]["action_taken"] == "none_suggest_only"


def test_owner_console_strict_id_isolation_and_idle_timeout():
    clock = FakeClock()
    guard = OwnerConsoleGuard(
        host_bridge=_FakeConnectedBridge(),  # type: ignore[arg-type]
        clock=clock,
        owner_discord_ids=["111222333444555666"],
        enabled=True,
        idle_timeout_minutes=15,
    )

    # Non-owner Discord user is ALWAYS rejected
    r_stranger = guard.authorize_request("999888777666555444", "status")
    assert r_stranger["allowed"] is False and r_stranger["reason"] == "unauthorized_user_id"

    # Configured owner is allowed
    r_owner = guard.authorize_request("111222333444555666", "status")
    assert r_owner["allowed"] is True

    # Idle timeout auto-disables owner console
    clock.advance(16 * 60)
    r_idle = guard.authorize_request("111222333444555666", "status")
    assert r_idle["allowed"] is False and r_idle["reason"] == "idle_auto_disabled"
    assert guard.enabled is False
