"""Phase 03 test suite: FTS5 memory retrieval, NL task creation, durable scheduler, notifications & activity timeline."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from backend.api.main import app
from backend.security.credentials import get_or_create_api_token
from backend.automations.nl_parser import parse_natural_language_automation
from backend.automations.scheduler import baymax_scheduler
from backend.db.database import MemoryRecord, ScheduledTask, SessionLocal, TaskExecution, init_db, utc_now
from backend.memory.manager import extract_memory_candidates_from_message, retrieve_relevant_memories
from backend.services.notifications import create_notification


@pytest.mark.asyncio
async def test_phase3_fts5_memory_retrieval_and_deletion_exclusion():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        # Create two distinct approved memories and one unrelated memory
        m1 = (
            await client.post(
                "/api/memories",
                json={
                    "content": "Baymax database uses SQLite WAL mode on the HP EliteBook 840 G8.",
                    "category": "technical",
                    "retention": "permanent",
                    "importance": 5,
                    "approved": True,
                },
            )
        ).json()
        m2 = (
            await client.post(
                "/api/memories",
                json={
                    "content": "My algorithms class EECS 376 starts at 9:00 AM on Mondays.",
                    "category": "academic",
                    "retention": "permanent",
                    "importance": 4,
                    "approved": True,
                },
            )
        ).json()

        with SessionLocal() as db:
            retrieved = retrieve_relevant_memories(db, "What time does EECS 376 class start?", limit=4)
            assert any(r.id == m2["id"] for r in retrieved)
            matched_m2 = next(r for r in retrieved if r.id == m2["id"])
            assert matched_m2.last_accessed_at is not None

        # Delete m2 and verify immediate exclusion from FTS5 and future retrieval
        del_res = await client.delete(f"/api/memories/{m2['id']}")
        assert del_res.status_code == 200

        with SessionLocal() as db:
            fts_rows = db.execute(
                text("SELECT memory_id FROM memories_fts WHERE memory_id = :mid"),
                {"mid": m2["id"]},
            ).fetchall()
            assert len(fts_rows) == 0
            after_del = retrieve_relevant_memories(db, "EECS 376 algorithms", limit=4)
            assert all(r.id != m2["id"] for r in after_del)

        await client.delete(f"/api/memories/{m1['id']}")


def test_phase3_sensitive_memory_and_forget_command():
    init_db()
    with SessionLocal() as db:
        # Sensitive fact must remain unapproved and marked sensitive
        res = extract_memory_candidates_from_message(
            db,
            "Remember that my secret api key for testing is sk-demo-12345.",
            "conv-test",
        )
        cands = res["created_candidates"]
        assert len(cands) == 1
        assert cands[0]["sensitivity"] == "sensitive"

        rec = db.query(MemoryRecord).filter(MemoryRecord.id == cands[0]["id"]).first()
        assert rec is not None
        assert rec.approved is False

        # Clean up candidate
        db.delete(rec)
        db.commit()

        # Approved project memory -> Forget command should propose deletion, not silently wipe
        proj_rec = MemoryRecord(
            content="Project Orion uses PostgreSQL port 5439.",
            category="projects",
            source="manual",
            approved=True,
            importance=4,
        )
        db.add(proj_rec)
        db.commit()
        db.refresh(proj_rec)
        from backend.memory.manager import sync_memory_fts, remove_memory_fts
        sync_memory_fts(db, proj_rec)
        db.commit()

        forget_res = extract_memory_candidates_from_message(
            db,
            "Forget the information about Project Orion.",
            "conv-test",
        )
        assert any(fc["id"] == proj_rec.id for fc in forget_res["forget_candidates"])

        remove_memory_fts(db, proj_rec.id)
        db.delete(proj_rec)
        db.commit()


def test_phase3_nl_automation_parser_examples():
    # 1. One-time tomorrow reminder
    p1 = parse_natural_language_automation("Remind me tomorrow at 8 PM to finish my assignment.")
    assert p1.detected is True
    assert p1.needs_clarification is False
    assert p1.schedule_type == "once"
    assert p1.run_at_iso is not None
    dt1 = datetime.fromisoformat(p1.run_at_iso)
    assert dt1.hour == 20 and dt1.minute == 0

    # 2. Weekly Monday schedule
    p2 = parse_natural_language_automation("Every Monday at 9 AM, summarize my upcoming week.")
    assert p2.detected is True
    assert p2.needs_clarification is False
    assert p2.schedule_type == "cron"
    assert p2.cron_expression == "0 9 * * 1"

    # 3. Hourly interval health check
    p3 = parse_natural_language_automation("Check the server status every hour.")
    assert p3.detected is True
    assert p3.needs_clarification is False
    assert p3.schedule_type == "interval"
    assert p3.interval_seconds == 3600
    assert p3.routine_key == "system_health"

    # 4. Missing schedule info -> must request clarification
    p4 = parse_natural_language_automation("Remind me to submit my lab report.")
    assert p4.detected is True
    assert p4.needs_clarification is True
    assert p4.clarification_question is not None


@pytest.mark.asyncio
async def test_phase3_scheduler_idempotency_canvas_guard_and_pause_all():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        # 1. Canvas monitor must NOT be allowed to activate while disconnected
        auto_data = (await client.get("/api/automations")).json()
        canvas_task = next(t for t in auto_data["tasks"] if t["routine_key"] == "canvas_monitor")
        assert canvas_task["enabled"] is False
        enable_canvas_res = await client.patch(f"/api/automations/{canvas_task['id']}", json={"enabled": True})
        assert enable_canvas_res.status_code == 400

        # 2. Create a system_health task and verify idempotency prevents duplicate scheduled runs
        t_res = await client.post(
            "/api/automations",
            json={
                "name": "Phase 3 Idempotency Health Check",
                "description": "Test health check",
                "routine_key": "system_health",
                "schedule_type": "interval",
                "cron_expression": "0 * * * *",
                "interval_seconds": 3600,
                "enabled": True,
            },
        )
        assert t_res.status_code == 200
        task_id = t_res.json()["id"]

        slot_key = f"{task_id}:2026-11-17T03:30"
        r1 = await baymax_scheduler.execute_task_wrapper(task_id, trigger_type="scheduled", idempotency_key=slot_key)
        assert r1["status"] == "success"
        r2 = await baymax_scheduler.execute_task_wrapper(task_id, trigger_type="scheduled", idempotency_key=slot_key)
        assert r2["status"] == "skipped"

        # 3. Emergency pause-all and resume-all
        p_res = await client.post("/api/automations/pause-all")
        assert p_res.status_code == 200 and p_res.json()["paused"] is True
        res_res = await client.post("/api/automations/resume-all")
        assert res_res.status_code == 200 and res_res.json()["paused"] is False

        await client.delete(f"/api/automations/{task_id}")


@pytest.mark.asyncio
async def test_phase3_notifications_dedup_and_activity_timeline():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        # Deduplication test
        with SessionLocal() as db:
            n1 = create_notification(
                category="warning",
                title="Phase 3 Dedup Alert",
                message="Initial test notification",
                severity="warning",
                dedupe_key="p3_dedup_key_test",
                db=db,
            )
            n2 = create_notification(
                category="warning",
                title="Phase 3 Dedup Alert",
                message="Duplicate within 15m",
                severity="warning",
                dedupe_key="p3_dedup_key_test",
                db=db,
            )
            assert n1 is not None
            assert n2 is None

        notif_list = (await client.get("/api/notifications")).json()
        assert any(n["id"] == n1["id"] for n in notif_list["notifications"])

        read_res = await client.post(f"/api/notifications/{n1['id']}/read")
        assert read_res.status_code == 200 and read_res.json()["read"] is True

        dismiss_res = await client.post(f"/api/notifications/{n1['id']}/dismiss")
        assert dismiss_res.status_code == 200 and dismiss_res.json()["dismissed"] is True

        # Activity timeline returns recorded events
        act_res = await client.get("/api/activity", params={"limit": 20})
        assert act_res.status_code == 200
        assert isinstance(act_res.json(), list)
        assert len(act_res.json()) > 0
