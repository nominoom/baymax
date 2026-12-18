"""Tests for per-turn situational context, system.get_time, cache-friendly prompt layout,
pooled AsyncOpenAI client, SQL budget aggregates, partial-stream accounting, and caches."""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient

from backend.agents.context import (
    build_turn_context,
    invalidate_turn_context_cache,
    resolve_time_expression,
)
from backend.agents.openai_agent import run_openai_agent_turn
from backend.agents.tools import (
    TOOL_REGISTRY,
    clear_emergency_stop,
    export_openai_tools,
    invalidate_tool_schema_cache,
    request_or_execute_tool,
)
from backend.ai.openai_client import (
    DEFAULT_PROMPT_CACHE_KEY,
    OpenAIEngine,
    get_budget_summary,
    openai_engine,
    record_openai_usage,
)
from backend.api.main import app
from backend.core.settings_cache import get_cached_setting, invalidate_settings_cache
from backend.db.database import (
    DEFAULT_SYSTEM_PROMPT,
    LEGACY_DEFAULT_SYSTEM_PROMPT,
    AgentTask,
    ApiUsageLog,
    AppSetting,
    IntegrationConfig,
    IntegrationSnapshot,
    SessionLocal,
    init_db,
    utc_now,
)
from backend.security.credentials import get_or_create_api_token


@pytest.mark.asyncio
async def test_system_get_time_tool_and_date_math():
    init_db()
    clear_emergency_stop()
    assert "system.get_time" in TOOL_REGISTRY
    assert TOOL_REGISTRY["system.get_time"].permission_level == "read_only"

    # Fixed reference: Friday, 2026-12-18 10:00 America/Detroit
    ref = datetime(2026, 12, 18, 10, 0, tzinfo=ZoneInfo("America/Detroit"))
    r_thu = resolve_time_expression("America/Detroit", "next Thursday", now_override=ref)
    assert r_thu["resolved_date"] == "2026-12-24"
    assert r_thu["resolved_weekday"] == "Thursday"

    r_3w = resolve_time_expression("America/Detroit", "in 3 weeks", now_override=ref)
    assert r_3w["resolved_date"] == "2027-01-08"

    r_tom = resolve_time_expression("America/Detroit", "tomorrow", now_override=ref)
    assert r_tom["resolved_date"] == "2026-12-19"

    r_bad = resolve_time_expression("America/Detroit", "someday maybe", now_override=ref)
    assert r_bad["resolved_iso"] is None
    assert "Unrecognized" in r_bad["error"]

    # Execute via tool permission framework (auto-authorized read_only)
    with SessionLocal() as db:
        out = await request_or_execute_tool(
            db=db,
            tool_id="system.get_time",
            parameters={"timezone": "America/Detroit", "expression": "in 5 days"},
            reason="Test time resolution",
        )
        assert out["status"] == "executed"
        assert out["result"]["timezone"] == "America/Detroit"
        assert out["result"]["resolved_date"] is not None


