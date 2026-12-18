"""Tests for durable conversational context: tool activity persistence & follow-up resolution,
rolling summaries, voice auto-rotation, attachment compaction, per-tool compactors, and FTS5 search."""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.agents.conversation_memory import (
    SUMMARY_MODEL,
    build_conversation_history_messages,
    build_tool_memo_entry,
    compact_tool_result,
    maybe_update_conversation_summary,
    remove_conversation_fts,
    search_conversation_summaries,
    sync_conversation_fts,
)
from backend.agents.openai_agent import _to_openai_messages
from backend.agents.tools import TOOL_REGISTRY, clear_emergency_stop, request_or_execute_tool
from backend.db.database import Conversation, Message, SessionLocal, init_db, utc_now


def test_per_tool_compactors_always_return_valid_json_with_truncation_hints():
    # 1. Calendar compactor (30 events -> truncated)
    cal_payload = {
        "count": 30,
        "events": [
            {
                "id": f"evt_{i}",
                "summary": f"Event {i}",
                "start": f"2026-12-{1 + (i % 28):02d}T10:00:00-05:00",
                "end": f"2026-12-{1 + (i % 28):02d}T11:00:00-05:00",
                "location": f"Room {i}",
                "description": "Very long description " * 50,
                "status": "confirmed",
            }
            for i in range(30)
        ],
    }
    cal_json = compact_tool_result("calendar.list_events", cal_payload)
    cal_parsed = json.loads(cal_json)
    assert cal_parsed["truncated"] is True
    assert "truncation_hint" in cal_parsed
    assert len(cal_parsed["events"]) == 20
    assert set(cal_parsed["events"][0].keys()) >= {"id", "title", "start", "end", "location"}
    assert "description" not in cal_parsed["events"][0]

    # 2. Gmail compactor (20 messages -> truncated)
    gmail_payload = {
        "count": 20,
        "messages": [
            {
                "id": f"msg_{i}",
                "thread_id": f"thr_{i}",
                "from": f"prof{i}@umich.edu",
                "subject": f"Exam {i}",
                "date": "2026-12-18",
                "snippet": "Important update " * 30,
            }
            for i in range(20)
        ],
    }
    gmail_json = compact_tool_result("gmail.search_messages", gmail_payload)
    gmail_parsed = json.loads(gmail_json)
    assert gmail_parsed["truncated"] is True
    assert "truncation_hint" in gmail_parsed
    assert len(gmail_parsed["messages"]) == 15
    assert set(gmail_parsed["messages"][0].keys()) >= {"id", "from", "subject", "date", "snippet"}

    # 3. Canvas compactor (35 assignments -> truncated)
    canvas_payload = {
        "count": 35,
        "assignments": [
            {
                "id": i,
                "course_name": "EECS 482",
                "name": f"Project {i}",
                "due_at": "2026-12-22T23:59:00Z",
                "workflow_state": "unsubmitted",
                "html_description": "<p>" + ("rubric " * 100) + "</p>",
            }
            for i in range(35)
        ],
    }
    canvas_json = compact_tool_result("canvas.list_assignments", canvas_payload)
    canvas_parsed = json.loads(canvas_json)
    assert canvas_parsed["truncated"] is True
    assert len(canvas_parsed["assignments"]) == 25
    assert set(canvas_parsed["assignments"][0].keys()) >= {"course", "name", "due_at", "status"}

    # 4. Minecraft logs compactor (100 lines -> keeps priority ERROR/WARN + tail)
    mc_logs = [f"[10:00:{i:02d}] [INFO] Tick ok" for i in range(95)]
    mc_logs[10] = "[10:00:10] [ERROR] Watchdog overload detected!"
    mc_logs.extend([f"[10:02:{i:02d}] [INFO] Tail line {i}" for i in range(5)])
    mc_json = compact_tool_result("minecraft.read_logs", {"online": True, "logs": mc_logs})
    mc_parsed = json.loads(mc_json)
    assert mc_parsed["truncated"] is True
    assert any("Watchdog overload" in line for line in mc_parsed["logs"])
    assert any("Tail line 4" in line for line in mc_parsed["logs"])

    # 5. Huge generic payload (50KB) -> valid JSON under max_chars, never sliced mid-JSON
    huge = {"content": "X" * 50000, "nested": [{"k": "Y" * 5000} for _ in range(30)]}
    huge_json = compact_tool_result("files.read", huge, max_chars=4000)
    assert len(huge_json) <= 4000
    huge_parsed = json.loads(huge_json)  # Must be valid JSON!
    assert huge_parsed["truncated"] is True
    assert "truncation_hint" in huge_parsed


