"""Tests for upgraded tool layer: parallel Automatic execution & ordering, retry rules,
structured error shapes, new utility/timer/weather/Canvas/Drive/automation tools, and undo."""
import asyncio
import json
import time
from unittest.mock import patch

import httpx
import pytest

from backend.agents.openai_agent import run_openai_agent_turn
from backend.agents.tools import (
    TOOL_REGISTRY,
    ToolDefinition,
    _invoke_handler_with_timeout,
    clear_emergency_stop,
    decide_tool_approval,
    format_tool_error,
    is_transient_error,
    request_or_execute_tool,
)
from backend.ai.openai_client import openai_engine
from backend.computer.utilities import safe_calculate
from backend.db.database import AgentTask, ScheduledTask, SessionLocal, ToolActionApproval, init_db


@pytest.mark.asyncio
async def test_parallel_automatic_execution_concurrency_and_order():
    """Two Automatic tools returned in one step run concurrently and preserve exact result order."""
    init_db()
    clear_emergency_stop()
    captured_turns = []
    call_num = {"n": 0}

    async def slow_first(params, db):
        await asyncio.sleep(0.18)
        return {"which": "first", "val": 1}

    async def fast_second(params, db):
        await asyncio.sleep(0.05)
        return {"which": "second", "val": 2}

    async def fake_stream_turn(db, model, messages, tools=None, **kwargs):
        captured_turns.append(list(messages))
        call_num["n"] += 1
        if call_num["n"] == 1:
            yield {
                "type": "turn_complete",
                "assistant_message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "c_1", "type": "function", "function": {"name": "system__get_time", "arguments": "{}"}},
                        {"id": "c_2", "type": "function", "function": {"name": "utils__calculate", "arguments": '{"expression":"2+2"}'}},
                    ],
                },
                "tool_uses": [
                    {"id": "c_1", "name": "system__get_time", "input": {}},
                    {"id": "c_2", "name": "utils__calculate", "input": {"expression": "2+2"}},
                ],
                "usage": {"input_tokens": 20, "output_tokens": 10, "estimated_cost_usd": 0.0001},
            }
        else:
            yield {"type": "token", "delta": "Both done."}
            yield {
                "type": "turn_complete",
                "assistant_message": {"role": "assistant", "content": "Both done."},
                "tool_uses": [],
                "usage": {"input_tokens": 20, "output_tokens": 10, "estimated_cost_usd": 0.0001},
            }

    orig_h1 = TOOL_REGISTRY["system.get_time"].handler
    orig_h2 = TOOL_REGISTRY["utils.calculate"].handler
    TOOL_REGISTRY["system.get_time"].handler = slow_first
    TOOL_REGISTRY["utils.calculate"].handler = fast_second

    try:
        t0 = time.perf_counter()
        with patch.object(openai_engine, "stream_turn", side_effect=fake_stream_turn):
            with SessionLocal() as db:
                async for _ in run_openai_agent_turn(
                    db=db,
                    model="gpt-5.4-mini",
                    conversation_id=None,
                    history_messages=[{"role": "user", "content": "Check time and math"}],
                    system_prompt="You are Baymax.",
                    task_goal="Parallel order test",
                ):
                    pass
                db.query(AgentTask).filter(AgentTask.goal == "Parallel order test").delete()
                db.commit()
        elapsed = time.perf_counter() - t0
        # Ran concurrently (should be ~0.18s, well under sequential 0.23s + overhead)
        assert elapsed < 0.60
        assert len(captured_turns) == 2
        tool_msgs = [m for m in captured_turns[1] if m.get("role") == "tool"]
        assert len(tool_msgs) == 2
        # Exact original order preserved even though second finished faster!
        assert tool_msgs[0]["tool_call_id"] == "c_1"
        assert json.loads(tool_msgs[0]["content"])["which"] == "first"
        assert tool_msgs[1]["tool_call_id"] == "c_2"
        assert json.loads(tool_msgs[1]["content"])["which"] == "second"
    finally:
        TOOL_REGISTRY["system.get_time"].handler = orig_h1
        TOOL_REGISTRY["utils.calculate"].handler = orig_h2


