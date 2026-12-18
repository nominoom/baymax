"""Phase 2 tests: ActionExecutor hierarchy/permissions, sequential cases, warn escalation,
restart-safe timers (fake clock), config import/export, and cross-guild dashboard 403 enforcement."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from baymax_discord.adapters.standalone import NullHostBridge
from baymax_discord.api.dashboard_api import DashboardSession, create_dashboard_router
from baymax_discord.api.module_api import ModuleRuntimeState, create_module_api_app
from baymax_discord.config import DiscordModuleConfig
from baymax_discord.core.actions import ActionExecutor
from baymax_discord.core.db import DatabaseManager
from baymax_discord.core.scheduler import PersistentTimerScheduler
from fake_discord import FakeClock, FakeGuild, FakeMember, FakePermissions, FakeRole


@pytest.mark.asyncio
async def test_action_executor_hierarchy_case_numbering_and_warn_escalation(tmp_path: Path):
    db = DatabaseManager(f"sqlite+aiosqlite:///{(tmp_path / 'p2.db').as_posix()}")
    await db.init_schema()
    clock = FakeClock()
    bridge = NullHostBridge()
    paused = {"flag": False}
    executor = ActionExecutor(db, bridge, clock, is_paused_fn=lambda: paused["flag"])

    guild = FakeGuild(id=1001, name="Test Guild", owner_id=1)
    mod_role = FakeRole(id=10, name="Mod", position=20)
    bot_role = FakeRole(id=11, name="Baymax", position=30)
    user_role = FakeRole(id=12, name="Member", position=5)
    admin_role = FakeRole(id=13, name="Admin", position=40)

    mod = FakeMember(id=2, name="Mod", guild=guild, top_role=mod_role, roles=[mod_role], guild_permissions=FakePermissions(kick_members=True, moderate_members=True))
    bot = FakeMember(id=99, name="Baymax", guild=guild, top_role=bot_role, roles=[bot_role], guild_permissions=FakePermissions(kick_members=True, ban_members=True, moderate_members=True))
    user = FakeMember(id=3, name="User", guild=guild, top_role=user_role, roles=[user_role])
    admin = FakeMember(id=4, name="Admin", guild=guild, top_role=admin_role, roles=[admin_role])

    # 1. Hierarchy check: mod cannot kick higher-ranked admin
    denied = await executor.execute_mod_action(
        guild_id="1001", action_type="kick", actor=mod, target=admin, bot_member=bot, reason="test"
    )
    assert denied.ok is False and "hierarchy" in (denied.error or "").lower()

    # 2. Emergency STOP pause blocks execution
    paused["flag"] = True
    paused_res = await executor.execute_mod_action(
        guild_id="1001", action_type="warn", actor=mod, target=user, bot_member=bot, reason="test"
    )
    assert paused_res.ok is False and "paused" in (paused_res.error or "").lower()
    paused["flag"] = False

    # 3. Sequential case numbering + warn escalation ladder (2 warns -> timeout)
    ladder = {2: {"action": "timeout", "duration_seconds": 3600}}
    r1 = await executor.execute_mod_action(
        guild_id="1001", action_type="warn", actor=mod, target=user, bot_member=bot, reason="Spam 1", warn_escalation_ladder=ladder
    )
    assert r1.ok is True and r1.case_number == 1 and r1.escalated_action is None

    r2 = await executor.execute_mod_action(
        guild_id="1001", action_type="warn", actor=mod, target=user, bot_member=bot, reason="Spam 2", warn_escalation_ladder=ladder
    )
    assert r2.ok is True and r2.case_number == 2 and r2.escalated_action == "timeout"
    assert any(a.startswith("timeout:") for a in user.actions_received)

    # 4. Idempotency key prevents duplicate case creation
    r3a = await executor.execute_mod_action(
        guild_id="1001", action_type="warn", actor=mod, target=user, bot_member=bot, reason="Dup", idempotency_key="idem-1"
    )
    r3b = await executor.execute_mod_action(
        guild_id="1001", action_type="warn", actor=mod, target=user, bot_member=bot, reason="Dup", idempotency_key="idem-1"
    )
    assert r3a.case_number == r3b.case_number

    await db.close()


@pytest.mark.asyncio
async def test_persistent_timers_survive_restart_with_fake_clock(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'timers.db').as_posix()}"
    clock = FakeClock()

    # Process 1 schedules timer for +300s then shuts down
    db1 = DatabaseManager(db_url)
    await db1.init_schema()
    sched1 = PersistentTimerScheduler(db1, clock)
    tid = await sched1.schedule(
        guild_id="1001",
        timer_type="tempban",
        due_at=clock.now_utc() + timedelta(seconds=300),
        payload={"user_id": "555"},
    )
    await db1.close()

    # Process 2 boots later after +310s and catches up immediately
    clock.advance(310)
    db2 = DatabaseManager(db_url)
    sched2 = PersistentTimerScheduler(db2, clock)
    fired_payloads = []

    async def on_tempban(_row, payload):
        fired_payloads.append(payload)

    sched2.register_handler("tempban", on_tempban)
    fired_ids = await sched2.tick()
    assert tid in fired_ids
    assert fired_payloads == [{"user_id": "555"}]
    # Second tick does not re-fire
    assert await sched2.tick() == []
    await db2.close()


@pytest.mark.asyncio
async def test_dashboard_cross_guild_authorization_and_config_import_export(tmp_path: Path):
    db = DatabaseManager(f"sqlite+aiosqlite:///{(tmp_path / 'dash.db').as_posix()}")
    await db.init_schema()
    cfg = DiscordModuleConfig(baymax_module_token="host_tok_123")
    runtime = ModuleRuntimeState(cfg)
    sessions = {
        "sess_alice": DashboardSession(user_id="alice", allowed_guild_ids=["111"], is_owner=False),
    }
    app = create_module_api_app(runtime)
    app.include_router(create_dashboard_router(runtime, db, sessions_store=sessions))
    client = TestClient(app)

    # Unauthenticated -> 401
    assert client.get("/api/v1/guilds/111/cases").status_code == 401

    # Alice can access guild 111
    client.cookies.set("baymax_discord_session", "sess_alice")
    assert client.get("/api/v1/guilds/111/cases").status_code == 200

    # Cross-guild access to guild 222 MUST be denied (403)
    assert client.get("/api/v1/guilds/222/cases").status_code == 403
    assert client.put("/api/v1/guilds/222/toggles/moderation", json={"enabled": False}).status_code == 403

    # Config import/export round-trip on allowed guild 111
    imp = client.post(
        "/api/v1/guilds/111/config/import",
        json={"guild_name": "Guild 111", "settings": {"preset": "Gaming"}, "toggles": {"moderation": {"enabled": True, "config": {"dm": True}}}},
    )
    assert imp.status_code == 200
    exp = client.get("/api/v1/guilds/111/config/export")
    assert exp.status_code == 200
    assert exp.json()["settings"]["preset"] == "Gaming"
    assert exp.json()["toggles"]["moderation"]["enabled"] is True

    # Embedded Baymax trusted-host mode accesses any guild
    client.cookies.clear()
    emb = client.get(
        "/api/v1/guilds/222/cases",
        headers={"X-Baymax-Embedded": "1", "X-Baymax-Module-Token": "host_tok_123"},
    )
    assert emb.status_code == 200
    await db.close()