@pytest.mark.asyncio
async def test_build_turn_context_calendar_canvas_and_nonblocking_timeout():
    init_db()
    invalidate_turn_context_cache()

    with SessionLocal() as db:
        cal_row = db.query(IntegrationConfig).filter(IntegrationConfig.id == "google_calendar").first()
        can_row = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
        prev_cal = (cal_row.status, cal_row.enabled)
        prev_can = (can_row.status, can_row.enabled)

        cal_row.status = "connected"
        cal_row.enabled = True
        can_row.status = "connected"
        can_row.enabled = True

        future_1 = (utc_now() + timedelta(days=1)).isoformat()
        future_2 = (utc_now() + timedelta(days=2)).isoformat()
        future_3 = (utc_now() + timedelta(days=3)).isoformat()
        future_4 = (utc_now() + timedelta(days=4)).isoformat()
        snap = db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").first()
        prev_snap_payload = snap.payload_json if snap else None
        payload = {
            "assignments": [
                {"name": "Lab 1", "course_name": "EECS 482", "due_at": future_1, "workflow_state": "unsubmitted"},
                {"name": "Lab 2", "course_name": "EECS 482", "due_at": future_2, "workflow_state": "unsubmitted"},
                {"name": "Lab 3", "course_name": "EECS 485", "due_at": future_3, "workflow_state": "unsubmitted"},
                {"name": "Lab 4", "course_name": "EECS 485", "due_at": future_4, "workflow_state": "unsubmitted"},
            ]
        }
        if snap:
            snap.payload_json = json.dumps(payload)
        else:
            db.add(
                IntegrationSnapshot(
                    id="canvas_lms:academic_overview",
                    integration_id="canvas_lms",
                    snapshot_type="academic_overview",
                    payload_json=json.dumps(payload),
                )
            )
        db.commit()

        try:
            # 1. Slow calendar adapter (>400ms) must be skipped cleanly without blocking the turn
            async def slow_list_events(**kwargs):
                await asyncio.sleep(2.0)
                return [{"summary": "Too Slow", "start": future_1}]

            with patch("backend.integrations.adapters.google_calendar.list_events", side_effect=slow_list_events):
                t0 = time.perf_counter()
                ctx = await build_turn_context(db, timeout_ms=150)
                elapsed = time.perf_counter() - t0
                assert elapsed < 0.8
                assert "[SITUATIONAL CONTEXT]" in ctx
                assert "America/Detroit" in ctx
                assert "Too Slow" not in ctx
                # Nearest 3 Canvas deadlines included (Lab 1, 2, 3, not Lab 4)
                assert "Lab 1" in ctx and "Lab 2" in ctx and "Lab 3" in ctx
                assert "Lab 4" not in ctx

            # 2. Fast calendar adapter includes at most next 2 events
            invalidate_turn_context_cache()

            async def fast_list_events(**kwargs):
                return [
                    {"summary": "Office Hours", "start": future_1},
                    {"summary": "Study Group", "start": future_2},
                    {"summary": "Third Event", "start": future_3},
                ]

            with patch("backend.integrations.adapters.google_calendar.list_events", side_effect=fast_list_events):
                ctx2 = await build_turn_context(db, timeout_ms=400)
                assert "Office Hours" in ctx2
                assert "Study Group" in ctx2
                assert "Third Event" not in ctx2
        finally:
            cal_row.status, cal_row.enabled = prev_cal
            can_row.status, can_row.enabled = prev_can
            if prev_snap_payload is None:
                db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").delete()
            else:
                snap_cur = db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").first()
                if snap_cur:
                    snap_cur.payload_json = prev_snap_payload
            db.commit()
            invalidate_turn_context_cache()


def test_default_system_prompt_is_static_and_migration_preserves_custom_prompt():
    init_db()
    assert "system.get_time" in DEFAULT_SYSTEM_PROMPT
    assert "Baymax" in DEFAULT_SYSTEM_PROMPT
    assert "2026-" not in DEFAULT_SYSTEM_PROMPT

    with SessionLocal() as db:
        sp = db.query(AppSetting).filter(AppSetting.key == "system_prompt").first()
        mig = db.query(AppSetting).filter(AppSetting.key == "system_prompt_v2_migrated").first()
        orig_sp = sp.value_json if sp else None

        try:
            # Case 1: legacy default prompt gets migrated
            sp.value_json = json.dumps(LEGACY_DEFAULT_SYSTEM_PROMPT)
            if mig:
                db.delete(mig)
            db.commit()
            init_db()
            db.expire_all()
            sp_after = db.query(AppSetting).filter(AppSetting.key == "system_prompt").first()
            assert json.loads(sp_after.value_json) == DEFAULT_SYSTEM_PROMPT

            # Case 2: custom user prompt is NOT overwritten
            custom = "Custom user persona prompt."
            sp_after.value_json = json.dumps(custom)
            mig2 = db.query(AppSetting).filter(AppSetting.key == "system_prompt_v2_migrated").first()
            if mig2:
                db.delete(mig2)
            db.commit()
            init_db()
            db.expire_all()
            sp_custom = db.query(AppSetting).filter(AppSetting.key == "system_prompt").first()
            assert json.loads(sp_custom.value_json) == custom
        finally:
            if orig_sp is not None:
                sp_restore = db.query(AppSetting).filter(AppSetting.key == "system_prompt").first()
                if sp_restore:
                    sp_restore.value_json = orig_sp
                db.commit()