def test_tool_activity_persistence_enables_followup_resolution():
    init_db()
    with SessionLocal() as db:
        conv = Conversation(title="Calendar Followup Test", model="gpt-5.4-mini")
        db.add(conv)
        db.commit()
        db.refresh(conv)

        try:
            u1 = Message(conversation_id=conv.id, role="user", content="List my meetings tomorrow.")
            memo = build_tool_memo_entry(
                "calendar.list_events",
                {"days_ahead": 2},
                {
                    "count": 2,
                    "events": [
                        {"id": "evt_alpha_1", "summary": "Lab Meeting", "start": "2026-12-19T10:00:00-05:00"},
                        {"id": "evt_beta_2", "summary": "Dentist", "start": "2026-12-19T14:00:00-05:00"},
                    ],
                },
            )
            a1 = Message(
                conversation_id=conv.id,
                role="assistant",
                content="You have Lab Meeting at 10 AM and Dentist at 2 PM.",
                tool_activity_json=json.dumps([memo]),
            )
            u2 = Message(conversation_id=conv.id, role="user", content="Move the second one to 4 PM.")
            db.add_all([u1, a1, u2])
            db.commit()
            db.refresh(conv)

            history, _ = build_conversation_history_messages(conv)
            oai_msgs = _to_openai_messages("Static prompt", history)

            # Assistant message in rebuilt history contains the persisted event IDs for follow-up resolution
            assistant_msgs = [m for m in oai_msgs if m["role"] == "assistant"]
            assert len(assistant_msgs) == 1
            assert "evt_alpha_1" in assistant_msgs[0]["content"]
            assert "evt_beta_2" in assistant_msgs[0]["content"]
            assert "calendar.list_events" in assistant_msgs[0]["content"]
        finally:
            db.delete(conv)
            db.commit()


@pytest.mark.asyncio
async def test_rolling_summarization_trigger_incremental_and_fts_search():
    init_db()
    clear_emergency_stop()
    assert "conversations.search" in TOOL_REGISTRY
    assert TOOL_REGISTRY["conversations.search"].permission_level == "read_only"

    with SessionLocal() as db:
        conv = Conversation(title="Minecraft Backups Planning", model="gpt-5.4-mini")
        db.add(conv)
        db.commit()
        db.refresh(conv)

        try:
            # 6 turns (12 messages) -> below 12-turn trigger
            for i in range(6):
                db.add(Message(conversation_id=conv.id, role="user", content=f"Turn {i} user question"))
                db.add(Message(conversation_id=conv.id, role="assistant", content=f"Turn {i} assistant reply"))
            db.commit()
            db.refresh(conv)

            did_summarize_early = await maybe_update_conversation_summary(db, conv)
            assert did_summarize_early is False
            assert conv.summary is None

            # Add 8 more turns -> 14 turns (28 messages) > 12-turn threshold!
            for i in range(6, 14):
                db.add(
                    Message(
                        conversation_id=conv.id,
                        role="user",
                        content=f"Turn {i}: Let's schedule Minecraft backups nightly at 3 AM to D:\\Backups.",
                    )
                )
                db.add(
                    Message(
                        conversation_id=conv.id,
                        role="assistant",
                        content=f"Turn {i}: Confirmed nightly Minecraft backups to D:\\Backups at 3 AM.",
                    )
                )
            db.commit()
            db.refresh(conv)

            fake_resp = SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="- Decision: Run nightly Minecraft backups at 3:00 AM to D:\\Backups.\n- Open task: Verify disk space."
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=200, completion_tokens=40, prompt_tokens_details=None),
            )
            fake_client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=fake_resp)))
            )

            with patch("backend.ai.openai_client.get_openai_api_key", return_value="sk-test-12345678901234567890"), \
                 patch("backend.ai.openai_client.openai_engine.get_client", return_value=fake_client):
                did_summarize = await maybe_update_conversation_summary(db, conv)
                assert did_summarize is True
                # Verify cheapest model was used
                call_kwargs = fake_client.chat.completions.create.call_args.kwargs
                assert call_kwargs["model"] == SUMMARY_MODEL

            db.refresh(conv)
            assert conv.summary is not None
            assert "Minecraft backups" in conv.summary
            assert conv.summary_through_message_id is not None

            # Sent history = summary + last ~10 turns (20 messages)
            history, summary_block = build_conversation_history_messages(conv)
            assert "[CONVERSATION SUMMARY" in summary_block
            assert "Minecraft backups" in summary_block
            assert len(history) == 20

            # FTS5 search via conversations.search tool finds our decision
            tool_out = await request_or_execute_tool(
                db=db,
                tool_id="conversations.search",
                parameters={"query": "Minecraft backups"},
                reason="Recall backup decision",
            )
            assert tool_out["status"] == "executed"
            assert any(m["conversation_id"] == conv.id for m in tool_out["result"]["matches"])
        finally:
            remove_conversation_fts(db, conv.id)
            db.delete(conv)
            db.commit()


