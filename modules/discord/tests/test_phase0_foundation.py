"""Phase 0 foundation tests: manifest, ports/adapters, SQLite WAL + Alembic, Module API v1, and /ping."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from baymax_discord.adapters.baymax import BaymaxAIProvider, BaymaxHTTPBridge
from baymax_discord.adapters.standalone import NullHostBridge, StandaloneAIProvider
from baymax_discord.api.module_api import ModuleRuntimeState, create_module_api_app
from baymax_discord.app import BaymaxDiscordBot, build_adapters
from baymax_discord.cogs.utility import UtilityCog
from baymax_discord.config import DiscordModuleConfig, MANIFEST_PATH
from baymax_discord.core.db import DatabaseManager


def test_manifest_is_valid_module_api_v1():
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert data["id"] == "discord"
    assert data["api_version"] == "1"
    assert data["entrypoint"]["module"] == "baymax_discord"
    assert len(data["tools"]) >= 2
    assert "raid_detected" in data["events"]


def test_adapters_select_standalone_vs_baymax():
    cfg_standalone = DiscordModuleConfig(baymax_host_url="", baymax_module_token="tok_standalone")
    rt1 = ModuleRuntimeState(cfg_standalone)
    _, ai1, bridge1, _ = build_adapters(cfg_standalone, rt1)
    assert isinstance(bridge1, NullHostBridge)
    assert isinstance(ai1, StandaloneAIProvider)
    assert bridge1.connected_to_host is False

    cfg_baymax = DiscordModuleConfig(
        baymax_host_url="http://127.0.0.1:8420",
        baymax_module_token="tok_host_secret",
    )
    rt2 = ModuleRuntimeState(cfg_baymax)
    _, ai2, bridge2, _ = build_adapters(cfg_baymax, rt2)
    assert isinstance(bridge2, BaymaxHTTPBridge)
    assert isinstance(ai2, BaymaxAIProvider)
    assert bridge2.connected_to_host is True


@pytest.mark.asyncio
async def test_sqlite_wal_database_and_schema(tmp_path: Path):
    db_file = tmp_path / "test_discord.db"
    db = DatabaseManager(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await db.init_schema()
    mode = await db.check_wal_mode()
    assert mode == "wal"

    from baymax_discord.core.models.guild import CogToggle, GuildConfig

    async with db.session() as sess:
        sess.add(GuildConfig(guild_id="123456789", guild_name="Test Server"))
        sess.add(CogToggle(guild_id="123456789", cog_name="moderation", enabled=True))
        await sess.commit()

    async with db.session() as sess:
        row = await sess.get(GuildConfig, "123456789")
        assert row is not None and row.guild_name == "Test Server"
    await db.close()


def test_module_api_v1_auth_lifecycle_config_and_tools():
    cfg = DiscordModuleConfig(baymax_module_token="super_secret_test_token")
    runtime = ModuleRuntimeState(cfg)
    runtime.status = "ready"

    async def fake_list_guilds(_args):
        return {"guilds": [{"id": "111", "name": "Dev Guild", "member_count": 42}], "count": 1}

    runtime.register_tool_handler("list_guilds", fake_list_guilds)
    app = create_module_api_app(runtime)
    client = TestClient(app)

    # Reject missing or wrong Bearer token
    assert client.get("/module/v1/health").status_code == 401
    assert client.get("/module/v1/health", headers={"Authorization": "Bearer wrong"}).status_code == 401

    hdrs = {"Authorization": "Bearer super_secret_test_token"}
    assert client.get("/module/v1/manifest", headers=hdrs).json()["id"] == "discord"
    assert client.get("/module/v1/health", headers=hdrs).json()["status"] == "ready"
    assert len(client.get("/module/v1/tools", headers=hdrs).json()["tools"]) >= 2

    # Config GET/PUT (non-secret only)
    put_res = client.put("/module/v1/config", headers=hdrs, json={"enable_members_intent": True})
    assert put_res.status_code == 200
    assert put_res.json()["enable_members_intent"] is True
    assert "discord_bot_token" not in put_res.json()

    # Invoke tool succeeds when running
    inv_ok = client.post(
        "/module/v1/tools/list_guilds/invoke",
        headers=hdrs,
        json={"arguments": {}, "request_id": "req-1"},
    )
    assert inv_ok.status_code == 200
    assert inv_ok.json()["ok"] is True
    assert inv_ok.json()["result"]["count"] == 1

    # Emergency STOP pause blocks tool invocations until resumed
    pause_res = client.post("/module/v1/lifecycle/pause", headers=hdrs)
    assert pause_res.status_code == 200 and pause_res.json()["paused"] is True

    inv_paused = client.post(
        "/module/v1/tools/list_guilds/invoke",
        headers=hdrs,
        json={"arguments": {}, "request_id": "req-2"},
    )
    assert inv_paused.json()["ok"] is False
    assert inv_paused.json()["error"]["code"] == "module_paused"

    resume_res = client.post("/module/v1/lifecycle/resume", headers=hdrs)
    assert resume_res.status_code == 200 and resume_res.json()["paused"] is False


@pytest.mark.asyncio
async def test_ping_command_with_fake_interaction():
    cfg = DiscordModuleConfig(baymax_module_token="tok_ping")
    runtime = ModuleRuntimeState(cfg)
    fake_bot = SimpleNamespace(latency=0.042, runtime=runtime)
    cog = UtilityCog(fake_bot)  # type: ignore[arg-type]

    sent = {}

    async def fake_send(**kwargs):
        sent.update(kwargs)

    fake_interaction = SimpleNamespace(response=SimpleNamespace(send_message=fake_send))
    await cog.ping.callback(cog, fake_interaction)
    assert "allowed_mentions" in sent
    assert ("view" in sent) or ("embed" in sent)
