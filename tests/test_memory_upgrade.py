"""Tests for upgraded long-term memory: word-boundary category fix, LLM extraction & expiry inference,
hybrid FTS5+vector RRF retrieval, supersede logic, core profile sync, memory tools, and nightly consolidation."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient

from backend.agents.tools import TOOL_REGISTRY, clear_emergency_stop, request_or_execute_tool
from backend.api.main import app
from backend.core.settings_cache import get_cached_setting
from backend.db.database import AppSetting, MemoryRecord, NotificationItem, SessionLocal, init_db, utc_now
from backend.memory.manager import (
    _infer_category,
    apply_supersede,
    approve_memory_record,
    consolidate_memories,
    ensure_local_embedding,
    extract_memories_llm,
    infer_expiry_from_text,
    is_trivial_turn,
    parse_extraction_payload,
    purge_expired_memories,
    reciprocal_rank_fusion,
    remove_memory_fts,
    retrieve_relevant_memories,
    sync_memory_fts,
)
from backend.security.credentials import get_or_create_api_token


def test_infer_category_word_boundary_fix():
    # Substring false positives that previously broke categorization
    assert _infer_category("I am happy with how things went today") == "custom"
    assert _infer_category("This is an important detail for later") == "custom"
    assert _infer_category("It looks likely to rain this afternoon") == "custom"
    assert _infer_category("The campus map is helpful") == "custom"

    # True positives still match cleanly
    assert _infer_category("Meeting starts at 3:30 pm") == "dates"
    assert _infer_category("Minecraft server runs on port 25565") == "technical"
    assert _infer_category("I prefer dark monochrome themes") == "preferences"
    assert _infer_category("My EECS 482 exam is next week") == "academic"


def test_extraction_parsing_expiry_inference_and_sensitive_guard():
    # Fixed reference: Monday, 2026-12-14 10:00 America/Detroit
    ref = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("America/Detroit"))
    exp = infer_expiry_from_text("I have an EECS 482 exam Thursday", now_override=ref)
    assert exp is not None
    # Thursday is 2026-12-17 -> expires after end of Friday 2026-12-18
    assert exp.astimezone(ZoneInfo("America/Detroit")).strftime("%Y-%m-%d") == "2026-12-18"

    # Non-timebound text does not get an expiry
    assert infer_expiry_from_text("I prefer concise spoken answers", now_override=ref) is None

    # Parse structured JSON payload (including forced sensitivity on password/token even if model says 'standard')
    raw = json.dumps(
        {
            "candidates": [
                {
                    "content": "My EECS 482 exam is Thursday at 2 pm",
                    "category": "academic",
                    "importance": 5,
                    "expires_at": None,
                    "sensitivity": "standard",
                    "supersedes_id": None,
                    "tags": ["eecs482"],
                },
                {
                    "content": "My router password is hunter2",
                    "category": "technical",
                    "importance": 4,
                    "expires_at": None,
                    "sensitivity": "standard",  # Model wrongly marked standard
                    "supersedes_id": None,
                },
            ]
        }
    )
    parsed = parse_extraction_payload(raw, now_override=ref)
    assert len(parsed) == 2
    assert parsed[0]["category"] == "academic"
    assert parsed[0]["expires_at"] is not None
    assert parsed[1]["sensitivity"] == "sensitive"
    assert "sensitive" in parsed[1]["tags"]
    assert is_trivial_turn("thanks!") is True
    assert is_trivial_turn("My favorite editor is Neovim on Windows 11.") is False


@pytest.mark.asyncio
async def test_llm_extraction_never_auto_approves_sensitive_even_when_toggle_enabled():
    init_db()
    with SessionLocal() as db:
        row = db.query(AppSetting).filter(AppSetting.key == "memory_auto_approve_non_sensitive").first()
        prev_val = row.value_json if row else "false"
        if row:
            row.value_json = "true"
        else:
            db.add(AppSetting(key="memory_auto_approve_non_sensitive", value_json="true", category="memory"))
        db.commit()

        fake_json = json.dumps(
            {
                "candidates": [
                    {
                        "content": "I prefer 24-hour timestamps in logs",
                        "category": "preferences",
                        "importance": 3,
                        "expires_at": None,
                        "sensitivity": "standard",
                        "supersedes_id": None,
                    },
                    {
                        "content": "My bank account routing number is 123456789",
                        "category": "custom",
                        "importance": 4,
                        "expires_at": None,
                        "sensitivity": "standard",
                        "supersedes_id": None,
                    },
                ]
            }
        )
        fake_resp = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=fake_json))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, prompt_tokens_details=None),
        )
        fake_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value=fake_resp)))
        )

        created_ids = []
        try:
            with patch("backend.ai.openai_client.get_openai_api_key", return_value="sk-test-12345678901234567890"), \
                 patch("backend.ai.openai_client.openai_engine.get_client", return_value=fake_client), \
                 patch("backend.memory.manager.get_cached_setting", side_effect=lambda _db, k, d=None: "local" if k == "memory_embedding_provider" else (True if k in ("memory_auto_approve_non_sensitive", "auto_extract_memory_candidates") else d)):
                res = await extract_memories_llm(
                    db=db,
                    user_message="I prefer 24-hour timestamps and my bank account routing number is 123456789",
                    assistant_message="Got it.",
                    conversation_id="conv_ext_test",
                )
            assert len(res) == 2
            created_ids = [r["id"] for r in res]
            non_sens = next(r for r in res if "24-hour" in r["content"])
            sens = next(r for r in res if "routing number" in r["content"])
            assert non_sens["approved"] is True
            assert sens["approved"] is False  # NEVER auto-approved!
            assert sens["sensitivity"] == "sensitive"
        finally:
            for mid in created_ids:
                remove_memory_fts(db, mid)
                db.query(MemoryRecord).filter(MemoryRecord.id == mid).delete()
            if row:
                row.value_json = prev_val
            db.commit()


def test_rrf_ranking_supersede_logic_and_no_hot_path_purge():
    init_db()
    # Pure RRF math test: item 'b' present in both lists beats single-list rank 1 items
    scores = reciprocal_rank_fusion(["a", "b", "c"], ["b", "d", "a"], k=60)
    assert scores["b"] > scores["c"]
    assert scores["b"] > scores["d"]

    with SessionLocal() as db:
        m_old = MemoryRecord(
            content="My Minecraft server uses 8GB RAM allocation",
            category="technical",
            approved=True,
            importance=3,
        )
        m_new = MemoryRecord(
            content="My Minecraft server uses 16GB RAM allocation on NeoForge",
            category="technical",
            approved=True,
            importance=5,
        )
        m_expired = MemoryRecord(
            content="Expired quiz reminder for yesterday",
            category="dates",
            approved=True,
            importance=4,
            expires_at=utc_now() - timedelta(days=1),
        )
        for m in (m_old, m_new, m_expired):
            ensure_local_embedding(m)
            db.add(m)
        db.commit()
        for m in (m_old, m_new, m_expired):
            db.refresh(m)
            sync_memory_fts(db, m)
        db.commit()

        try:
            # Supersede m_old with m_new
            assert apply_supersede(db, m_old.id, m_new) is True
            db.commit()

            # Retrieve: must return m_new, exclude m_old (superseded) and m_expired (expired)
            hits = retrieve_relevant_memories(db, "Minecraft server RAM allocation", limit=5, update_access=False)
            hit_ids = [h.id for h in hits]
            assert m_new.id in hit_ids
            assert m_old.id not in hit_ids
            assert m_expired.id not in hit_ids

            # Verify retrieve_relevant_memories did NOT delete m_expired (purge is in daily scheduler!)
            assert db.query(MemoryRecord).filter(MemoryRecord.id == m_expired.id).first() is not None

            # Explicit purge_expired_memories deletes m_expired
            removed = purge_expired_memories(db)
            assert removed >= 1
            assert db.query(MemoryRecord).filter(MemoryRecord.id == m_expired.id).first() is None
        finally:
            for mid in (m_old.id, m_new.id, m_expired.id):
                remove_memory_fts(db, mid)
                db.query(MemoryRecord).filter(MemoryRecord.id == mid).delete()
            db.commit()


@pytest.mark.asyncio
async def test_core_profile_sync_memory_tools_batch_inbox_and_consolidation():
    init_db()
    clear_emergency_stop()
    token = get_or_create_api_token()

    for tid in ("memory.search", "memory.remember", "memory.update", "memory.forget"):
        assert tid in TOOL_REGISTRY
    assert TOOL_REGISTRY["memory.search"].permission_level == "read_only"
    assert TOOL_REGISTRY["memory.forget"].permission_level == "approval_required"

    with SessionLocal() as db:
        orig_profile = get_cached_setting(db, "core_profile", "")
        created_ids = []

        try:
            # 1. memory.remember creates a pending candidate
            rem_out = await request_or_execute_tool(
                db=db,
                tool_id="memory.remember",
                parameters={
                    "content": "My major is Computer Science at Michigan",
                    "category": "academic",
                    "importance": 5,
                    "tags": ["core"],
                },
                reason="Test remember tool",
            )
            assert rem_out["status"] == "executed"
            assert rem_out["result"]["pending_approval"] is True
            cand_id = rem_out["result"]["id"]
            created_ids.append(cand_id)

            # 2. Batch approve via /api/memories/batch -> approves AND updates core_profile!
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://127.0.0.1:8420",
                headers={"Authorization": f"Bearer {token}"},
            ) as client:
                b_res = await client.post("/api/memories/batch", json={"ids": [cand_id], "action": "approve"})
                assert b_res.status_code == 200
                assert b_res.json()["processed"] == 1

            assert "Computer Science at Michigan" in str(get_cached_setting(db, "core_profile", ""))

            # 3. memory.forget ALWAYS requires approval
            forget_out = await request_or_execute_tool(
                db=db,
                tool_id="memory.forget",
                parameters={"memory_id": cand_id},
                reason="Test forget approval gate",
            )
            assert forget_out["status"] == "pending_approval"

            # 4. Consolidation merges near-duplicates and sends weekly digest
            dup_rec = MemoryRecord(
                content="My major is Computer Science at Michigan",
                category="academic",
                approved=True,
                importance=3,
            )
            ensure_local_embedding(dup_rec)
            db.add(dup_rec)
            db.commit()
            db.refresh(dup_rec)
            created_ids.append(dup_rec.id)

            cons = consolidate_memories(db, force_weekly_digest=True)
            assert cons["duplicates_merged"] >= 1
            assert cons["weekly_digest_sent"] is True
            db.refresh(dup_rec)
            assert dup_rec.superseded_by is not None
        finally:
            for mid in created_ids:
                remove_memory_fts(db, mid)
                db.query(MemoryRecord).filter(MemoryRecord.id == mid).delete()
            row = db.query(AppSetting).filter(AppSetting.key == "core_profile").first()
            if row:
                row.value_json = json.dumps(orig_profile)
            db.query(NotificationItem).filter(NotificationItem.title == "What I Learned This Week").delete()
            db.commit()
