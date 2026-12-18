"""Tests for Task 8 (Part A): Integrations Expansion — multi-account Google token isolation,
approval-card account labeling, Gmail triage/DOCX/label, Notion, MCP client, and Canvas course digest."""
from __future__ import annotations

import io
import json
import time
import zipfile
from typing import Any, Dict

import pytest

from backend.db.database import IntegrationSnapshot, McpServerConfig, SessionLocal, ToolActionApproval, init_db


# ---------------------------------------------------------------------------
# 1. Multi-Account Google Token Isolation & Approval-Card Account Labeling
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_multi_account_google_token_isolation_and_approval_label(monkeypatch):
    from backend.agents.tools import request_or_execute_tool
    from backend.security import google_oauth

    # In-memory keyring store for strict isolation testing
    store: Dict[str, Any] = {}

    monkeypatch.setattr(google_oauth, "get_json_secret", lambda k: store.get(k))
    monkeypatch.setattr(google_oauth, "store_json_secret", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(google_oauth, "delete_secret", lambda k: store.pop(k, None))

    acc_school = google_oauth.save_google_account_tokens(
        email="student@umich.edu",
        access_token="tok_school_secret_111",
        refresh_token="ref_school",
        expires_at=time.time() + 3600,
        scopes=["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/calendar.events"],
        label="School",
    )
    acc_personal = google_oauth.save_google_account_tokens(
        email="me@gmail.com",
        access_token="tok_personal_secret_222",
        refresh_token="ref_personal",
        expires_at=time.time() + 3600,
        scopes=["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/calendar.events"],
        label="Personal",
    )

    # Verify tokens are stored under distinct namespaced keyring keys
    assert acc_school["account_id"] != acc_personal["account_id"]
    assert store[f"google_oauth_tokens:{acc_school['account_id']}"]["access_token"] == "tok_school_secret_111"
    assert store[f"google_oauth_tokens:{acc_personal['account_id']}"]["access_token"] == "tok_personal_secret_222"

    # Fetching by label returns the isolated token
    tok_s, _, email_s = await google_oauth.get_valid_google_access_token("gmail.send", account="School", require_explicit=True)
    tok_p, _, email_p = await google_oauth.get_valid_google_access_token("gmail.send", account="Personal", require_explicit=True)
    assert tok_s == "tok_school_secret_111" and email_s == "student@umich.edu"
    assert tok_p == "tok_personal_secret_222" and email_p == "me@gmail.com"

    # Write without explicit account when >1 account connected -> rejected with helpful error
    init_db()
    db = SessionLocal()
    from backend.db.database import IntegrationConfig

    gmail_int = db.query(IntegrationConfig).filter(IntegrationConfig.id == "gmail").first()
    prev_gmail_status = gmail_int.status if gmail_int else "disconnected"
    if gmail_int:
        gmail_int.status = "connected"
        db.commit()
    try:
        with pytest.raises(ValueError, match="Multiple Google accounts are connected"):
            await request_or_execute_tool(
                db=db,
                tool_id="gmail.send_message",
                parameters={"to": "prof@umich.edu", "subject": "Hi", "body": "Question"},
                reason="Send email",
            )

        # Write WITH explicit account="School" -> creates Protected approval labeled with School (student@umich.edu)
        out = await request_or_execute_tool(
            db=db,
            tool_id="gmail.send_message",
            parameters={"to": "prof@umich.edu", "subject": "Hi", "body": "Question", "account": "School"},
            reason="Send email to professor",
        )
        assert out["status"] == "pending_approval"
        assert "[Account: School (student@umich.edu)]" in out["reason"]

        row = db.query(ToolActionApproval).filter(ToolActionApproval.id == out["approval_id"]).first()
        assert row is not None and "School (student@umich.edu)" in (row.reason or "")
        db.delete(row)
        db.commit()
    finally:
        if gmail_int:
            gmail_int.status = prev_gmail_status
            db.commit()
        db.close()


# ---------------------------------------------------------------------------
# 2. Gmail DOCX Extraction, Triage Classification & Local Writing Style Learner
# ---------------------------------------------------------------------------

def test_gmail_docx_extraction_triage_and_writing_style():
    from backend.integrations.adapters.gmail import (
        _extract_docx_bytes,
        learn_local_writing_style,
        triage_email_message,
    )

    # Build a minimal valid DOCX in memory
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Syllabus Midterm Date: Oct 14</w:t></w:r></w:p></w:body></w:document>",
        )
    text = _extract_docx_bytes(buf.getvalue())
    assert "Syllabus Midterm Date: Oct 14" in text

    assert triage_email_message({"id": "1", "from": "ta@uni.edu", "subject": "Lab 3 due Friday", "snippet": ""})["triage"] == "deadline"
    assert triage_email_message({"id": "2", "from": "dr.lee@uni.edu", "subject": "Quick question", "snippet": "Can you meet at 3?"})["triage"] == "needs_reply"
    assert triage_email_message({"id": "3", "from": "noreply@promo.com", "subject": "Weekly sale", "snippet": "50% off"})["triage"] == "ignore"

    style = learn_local_writing_style(["Hey Prof,\nSounds good, see you at 3.\nThanks,\nAlex"])
    assert style["sample_count"] == 1
    assert style["greeting"] == "Hey,"
    assert style["signoff"] == "Thanks,"
    assert style["tone"] == "brief"