@pytest.mark.asyncio
async def test_static_system_message_byte_identical_across_turns_with_different_memories():
    """Assert messages[0] (static system message) and tools array are byte-identical across two turns
    that have different per-turn memories, and per-turn context is placed right before the latest user message."""
    init_db()
    clear_emergency_stop()
    captured_calls = []

    async def fake_stream_turn(db, model, messages, tools=None, prompt_cache_key=None, **kwargs):
        captured_calls.append(
            {
                "messages": list(messages),
                "tools": list(tools or []),
                "prompt_cache_key": prompt_cache_key,
            }
        )
        yield {"type": "token", "delta": "All set."}
        yield {
            "type": "turn_complete",
            "assistant_message": {"role": "assistant", "content": "All set."},
            "tool_uses": [],
            "usage": {"input_tokens": 100, "output_tokens": 10, "cached_tokens": 80, "estimated_cost_usd": 0.0001},
        }

    with patch.object(openai_engine, "stream_turn", side_effect=fake_stream_turn):
        with SessionLocal() as db:
            # Turn 1 with Memory Set A
            async for _ in run_openai_agent_turn(
                db=db,
                model="gpt-5.4-mini",
                conversation_id=None,
                history_messages=[{"role": "user", "content": "Check my schedule"}],
                system_prompt=DEFAULT_SYSTEM_PROMPT,
                task_goal="Check my schedule",
                turn_context="[MEMORIES]\n- User prefers morning study blocks.",
            ):
                pass

            # Turn 2 with Memory Set B and a different prompt (no desktop hints)
            async for _ in run_openai_agent_turn(
                db=db,
                model="gpt-5.4-mini",
                conversation_id=None,
                history_messages=[{"role": "user", "content": "What is my Minecraft TPS?"}],
                system_prompt=DEFAULT_SYSTEM_PROMPT,
                task_goal="What is my Minecraft TPS?",
                turn_context="[MEMORIES]\n- User runs NeoForge 1.21.1 on port 25565.",
            ):
                pass

            assert len(captured_calls) == 2
            sys_1 = captured_calls[0]["messages"][0]
            sys_2 = captured_calls[1]["messages"][0]
            assert sys_1["role"] == "system"
            assert sys_2["role"] == "system"
            # Byte-identical static system message!
            assert sys_1["content"].encode("utf-8") == sys_2["content"].encode("utf-8")
            assert "morning study blocks" not in sys_1["content"]
            assert "NeoForge 1.21.1" not in sys_2["content"]

            # Per-turn context sits right before the latest user message
            assert captured_calls[0]["messages"][-1]["role"] == "user"
            assert "morning study blocks" in captured_calls[0]["messages"][-2]["content"]
            assert "[SITUATIONAL CONTEXT]" in captured_calls[0]["messages"][-2]["content"]

            assert captured_calls[1]["messages"][-1]["role"] == "user"
            assert "NeoForge 1.21.1" in captured_calls[1]["messages"][-2]["content"]

            # Tools array is byte-identical across turns and windows.desktop_action is always last
            assert json.dumps(captured_calls[0]["tools"]) == json.dumps(captured_calls[1]["tools"])
            assert captured_calls[0]["tools"][-1]["function"]["name"] == "windows__desktop_action"
            assert captured_calls[0]["prompt_cache_key"] == DEFAULT_PROMPT_CACHE_KEY

            # Clean up created AgentTasks
            db.query(AgentTask).filter(AgentTask.goal.in_(["Check my schedule", "What is my Minecraft TPS?"])).delete(
                synchronize_session=False
            )
            db.commit()


@pytest.mark.asyncio
async def test_pooled_openai_client_reuse_and_shutdown():
    engine = OpenAIEngine()
    c1 = await engine.get_client("sk-test-key-1", timeout_seconds=30.0)
    c2 = await engine.get_client("sk-test-key-1", timeout_seconds=30.0)
    assert c1 is c2
    assert c1.max_retries == 2

    # Key change recreates client
    c3 = await engine.get_client("sk-test-key-2", timeout_seconds=30.0)
    assert c3 is not c1

    await engine.close()
    assert engine._client is None