@pytest.mark.asyncio
async def test_attachment_compaction_and_read_attachment_tool():
    init_db()
    clear_emergency_stop()
    assert "conversations.read_attachment" in TOOL_REGISTRY
    assert TOOL_REGISTRY["conversations.read_attachment"].permission_level == "read_only"

    with SessionLocal() as db:
        conv = Conversation(title="Attachment Compaction Test", model="gpt-5.4-mini")
        db.add(conv)
        db.commit()
        db.refresh(conv)

        try:
            long_doc = (
                "First sentence introduces the server topology. "
                "Second sentence explains the backup policy. "
                "Third sentence sets the retention window to 14 days.\n"
                "Line 4: SECRET_PASSAGE_MARKER = 42\n"
                + "\n".join(f"Line {i}: extra details" for i in range(5, 40))
            )
            att = [{"name": "server_plan.txt", "content": long_doc, "size_bytes": len(long_doc)}]
            m1 = Message(
                conversation_id=conv.id,
                role="user",
                content="Please review this server plan.",
                attachments_json=json.dumps(att),
            )
            m2 = Message(conversation_id=conv.id, role="assistant", content="Reviewed the server plan.")
            m3 = Message(conversation_id=conv.id, role="user", content="What was the secret marker?")
            db.add_all([m1, m2, m3])
            db.commit()
            db.refresh(conv)

            history, _ = build_conversation_history_messages(conv)
            # Older turn (m1) must have its inline text replaced by a 1-line reference!
            assert "[Attachment ref: server_plan.txt" in history[0]["content"]
            assert "SECRET_PASSAGE_MARKER" not in history[0]["content"]
            assert "conversations.read_attachment" in history[0]["content"]

            # Tool pulls the exact passage on demand
            res = await request_or_execute_tool(
                db=db,
                tool_id="conversations.read_attachment",
                parameters={
                    "conversation_id": conv.id,
                    "filename": "server_plan.txt",
                    "query": "SECRET_PASSAGE_MARKER",
                },
                reason="Pull exact passage",
            )
            assert res["status"] == "executed"
            assert len(res["result"]["matches"]) == 1
            assert "SECRET_PASSAGE_MARKER = 42" in res["result"]["matches"][0]["excerpt"]
        finally:
            db.delete(conv)
            db.commit()


@pytest.mark.asyncio
async def test_voice_conversation_auto_rotation_carries_summary_forward():
    init_db()
    with SessionLocal() as db:
        old_conv = Conversation(
            title="Morning Voice Session",
            model="gpt-5.4-mini",
            updated_at=utc_now() - timedelta(hours=6),
        )
        db.add(old_conv)
        db.commit()
        db.refresh(old_conv)

        try:
            db.add(Message(conversation_id=old_conv.id, role="user", content="Remind me to submit EECS 482 lab."))
            db.add(Message(conversation_id=old_conv.id, role="assistant", content="Noted, I will keep EECS 482 lab on your radar."))
            old_conv.updated_at = utc_now() - timedelta(hours=6)
            db.commit()
            db.refresh(old_conv)

            # Force-summarize idle conversation (offline extractive fallback when no key)
            with patch("backend.ai.openai_client.get_openai_api_key", return_value=None):
                updated = await maybe_update_conversation_summary(db, old_conv, force=True)
            assert updated is True
            db.refresh(old_conv)
            assert old_conv.summary and "EECS 482" in old_conv.summary

            # Verify FTS search finds the rotated session summary
            hits = search_conversation_summaries(db, "EECS 482")
            assert any(h["conversation_id"] == old_conv.id for h in hits)
        finally:
            remove_conversation_fts(db, old_conv.id)
            db.delete(old_conv)
            db.commit()