# ---------------------------------------------------------------------------
# 3. MCP Client Discovery, Default Protected Tier & Untrusted Output Wrapping
# ---------------------------------------------------------------------------

def test_mcp_client_default_protected_tier_and_untrusted_wrapping():
    from backend.agents.openai_agent import is_untrusted_data_tool
    from backend.agents.tools import TOOL_REGISTRY
    from backend.integrations.mcp_client import register_mcp_tools_in_registry

    init_db()
    db = SessionLocal()
    srv_id = None
    try:
        srv = McpServerConfig(
            name="GitHub Local",
            transport="http",
            command_or_url="http://127.0.0.1:9999/mcp",
            trusted=False,
            enabled=True,
            discovered_tools_json=json.dumps([{"name": "list_issues", "description": "List open issues"}]),
        )
        db.add(srv)
        db.commit()
        srv_id = srv.id

        registered = register_mcp_tools_in_registry(db)
        assert "mcp.github_local.list_issues" in registered

        tdef = TOOL_REGISTRY["mcp.github_local.list_issues"]
        # Untrusted MCP server MUST default to Protected tier
        assert tdef.permission_level == "protected"
        # Output MUST be treated as untrusted external data
        assert is_untrusted_data_tool("mcp.github_local.list_issues") is True

        # Marking trusted elevates to managed (not automatic)
        srv.trusted = True
        db.commit()
        register_mcp_tools_in_registry(db)
        assert TOOL_REGISTRY["mcp.github_local.list_issues"].permission_level == "managed"
    finally:
        if srv_id:
            db.query(McpServerConfig).filter(McpServerConfig.id == srv_id).delete()
            db.commit()
        register_mcp_tools_in_registry(db)
        db.close()


# ---------------------------------------------------------------------------
# 4. Notion Adapter & Canvas Course Digest (Mocked APIs)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_notion_tools_registered_and_canvas_course_digest(monkeypatch):
    from backend.agents.openai_agent import is_untrusted_data_tool
    from backend.agents.tools import TOOL_REGISTRY
    from backend.integrations.adapters import canvas as canvas_adapter

    assert TOOL_REGISTRY["notion.search"].permission_level == "read_only"
    assert TOOL_REGISTRY["notion.read_page"].permission_level == "read_only"
    assert TOOL_REGISTRY["notion.create_page"].permission_level == "approval_required"
    assert TOOL_REGISTRY["notion.append_blocks"].permission_level == "approval_required"
    assert is_untrusted_data_tool("notion.read_page") is True

    async def fake_syllabus(_db, cid):
        return {
            "course_id": cid,
            "course_name": "EECS 485",
            "syllabus_text": "Midterm exam on Oct 18, 2026. Final project due Dec 12, 2026.",
        }

    async def fake_free_slots(**kwargs):
        return {
            "free_slots": [
                {"start": "2026-12-19T14:00:00-05:00", "end": "2026-12-19T16:00:00-05:00", "duration_minutes": 120}
            ]
        }

    monkeypatch.setattr(canvas_adapter, "fetch_canvas_course_syllabus", fake_syllabus)
    monkeypatch.setattr("backend.integrations.adapters.google_calendar.find_free_slots", fake_free_slots)

    init_db()
    db = SessionLocal()
    prev_snap = None
    try:
        existing = db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").first()
        payload = json.dumps(
            {
                "upcoming_assignments": [
                    {"id": 10, "course_id": 485, "name": "Project 5 Search Engine", "due_at": "2026-12-21T23:59:00Z"}
                ]
            }
        )
        if existing:
            prev_snap = existing.payload_json
            existing.payload_json = payload
        else:
            db.add(
                IntegrationSnapshot(
                    id="canvas_lms:academic_overview",
                    integration_id="canvas_lms",
                    snapshot_type="academic_overview",
                    payload_json=payload,
                )
            )
        db.commit()

        digest = await canvas_adapter.build_course_digest(db, course_id=485, days_ahead=7)
        assert digest["course_name"] == "EECS 485"
        assert len(digest["syllabus_dates"]) >= 2
        assert len(digest["study_plan"]) == 1
        assert digest["study_plan"][0]["assignment"] == "Project 5 Search Engine"
        assert digest["study_plan"][0]["suggested_slot"] is not None
    finally:
        if prev_snap is not None:
            existing = db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").first()
            if existing:
                existing.payload_json = prev_snap
        else:
            db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").delete()
        db.commit()
        db.close()