@pytest.mark.asyncio
async def test_sql_budget_aggregates_cache_hit_rate_and_cancelled_error_usage():
    init_db()
    with SessionLocal() as db:
        # Insert two known rows (one with cached_tokens)
        r1 = record_openai_usage(db, "gpt-5.4-mini", input_tokens=1000, output_tokens=100, cached_tokens=600, status="completed")
        r2 = record_openai_usage(db, "gpt-5.4-mini", input_tokens=1000, output_tokens=100, cached_tokens=400, status="completed")

        summary = get_budget_summary(db)
        assert summary["request_count"] >= 2
        assert summary["tokens"]["input"] >= 2000
        assert summary["tokens"]["cache_read"] >= 1000
        assert 0.0 <= summary["cache_hit_rate_percent"] <= 100.0
        assert summary["cache_hit_rate_percent"] > 0.0

        # Test cancelled stream records estimated usage
        eng = OpenAIEngine()

        class FakeStreamCancel:
            def __aiter__(self):
                self._i = 0
                return self

            async def __anext__(self):
                self._i += 1
                if self._i == 1:
                    eng.cancel_stream("cancel_test")
                    return SimpleNamespace(
                        usage=None,
                        choices=[SimpleNamespace(delta=SimpleNamespace(content="Hello partial", tool_calls=None))],
                    )
                raise StopAsyncIteration

        class FakeStreamError:
            def __aiter__(self):
                return self

            async def __anext__(self):
                raise RuntimeError("Simulated mid-stream network drop")

        fake_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=AsyncMock(side_effect=[FakeStreamCancel(), FakeStreamError()])
                )
            )
        )

        with patch("backend.ai.openai_client.get_openai_api_key", return_value="sk-fake-12345678901234567890"), \
             patch.object(eng, "get_client", return_value=fake_client):
            ev_cancel = [
                e
                async for e in eng.stream_turn(
                    db=db,
                    model="gpt-5.4-mini",
                    messages=[{"role": "user", "content": "Tell me a story"}],
                    stream_id="cancel_test",
                    conversation_id="conv_cancel_test",
                )
            ]
            assert any(e["type"] == "cancelled" for e in ev_cancel)

            ev_err = [
                e
                async for e in eng.stream_turn(
                    db=db,
                    model="gpt-5.4-mini",
                    messages=[{"role": "user", "content": "Trigger error"}],
                    stream_id="err_test",
                    conversation_id="conv_err_test",
                )
            ]
            assert any(e["type"] == "error" for e in ev_err)

        cancelled_row = (
            db.query(ApiUsageLog)
            .filter(ApiUsageLog.conversation_id == "conv_cancel_test", ApiUsageLog.status == "cancelled")
            .first()
        )
        error_row = (
            db.query(ApiUsageLog)
            .filter(ApiUsageLog.conversation_id == "conv_err_test", ApiUsageLog.status == "error")
            .first()
        )
        assert cancelled_row is not None and cancelled_row.input_tokens > 0
        assert error_row is not None and error_row.input_tokens > 0

        # Cleanup
        for row in (r1, r2, cancelled_row, error_row):
            if row:
                db.delete(row)
        db.commit()


@pytest.mark.asyncio
async def test_settings_cache_invalidation_and_tool_schema_cache():
    init_db()
    invalidate_settings_cache()
    invalidate_tool_schema_cache()
    token = get_or_create_api_token()

    with SessionLocal() as db:
        orig_profile = get_cached_setting(db, "core_profile", "")
        schemas_a, _ = export_openai_tools(db, include_computer_use=True)
        schemas_b, _ = export_openai_tools(db, include_computer_use=True)
        assert schemas_a == schemas_b

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        res = await client.put("/api/settings", json={"updates": {"core_profile": "CS student at Michigan"}})
        assert res.status_code == 200
        assert res.json()["core_profile"] == "CS student at Michigan"

    with SessionLocal() as db:
        assert get_cached_setting(db, "core_profile", "") == "CS student at Michigan"

    # Restore
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1:8420",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        await client.put("/api/settings", json={"updates": {"core_profile": orig_profile}})