@pytest.mark.asyncio
async def test_retry_rules_readonly_transient_vs_non_transient_and_writes():
    init_db()
    with SessionLocal() as db:
        # 1. Read-only retry_eligible tool succeeds after 2 transient 503 failures
        attempts = {"n": 0}

        async def flaky_read(params, _db):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise RuntimeError("HTTP 503 temporarily unavailable")
            return {"ok": True, "attempts": attempts["n"]}

        ro_tool = ToolDefinition(
            id="test.flaky_read",
            name="Flaky Read",
            description="Test",
            permission_level="read_only",
            input_model=TOOL_REGISTRY["system.get_time"].input_model,
            output_schema={},
            retry_eligible=True,
            side_effect_class="none",
            handler=flaky_read,
        )
        res = await _invoke_handler_with_timeout(ro_tool, {}, db, max_retries=2, base_backoff_s=0.01)
        assert res["attempts"] == 3

        # 2. Non-transient ValueError is NOT retried
        val_attempts = {"n": 0}

        async def bad_param_read(params, _db):
            val_attempts["n"] += 1
            raise ValueError("Invalid ID")

        ro_tool.handler = bad_param_read
        with pytest.raises(ValueError):
            await _invoke_handler_with_timeout(ro_tool, {}, db, max_retries=2, base_backoff_s=0.01)
        assert val_attempts["n"] == 1

        # 3. External write tool is NEVER retried even on transient timeout
        write_attempts = {"n": 0}

        async def flaky_write(params, _db):
            write_attempts["n"] += 1
            raise TimeoutError("timed out")

        write_tool = ToolDefinition(
            id="test.flaky_write",
            name="Flaky Write",
            description="Test",
            permission_level="approval_required",
            input_model=TOOL_REGISTRY["system.get_time"].input_model,
            output_schema={},
            retry_eligible=True,  # Even if misconfigured True, side_effect_class/permission_level blocks retries!
            side_effect_class="external_write",
            handler=flaky_write,
        )
        with pytest.raises(TimeoutError):
            await _invoke_handler_with_timeout(write_tool, {}, db, max_retries=2, base_backoff_s=0.01)
        assert write_attempts["n"] == 1


def test_structured_error_shapes_and_secret_redaction():
    assert is_transient_error(TimeoutError("timed out")) is True
    assert is_transient_error(RuntimeError("429 rate limit exceeded")) is True
    assert is_transient_error(PermissionError("403 forbidden")) is False
    assert is_transient_error(ValueError("bad input")) is False

    err = format_tool_error("weather.current_and_forecast", RuntimeError("HTTP 503 with key sk-proj-SECRET1234567890123456"))
    assert err["ok"] is False
    assert err["error_code"] == "execution_error"
    assert err["retryable"] is True
    assert "SECRET1234567890123456" not in err["message"]
    assert "[REDACTED_CREDENTIAL]" in err["message"]
    assert isinstance(err["hint"], str) and len(err["hint"]) > 5

    perm_err = format_tool_error("calendar.create_event", PermissionError("not connected"))
    assert perm_err["ok"] is False
    assert perm_err["error_code"] == "permission_denied"
    assert perm_err["retryable"] is False


