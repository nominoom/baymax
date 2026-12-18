"""Tests for Task 7: Proactive Baymax (fake-clock scheduling, quiet hours, deadline escalation,
unattended Protected approvals, background sub-budget, event triggers, reminders & daily digest)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import pytest

from backend.core.config import settings
from backend.core.settings_cache import invalidate_settings_cache
from backend.db.database import (
    ApiUsageLog,
    AppSetting,
    NotificationItem,
    ProactiveTriggerRule,
    ProactiveTriggerState,
    ScheduledTask,
    SessionLocal,
    ToolActionApproval,
    init_db,
)


def _set_setting(db, key: str, value: Any) -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value_json = json.dumps(value)
    else:
        db.add(AppSetting(key=key, value_json=json.dumps(value), category="test"))
    db.commit()
    invalidate_settings_cache()


# ---------------------------------------------------------------------------
# 1. Fake-Clock Quiet Hours, Presence/DND Suppression & Speech Policy
# ---------------------------------------------------------------------------

def test_proactive_speech_quiet_hours_and_presence_suppression():
    from backend.services.proactive_speech import should_speak_proactively

    init_db()
    db = SessionLocal()
    tz = ZoneInfo(settings.timezone)
    try:
        _set_setting(db, "proactive_speech_enabled", True)
        _set_setting(db, "proactive_dnd_enabled", False)
        _set_setting(db, "notifications_quiet_hours_enabled", True)
        _set_setting(db, "notifications_quiet_start", "22:00")
        _set_setting(db, "notifications_quiet_end", "07:00")
        _set_setting(db, "proactive_min_speech_importance", 75)

        # Fake clock at 23:30 local -> quiet hours -> chime only, never speak
        late_night = datetime(2026, 12, 18, 23, 30, tzinfo=tz)
        d_night = should_speak_proactively(
            db, 90, is_morning_briefing=True, now=late_night, in_meeting=False, fullscreen=False, mic_in_use=False
        )
        assert d_night["speak"] is False
        assert d_night["chime_only"] is True
        assert d_night["reason"] == "quiet_hours"

        # Fake clock at 09:30 local -> clear -> speak
        morning = datetime(2026, 12, 18, 9, 30, tzinfo=tz)
        d_ok = should_speak_proactively(
            db, 85, now=morning, in_meeting=False, fullscreen=False, mic_in_use=False
        )
        assert d_ok["speak"] is True

        # In meeting -> suppressed to chime
        d_meet = should_speak_proactively(
            db, 90, now=morning, in_meeting=True, fullscreen=False, mic_in_use=False
        )
        assert d_meet["speak"] is False and d_meet["reason"] == "in_meeting"

        # Fullscreen game/app -> suppressed to chime
        d_fs = should_speak_proactively(
            db, 90, now=morning, in_meeting=False, fullscreen=True, mic_in_use=False
        )
        assert d_fs["speak"] is False and d_fs["reason"] == "fullscreen_app"

        # Mic in use -> suppressed to chime
        d_mic = should_speak_proactively(
            db, 90, now=morning, in_meeting=False, fullscreen=False, mic_in_use=True
        )
        assert d_mic["speak"] is False and d_mic["reason"] == "mic_in_use"

        # Below importance threshold -> do not speak
        d_low = should_speak_proactively(
            db, 30, now=morning, in_meeting=False, fullscreen=False, mic_in_use=False
        )
        assert d_low["speak"] is False and d_low["reason"] == "below_speech_threshold"
    finally:
        _set_setting(db, "notifications_quiet_hours_enabled", False)
        _set_setting(db, "proactive_dnd_enabled", False)
        db.close()


# ---------------------------------------------------------------------------
# 2. Fake-Clock Canvas Deadline Escalation (24h / 3h / 30m) + Submitted Suppression
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_deadline_escalation_and_submitted_suppression():
    from backend.automations.triggers import check_canvas_deadline_nudges

    init_db()
    db = SessionLocal()
    try:
        db.query(ProactiveTriggerState).filter(
            ProactiveTriggerState.id == "canvas:deadline_nudges_sent"
        ).delete()
        db.query(NotificationItem).filter(NotificationItem.category == "deadline").delete()
        db.commit()

        due_at = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
        assignments = [
            {
                "id": "asgn_unsubmitted_1",
                "name": "Final Project Report",
                "course_name": "EECS 485",
                "due_at": due_at.isoformat(),
                "submitted": False,
            },
            {
                "id": "asgn_submitted_2",
                "name": "Quiz 9",
                "course_name": "EECS 485",
                "due_at": due_at.isoformat(),
                "submission": {"workflow_state": "submitted", "submitted_at": "2026-12-19T12:00:00Z"},
            },
        ]

        # T - 20h -> 24h tier fires once; submitted assignment suppressed
        t_20h = due_at - timedelta(hours=20)
        r1 = await check_canvas_deadline_nudges(db, now=t_20h, assignments_override=assignments)
        assert len(r1["nudges_sent"]) == 1
        assert r1["nudges_sent"][0]["assignment_id"] == "asgn_unsubmitted_1"
        assert r1["nudges_sent"][0]["tier_minutes"] == 1440

        # Polling again at T - 19h does NOT duplicate 24h nudge
        r1_dup = await check_canvas_deadline_nudges(
            db, now=due_at - timedelta(hours=19), assignments_override=assignments
        )
        assert len(r1_dup["nudges_sent"]) == 0

        # Advance fake clock to T - 2h -> 3h (180m) tier escalates
        r2 = await check_canvas_deadline_nudges(
            db, now=due_at - timedelta(hours=2), assignments_override=assignments
        )
        assert len(r2["nudges_sent"]) == 1
        assert r2["nudges_sent"][0]["tier_minutes"] == 180

        # Advance fake clock to T - 20m -> 30m urgent tier escalates
        r3 = await check_canvas_deadline_nudges(
            db, now=due_at - timedelta(minutes=20), assignments_override=assignments
        )
        assert len(r3["nudges_sent"]) == 1
        assert r3["nudges_sent"][0]["tier_minutes"] == 30
    finally:
        db.query(ProactiveTriggerState).filter(
            ProactiveTriggerState.id == "canvas:deadline_nudges_sent"
        ).delete()
        db.query(NotificationItem).filter(NotificationItem.category == "deadline").delete()
        db.commit()
        db.close()


# ---------------------------------------------------------------------------
# 3. Unattended Agent Rule: Protected Tool NEVER Executes, Creates Approval + Notification
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_unattended_routine_never_executes_protected_tool(monkeypatch):
    from backend.agents.openai_agent import run_openai_agent_task_sync
    from backend.ai import openai_client

    init_db()
    db = SessionLocal()
    executed_protected = False

    async def fake_protected_handler(params):
        nonlocal executed_protected
        executed_protected = True
        return {"recycled": True}

    async def fake_stream_chat(*args, **kwargs):
        yield {
            "type": "turn_complete",
            "text": "I'll queue this file recycle for your confirmation.",
            "assistant_message": {"role": "assistant", "content": "I'll queue this file recycle for your confirmation."},
            "tool_uses": [
                {
                    "id": "call_unattended_1",
                    "name": "files__recycle",
                    "input": {
                        "path": "C:\\Baymax\\data\\notes\\old_draft.txt",
                    },
                }
            ],
            "usage": {"input_tokens": 100, "output_tokens": 30, "estimated_cost_usd": 0.0002},
        }

    from backend.agents.tools import TOOL_REGISTRY

    monkeypatch.setattr(openai_client.openai_engine, "stream_turn", fake_stream_chat)
    monkeypatch.setattr(TOOL_REGISTRY["files.recycle"], "handler", fake_protected_handler)

    try:
        db.query(NotificationItem).filter(NotificationItem.category == "approval_required").delete()
        db.commit()

        res = await run_openai_agent_task_sync(
            db=db,
            goal="Clean up old_draft.txt in notes.",
            unattended=True,
            max_cost_usd=0.10,
            usage_source="background",
        )
        assert executed_protected is False
        assert res["pending_approval"] is not None
        approval_id = res["pending_approval"]["id"]

        appr_row = db.query(ToolActionApproval).filter(ToolActionApproval.id == approval_id).first()
        assert appr_row is not None
        assert appr_row.status == "pending"

        notif_row = (
            db.query(NotificationItem)
            .filter(
                NotificationItem.category == "approval_required",
                NotificationItem.source_id == approval_id,
            )
            .first()
        )
        assert notif_row is not None
    finally:
        db.query(NotificationItem).filter(NotificationItem.category == "approval_required").delete()
        db.commit()
        db.close()


# ---------------------------------------------------------------------------
# 4. Separate Capped Background Sub-Budget Protects Interactive Chat
# ---------------------------------------------------------------------------

def test_background_sub_budget_blocks_routines_without_blocking_interactive():
    from backend.ai.openai_client import (
        BudgetExceededError,
        enforce_background_budget_limit,
        enforce_budget_limit,
        record_openai_usage,
    )

    init_db()
    db = SessionLocal()
    added_id = None
    try:
        _set_setting(db, "monthly_budget_usd", 10.0)
        _set_setting(db, "background_routine_monthly_budget_usd", 0.50)

        entry = ApiUsageLog(
            provider="openai",
            model="gpt-5.4-mini",
            input_tokens=1000,
            output_tokens=500,
            estimated_cost_usd=0.55,
            usage_source="background",
        )
        db.add(entry)
        db.commit()
        added_id = entry.id

        # Background routine sub-budget is exceeded
        with pytest.raises(BudgetExceededError):
            enforce_background_budget_limit(db)

        # Interactive monthly budget ($10) is still fine!
        summary = enforce_budget_limit(db)
        assert summary["cutoff_reached"] is False
    finally:
        if added_id:
            db.query(ApiUsageLog).filter(ApiUsageLog.id == added_id).delete()
        _set_setting(db, "background_routine_monthly_budget_usd", 2.0)
        db.commit()
        db.close()


# ---------------------------------------------------------------------------
# 5. Event-Driven Triggers (Gmail Classification + Minecraft Sustained Low TPS)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_event_triggers_email_classification_and_minecraft_low_tps():
    from backend.automations.triggers import (
        classify_email_event,
        evaluate_and_dispatch_triggers,
        poll_minecraft_events,
    )

    init_db()
    db = SessionLocal()
    rule_id = None
    try:
        ev = classify_email_event(
            {
                "id": "msg_1",
                "from": "dr.lee@uni.edu",
                "subject": "Zoom meeting invite: Lab Review",
                "snippet": "Please RSVP for our meeting tomorrow at 2 PM.",
            }
        )
        assert ev["classification"] == "meeting_invite"
        assert ev["actionable"] is True

        rule = ProactiveTriggerRule(
            name="Invite to Calendar Proposal",
            source="gmail",
            condition_json=json.dumps({"classification_in": ["meeting_invite", "deadline"]}),
            agent_instruction="Propose a pending calendar event from this email.",
            enabled=True,
            cooldown_seconds=300,
        )
        db.add(rule)
        db.commit()
        rule_id = rule.id

        called_goals: List[str] = []

        async def fake_runner(_db, instruction: str) -> Dict[str, Any]:
            called_goals.append(instruction)
            return {"response": "Proposed calendar event for Lab Review.", "pending_approval": None}

        t0 = datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)
        dispatched = await evaluate_and_dispatch_triggers(
            db, "gmail", [ev], now=t0, agent_runner=fake_runner
        )
        assert len(dispatched) == 1
        assert len(called_goals) == 1

        # Second call within cooldown (60s later) is suppressed
        dispatched2 = await evaluate_and_dispatch_triggers(
            db, "gmail", [ev], now=t0 + timedelta(seconds=60), agent_runner=fake_runner
        )
        assert len(dispatched2) == 0

        # Minecraft sustained low TPS (fake clock: 0m -> no event; +4m -> low_tps fires)
        db.query(ProactiveTriggerState).filter(
            ProactiveTriggerState.id == "minecraft:health_watch"
        ).delete()
        db.commit()

        r_mc1 = await poll_minecraft_events(
            db, now=t0, low_tps_threshold=17.0, low_tps_minutes=3, status_override={"running": True, "tps": 14.2}
        )
        assert r_mc1["events"] == []

        r_mc2 = await poll_minecraft_events(
            db,
            now=t0 + timedelta(minutes=4),
            low_tps_threshold=17.0,
            low_tps_minutes=3,
            status_override={"running": True, "tps": 13.8},
        )
        assert any(e["event_type"] == "low_tps" for e in r_mc2["events"])
    finally:
        if rule_id:
            db.query(ProactiveTriggerRule).filter(ProactiveTriggerRule.id == rule_id).delete()
        db.query(ProactiveTriggerState).filter(
            ProactiveTriggerState.id == "minecraft:health_watch"
        ).delete()
        db.commit()
        db.close()


# ---------------------------------------------------------------------------
# 6. Reminders (Relative NL Parse, Voice Snooze/Done), "What Did I Miss?", Daily Digest
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reminders_what_did_i_miss_and_daily_digest():
    from backend.automations.nl_parser import parse_natural_language_automation
    from backend.services.notifications import create_notification
    from backend.services.proactive_speech import (
        build_and_send_daily_digest,
        build_what_did_i_miss_summary,
    )
    from backend.services.voice.coordinator import VoiceCoordinator

    init_db()
    # Relative countdown reminder parsing
    parsed = parse_natural_language_automation("remind me in 20 minutes to check the oven")
    assert parsed.detected is True
    assert parsed.routine_key == "spoken_reminder"
    assert parsed.schedule_type == "once"
    assert "check the oven" in parsed.prompt_or_config["message"].lower()

    # Voice snooze / done handling
    vc = VoiceCoordinator()
    vc.set_active_reminder("Check the oven", "Check the oven")
    snooze_reply = await vc._handle_active_reminder_voice_reply("snooze 15 minutes")
    assert snooze_reply is not None and "15 minutes" in snooze_reply

    vc.set_active_reminder("Check the oven", "Check the oven")
    done_reply = await vc._handle_active_reminder_voice_reply("done")
    assert done_reply is not None and "done" in done_reply.lower()

    db = SessionLocal()
    try:
        # Clean up snoozed test task
        db.query(ScheduledTask).filter(ScheduledTask.name.like("Snoozed: Check the oven%")).delete()
        db.query(NotificationItem).filter(NotificationItem.source_type == "test_proactive").delete()
        db.commit()

        # Low-priority notifications batch into one daily digest
        create_notification(
            category="memory_approval",
            title="Low Priority Update A",
            message="Minor note A",
            importance_score=25,
            batched_for_digest=True,
            source_type="test_proactive",
            db=db,
        )
        create_notification(
            category="memory_approval",
            title="Low Priority Update B",
            message="Minor note B",
            importance_score=25,
            batched_for_digest=True,
            source_type="test_proactive",
            db=db,
        )

        missed = build_what_did_i_miss_summary(db)
        assert "unread notification" in missed.lower()

        digest = build_and_send_daily_digest(db, now=datetime(2026, 12, 18, 19, 0, tzinfo=timezone.utc))
        assert digest is not None
        assert "Daily Digest" in digest["title"]
        assert "Low Priority Update A" in digest["message"]
        assert "Low Priority Update B" in digest["message"]
    finally:
        db.query(ScheduledTask).filter(ScheduledTask.name.like("Snoozed: Check the oven%")).delete()
        db.query(NotificationItem).filter(NotificationItem.source_type.in_(["test_proactive", "digest"])).delete()
        db.commit()
        db.close()