@pytest.mark.asyncio
async def test_new_tools_calculator_weather_timers_automation_propose_and_undo():
    init_db()
    clear_emergency_stop()

    # Verify all new tools are registered with permission levels & timeouts
    expected_new = [
        "weather.current_and_forecast",
        "timers.set",
        "timers.list",
        "timers.cancel",
        "clipboard.read",
        "clipboard.write",
        "audio.set_volume",
        "media.play_pause",
        "utils.calculate",
        "canvas.get_course_syllabus",
        "canvas.list_course_pages",
        "canvas.read_page",
        "canvas.list_files",
        "canvas.get_grades_detail",
        "drive.create_document",
        "drive.append_to_document",
        "tools.undo_last",
        "automation.propose",
    ]
    for tid in expected_new:
        assert tid in TOOL_REGISTRY
        assert TOOL_REGISTRY[tid].timeout_seconds >= 5
        assert len(TOOL_REGISTRY[tid].description) >= 30

    assert TOOL_REGISTRY["drive.create_document"].permission_level == "approval_required"
    assert TOOL_REGISTRY["drive.append_to_document"].permission_level == "approval_required"
    assert TOOL_REGISTRY["tools.undo_last"].permission_level == "approval_required"

    # 1. Safe AST calculator & unit converter
    assert safe_calculate(expression="(12 + 8) * sqrt(16)")["result"] == 80
    assert safe_calculate(value=100, from_unit="c", to_unit="f")["result"] == 212.0
    assert safe_calculate(value=2, from_unit="gb", to_unit="mb")["result"] == 2048.0
    with pytest.raises(ValueError):
        safe_calculate(expression="__import__('os').system('echo hi')")

    # 2. Weather tool (mocked Open-Meteo)
    def _mock_open_meteo(request: httpx.Request) -> httpx.Response:
        if "geocoding-api.open-meteo.com" in str(request.url):
            return httpx.Response(200, json={"results": [{"name": "Ann Arbor", "admin1": "Michigan", "country": "US", "latitude": 42.28, "longitude": -83.74}]})
        return httpx.Response(
            200,
            json={
                "current": {"temperature_2m": 34.5, "apparent_temperature": 28.0, "relative_humidity_2m": 62, "wind_speed_10m": 8.4, "weather_code": 2},
                "daily": {
                    "time": ["2026-12-18"],
                    "weather_code": [2],
                    "temperature_2m_max": [38.0],
                    "temperature_2m_min": [24.0],
                    "precipitation_probability_max": [15],
                },
            },
        )

    real_async_client = httpx.AsyncClient
    with patch(
        "backend.computer.utilities.httpx.AsyncClient",
        side_effect=lambda *a, **kw: real_async_client(transport=httpx.MockTransport(_mock_open_meteo)),
    ):
        with SessionLocal() as db:
            w_out = await request_or_execute_tool(db, "weather.current_and_forecast", {"location": "Ann Arbor, MI", "days": 1})
            assert w_out["status"] == "executed"
            assert w_out["result"]["current"]["temperature"] == 34.5
            assert w_out["result"]["current"]["condition"] == "Partly cloudy"

    # 3. Timers set -> list -> cancel + automation.propose
    with SessionLocal() as db:
        t_set = await request_or_execute_tool(db, "timers.set", {"message": "Check oven", "delay_minutes": 15})
        assert t_set["status"] == "executed"
        timer_id = t_set["result"]["timer_id"]

        t_list = await request_or_execute_tool(db, "timers.list", {})
        assert any(t["timer_id"] == timer_id for t in t_list["result"]["timers"])

        t_cancel = await request_or_execute_tool(db, "timers.cancel", {"timer_id": timer_id})
        assert t_cancel["result"]["cancelled"] is True

        auto_out = await request_or_execute_tool(
            db,
            "automation.propose",
            {
                "name": "Morning Weather Brief",
                "schedule_type": "cron",
                "cron_expression": "0 8 * * *",
                "natural_language_summary": "Every morning at 8 AM",
            },
        )
        assert auto_out["status"] == "executed"
        assert auto_out["result"]["approval_status"] == "pending_approval"
        db.query(ScheduledTask).filter(ScheduledTask.id == auto_out["result"]["task_id"]).delete()
        db.commit()

        # 4. Undo recording & tools.undo_last (via notes.write -> approve -> undo_last -> approve)
        note_name = "undo_test_note_phase.md"
        req_note = await request_or_execute_tool(db, "notes.write", {"filename": note_name, "content": "Hello undo"})
        assert req_note["status"] == "pending_approval"
        dec_note = await decide_tool_approval(db, req_note["approval_id"], approve=True)
        assert dec_note["status"] == "executed"

        appr_row = db.query(ToolActionApproval).filter(ToolActionApproval.id == req_note["approval_id"]).first()
        assert appr_row.undo_payload_json is not None

        undo_req = await request_or_execute_tool(db, "tools.undo_last", {})
        assert undo_req["status"] == "pending_approval"
        undo_dec = await decide_tool_approval(db, undo_req["approval_id"], approve=True)
        assert undo_dec["status"] == "executed"
        assert undo_dec["result"]["undone"] is True
        db.refresh(appr_row)
        assert appr_row.undone is True
