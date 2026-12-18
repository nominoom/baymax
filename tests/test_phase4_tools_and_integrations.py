"""Comprehensive Phase 04 automated tests (mocked HTTP providers + isolated keyring/DB)."""
import base64
import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from httpx import ASGITransport, AsyncClient, MockTransport

from backend.agents.orchestrator import run_multi_step_tool_workflow
from backend.agents.tools import decide_tool_approval, request_or_execute_tool
from backend.api.main import app
from backend.security.credentials import get_or_create_api_token
from backend.db.database import (
    AppSetting,
    IntegrationConfig,
    IntegrationSnapshot,
    NotificationItem,
    SessionLocal,
    ToolActionApproval,
    init_db,
    utc_now,
)
from backend.integrations.adapters import canvas as canvas_adapter
from backend.integrations.adapters import gmail as gmail_adapter
from backend.integrations.adapters import google_calendar as cal_adapter
from backend.integrations.adapters import google_drive as drive_adapter
from backend.security import credentials, google_oauth


@pytest.fixture
def isolated_keyring(monkeypatch):
    """Redirect keyring calls to an ephemeral in-memory dict so Windows Credential Manager stays untouched."""
    mem: dict[tuple[str, str], str] = {}

    def _set(service, key, val):
        mem[(service, key)] = val

    def _get(service, key):
        return mem.get((service, key))

    def _del(service, key):
        if (service, key) in mem:
            del mem[(service, key)]

    monkeypatch.setattr(credentials.keyring, "set_password", _set)
    monkeypatch.setattr(credentials.keyring, "get_password", _get)
    monkeypatch.setattr(credentials.keyring, "delete_password", _del)
    return mem


@pytest.fixture
def clean_integration_state():
    """Restore integration, tool approval, and snapshot tables after each test."""
    init_db()
    with SessionLocal() as db:
        orig_integrations = {
            r.id: {
                "enabled": r.enabled,
                "status": r.status,
                "config_json": r.config_json,
                "account_identifier": r.account_identifier,
                "granted_scopes_json": r.granted_scopes_json,
                "last_verified_at": r.last_verified_at,
                "last_synced_at": r.last_synced_at,
                "last_error": r.last_error,
            }
            for r in db.query(IntegrationConfig).all()
        }
        ext_setting = db.query(AppSetting).filter(AppSetting.key == "external_tools_enabled").first()
        orig_ext_val = ext_setting.value_json if ext_setting else "true"

    yield

    with SessionLocal() as db:
        for row in db.query(IntegrationConfig).all():
            if row.id in orig_integrations:
                for k, v in orig_integrations[row.id].items():
                    setattr(row, k, v)
        db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == "canvas_lms:academic_overview").delete()
        db.query(ToolActionApproval).filter(ToolActionApproval.reason.ilike("%[PHASE4_TEST]%")).delete(
            synchronize_session=False
        )
        db.query(NotificationItem).filter(NotificationItem.source_type == "canvas_lms").delete(
            synchronize_session=False
        )
        ext = db.query(AppSetting).filter(AppSetting.key == "external_tools_enabled").first()
        if ext:
            ext.value_json = orig_ext_val
        db.commit()


def _patch_outbound_httpx(monkeypatch, handler):
    """Patch httpx.AsyncClient in adapters + google_oauth to use MockTransport."""
    real_async_client = httpx.AsyncClient

    def _mock_client(*args, **kwargs):
        kwargs["transport"] = MockTransport(handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(canvas_adapter.httpx, "AsyncClient", _mock_client)
    monkeypatch.setattr(cal_adapter.httpx, "AsyncClient", _mock_client)
    monkeypatch.setattr(gmail_adapter.httpx, "AsyncClient", _mock_client)
    monkeypatch.setattr(drive_adapter.httpx, "AsyncClient", _mock_client)
    monkeypatch.setattr(google_oauth.httpx, "AsyncClient", _mock_client)


@pytest.mark.asyncio
async def test_tool_framework_tiers_validation_expiry_tamper_and_kill_switch(
    isolated_keyring, clean_integration_state
):
    with SessionLocal() as db:
        # 1. Invalid Pydantic parameters -> ValueError
        with pytest.raises(ValueError):
            await request_or_execute_tool(
                db, "notes.write", {"filename": "", "content": "hi"}, reason="[PHASE4_TEST] bad args"
            )

        # 2. Level 3 restricted blocked -> PermissionError
        with pytest.raises(PermissionError):
            await request_or_execute_tool(
                db, "system.shell_exec", {"command": "dir"}, reason="[PHASE4_TEST] blocked"
            )

        # 3. Level 2 approval hash integrity check & rejection on tampering
        queued = await request_or_execute_tool(
            db,
            "notes.write",
            {"filename": "phase4_unit.md", "content": "original safe content"},
            reason="[PHASE4_TEST] write test",
        )
        assert queued["status"] == "pending_approval"
        approval_id = queued["approval_id"]

        row = db.query(ToolActionApproval).filter(ToolActionApproval.id == approval_id).first()
        assert row is not None and row.parameters_hash and row.expires_at is not None
        # Simulate parameter tampering in storage
        row.parameters_json = json.dumps({"filename": "evil.md", "content": "tampered"})
        db.commit()
        with pytest.raises(PermissionError, match="tampering"):
            await decide_tool_approval(db, approval_id, approve=True)

        # 4. Expired approval is rejected cleanly
        queued_exp = await request_or_execute_tool(
            db,
            "notes.write",
            {"filename": "phase4_exp.md", "content": "will expire"},
            reason="[PHASE4_TEST] expiry test",
        )
        exp_row = db.query(ToolActionApproval).filter(ToolActionApproval.id == queued_exp["approval_id"]).first()
        exp_row.expires_at = utc_now() - timedelta(minutes=5)
        db.commit()
        with pytest.raises(ValueError, match="expired"):
            await decide_tool_approval(db, queued_exp["approval_id"], approve=True)

    # 5. Global external tools kill switch & secret redaction
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        toggle_off = await client.post("/api/tools/global-toggle", json={"enabled": False})
        assert toggle_off.status_code == 200
        assert toggle_off.json()["external_tools_enabled"] is False

        blocked_ext = await client.post(
            "/api/tools/invoke",
            json={
                "tool_id": "canvas.list_courses",
                "parameters": {"include_grades": True},
                "reason": "[PHASE4_TEST] should fail when kill switch active",
            },
        )
        assert blocked_ext.status_code == 403
        assert "safety switch" in blocked_ext.json()["detail"].lower()

        toggle_on = await client.post("/api/tools/global-toggle", json={"enabled": True})
        assert toggle_on.json()["external_tools_enabled"] is True

    assert "Bearer" not in credentials.redact_secrets("Auth header Bearer secret_tok_123 failed")
    assert "[REDACTED_CREDENTIAL]" in credentials.redact_secrets("token ya29.abc123xyz failed")


@pytest.mark.asyncio
async def test_canvas_adapter_pagination_snapshot_diff_and_overview(
    monkeypatch, isolated_keyring, clean_integration_state
):
    call_phase = {"round": 1}
    future_1 = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    future_2_old = (datetime.now(timezone.utc) + timedelta(days=4)).isoformat()
    future_2_new = (datetime.now(timezone.utc) + timedelta(days=6)).isoformat()

    def _canvas_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path_only = url.split("?")[0]
        if path_only.endswith("/api/v1/users/self"):
            return httpx.Response(200, json={"id": 42, "name": "Alex Wolverine"})
        if path_only.endswith("/api/v1/courses") and not url.endswith("?page=2"):
            return httpx.Response(
                200,
                headers={"Link": '<https://canvas.example.edu/api/v1/courses?page=2>; rel="next"'},
                json=[
                    {
                        "id": 101,
                        "name": "EECS 482 Operating Systems",
                        "course_code": "EECS482",
                        "enrollments": [{"type": "student", "computed_current_score": 94.5, "computed_current_grade": "A"}],
                    }
                ],
            )
        if path_only.endswith("/api/v1/courses") and url.endswith("?page=2"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 102,
                        "name": "ROB 422 Algorithmic Robotics",
                        "course_code": "ROB422",
                        "enrollments": [{"type": "student", "computed_current_score": 91.0, "computed_current_grade": "A-"}],
                    }
                ],
            )
        if "/courses/101/assignments" in url:
            items = [
                {
                    "id": 9001,
                    "name": "Project 3 Virtual Memory Pager",
                    "due_at": future_1,
                    "points_possible": 100,
                    "html_url": "https://canvas.example.edu/courses/101/assignments/9001",
                    "submission": {"workflow_state": "unsubmitted"},
                },
                {
                    "id": 9002,
                    "name": "Quiz 4 Synchronization",
                    "due_at": future_2_old if call_phase["round"] == 1 else future_2_new,
                    "points_possible": 25,
                    "html_url": "https://canvas.example.edu/courses/101/assignments/9002",
                    "submission": {"workflow_state": "unsubmitted"},
                },
            ]
            if call_phase["round"] == 2:
                items.append(
                    {
                        "id": 9003,
                        "name": "Final Exam Review",
                        "due_at": future_2_new,
                        "points_possible": 50,
                        "submission": {"workflow_state": "unsubmitted"},
                    }
                )
            return httpx.Response(200, json=items)
        if "/courses/102/assignments" in url:
            return httpx.Response(200, json=[])
        if "/api/v1/announcements" in url:
            anns = [
                {
                    "id": 701,
                    "title": "Lab Hours Moved",
                    "context_code": "course_101",
                    "posted_at": datetime.now(timezone.utc).isoformat(),
                    "message": "<p>Office hours are now in Beyster 1670.</p>",
                }
            ]
            if call_phase["round"] == 2:
                anns.append(
                    {
                        "id": 702,
                        "title": "P3 Deadline Extended",
                        "context_code": "course_101",
                        "posted_at": datetime.now(timezone.utc).isoformat(),
                        "message": "<p>Quiz 4 moved back 2 days.</p>",
                    }
                )
            return httpx.Response(200, json=anns)
        return httpx.Response(404, json={"error": "unmocked", "url": url})

    _patch_outbound_httpx(monkeypatch, _canvas_handler)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        cfg_res = await client.post(
            "/api/integrations/canvas_lms/configure",
            json={"config": {"base_url": "https://canvas.example.edu"}, "secret_token": "canvas_pat_abc"},
        )
        assert cfg_res.status_code == 200
        assert cfg_res.json()["status"] == "connected", f"Canvas configure failed: {cfg_res.json()}"
        assert cfg_res.json()["account_identifier"] == "Alex Wolverine"

        sync1 = await client.post("/api/integrations/canvas_lms/sync")
        assert sync1.status_code == 200
        assert sync1.json()["courses_count"] == 2
        assert sync1.json()["assignments_count"] == 2

        # Second sync with new assignment + changed deadline + new announcement
        call_phase["round"] = 2
        sync2 = await client.post("/api/integrations/canvas_lms/sync")
        assert sync2.status_code == 200
        assert sync2.json()["assignments_count"] == 3
        assert len(sync2.json()["changes_detected"]) == 3

        overview = await client.get("/api/integrations/canvas_lms/overview")
        assert overview.status_code == 200
        ov = overview.json()
        assert len(ov["courses"]) == 2
        assert len(ov["upcoming_assignments"]) == 3
        assert "Office hours are now in Beyster 1670." in ov["announcements"][0]["message"]

        tel = await client.get("/api/telemetry")
        assert tel.status_code == 200
        assert tel.json()["integrations_summary"]["next_canvas_deadline"] is not None


@pytest.mark.asyncio
async def test_google_oauth_pkce_exchange_refresh_and_revocation(
    monkeypatch, isolated_keyring, clean_integration_state
):
    refresh_called = {"count": 0}
    revoke_called = {"count": 0}

    def _google_auth_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == google_oauth.GOOGLE_TOKEN_URL:
            body = parse_qs(request.content.decode("utf-8"))
            if body.get("grant_type") == ["authorization_code"]:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "ya29.initial_token",
                        "refresh_token": "1//refresh_xyz",
                        "expires_in": 3600,
                        "scope": "openid https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/calendar.readonly https://www.googleapis.com/auth/gmail.readonly",
                    },
                )
            if body.get("grant_type") == ["refresh_token"]:
                refresh_called["count"] += 1
                return httpx.Response(
                    200,
                    json={"access_token": "ya29.refreshed_token", "expires_in": 3600},
                )
        if url == google_oauth.GOOGLE_USERINFO_URL:
            return httpx.Response(200, json={"email": "student@umich.edu"})
        if url.startswith(google_oauth.GOOGLE_REVOKE_URL):
            revoke_called["count"] += 1
            return httpx.Response(200, json={})
        return httpx.Response(404)

    _patch_outbound_httpx(monkeypatch, _google_auth_handler)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        save_res = await client.post(
            "/api/integrations/google/client",
            json={"client_id": "12345.apps.googleusercontent.com"},
        )
        assert save_res.status_code == 200

        start_res = await client.post(
            "/api/integrations/google/start-oauth",
            json={"services": ["google_calendar", "gmail"], "include_write_scopes": False},
        )
        assert start_res.status_code == 200
        start_data = start_res.json()
        assert "code_challenge_method=S256" in start_data["authorization_url"]
        state = start_data["state"]

        cb_res = await client.get(
            "/api/integrations/google/callback",
            params={"code": "auth_code_123", "state": state},
        )
        assert cb_res.status_code == 200
        assert "student@umich.edu" in cb_res.text

        # Simulate expired access token & verify transparent refresh
        bundle = credentials.get_json_secret(google_oauth.GOOGLE_TOKENS_KEY)
        bundle["expires_at"] = 1.0
        credentials.store_json_secret(google_oauth.GOOGLE_TOKENS_KEY, bundle)

        refreshed_tok, _, email = await google_oauth.get_valid_google_access_token("gmail")
        assert refreshed_tok == "ya29.refreshed_token"
        assert email == "student@umich.edu"
        assert refresh_called["count"] == 1

        # Disconnect revokes upstream & wipes keyring
        disc_res = await client.post("/api/integrations/gmail/disconnect")
        assert disc_res.status_code == 200
        assert revoke_called["count"] == 1
        assert credentials.get_json_secret(google_oauth.GOOGLE_TOKENS_KEY) is None


@pytest.mark.asyncio
async def test_calendar_gmail_drive_adapters_and_bounded_orchestrator(
    monkeypatch, isolated_keyring, clean_integration_state
):
    from pypdf import PdfWriter

    # Build a valid minimal single-page PDF in memory for Drive PDF test
    pdf_buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(pdf_buf)
    pdf_bytes = pdf_buf.getvalue()

    credentials.store_json_secret(
        google_oauth.GOOGLE_TOKENS_KEY,
        {
            "access_token": "ya29.valid_mock",
            "refresh_token": "1//refresh_mock",
            "expires_at": 9999999999.0,
            "scopes": [
                "https://www.googleapis.com/auth/calendar.events",
                "https://www.googleapis.com/auth/calendar.readonly",
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/gmail.compose",
                "https://www.googleapis.com/auth/drive.readonly",
            ],
            "account_email": "baymax.tester@gmail.com",
        },
    )

    with SessionLocal() as db:
        for iid in ("google_calendar", "gmail", "google_drive"):
            rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == iid).first()
            rec.status = "connected"
            rec.enabled = True
        db.commit()

    detroit_now = datetime.now(cal_adapter.ZoneInfo("America/Detroit")).replace(minute=0, second=0, microsecond=0)
    busy_start = (detroit_now + timedelta(hours=2)).isoformat()
    busy_end = (detroit_now + timedelta(hours=3)).isoformat()

    plain_mime = base64.urlsafe_b64encode(b"Please review the robotics lab syllabus before Friday.").decode("ascii")

    def _workspace_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        method = request.method
        if "/calendar/v3/calendars/primary/events" in url and method == "GET":
            assert "singleEvents=true" in url
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "evt_1",
                            "summary": "ROB 422 Lecture (Recurring)",
                            "start": {"dateTime": busy_start},
                            "end": {"dateTime": busy_end},
                            "recurringEventId": "master_1",
                            "status": "confirmed",
                        }
                    ]
                },
            )
        if "/calendar/v3/calendars/primary/events" in url and method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                201,
                json={
                    "id": "evt_created_9",
                    "summary": payload["summary"],
                    "start": payload["start"],
                    "end": payload["end"],
                    "htmlLink": "https://calendar.google.com/event?eid=9",
                },
            )
        if "/gmail/v1/users/me/messages?" in url:
            return httpx.Response(200, json={"messages": [{"id": "msg_1"}]})
        if "/gmail/v1/users/me/messages/msg_1" in url:
            return httpx.Response(
                200,
                json={
                    "id": "msg_1",
                    "threadId": "thr_1",
                    "snippet": "Please review...",
                    "labelIds": ["INBOX", "UNREAD"],
                    "payload": {
                        "mimeType": "multipart/mixed",
                        "headers": [
                            {"name": "From", "value": "prof@umich.edu"},
                            {"name": "Subject", "value": "Robotics Lab Update"},
                        ],
                        "parts": [
                            {"mimeType": "text/plain", "body": {"data": plain_mime}},
                            {"mimeType": "application/octet-stream", "filename": "virus.exe", "body": {"data": "AAAA"}},
                        ],
                    },
                },
            )
        if "/gmail/v1/users/me/drafts" in url and method == "POST":
            return httpx.Response(200, json={"id": "draft_77", "message": {"id": "msg_draft_77"}})
        if "/drive/v3/files?" in url:
            return httpx.Response(
                200,
                json={
                    "files": [
                        {"id": "drv_pdf", "name": "Robotics_Spec.pdf", "mimeType": "application/pdf", "size": "1024"},
                        {"id": "drv_doc", "name": "Notes", "mimeType": "application/vnd.google-apps.document"},
                    ]
                },
            )
        if "/drive/v3/files/drv_pdf?" in url and "alt=media" in url:
            return httpx.Response(200, content=pdf_bytes)
        if "/drive/v3/files/drv_pdf" in url:
            return httpx.Response(200, json={"id": "drv_pdf", "name": "Robotics_Spec.pdf", "mimeType": "application/pdf"})
        if "/drive/v3/files/drv_doc/export" in url:
            return httpx.Response(200, text="Exported Google Doc content line 1.")
        if "/drive/v3/files/drv_doc" in url:
            return httpx.Response(
                200,
                json={"id": "drv_doc", "name": "Notes", "mimeType": "application/vnd.google-apps.document"},
            )
        return httpx.Response(404, json={"url": url})

    _patch_outbound_httpx(monkeypatch, _workspace_handler)

    # Calendar availability + Level 2 gated create
    avail = await cal_adapter.find_free_slots(days_ahead=1, min_duration_minutes=60)
    assert avail["events_checked"] == 1
    assert len(avail["free_slots"]) >= 1

    # Gmail safe MIME extraction (skips filename attachments)
    msgs = await gmail_adapter.search_messages(query="Robotics")
    assert msgs[0]["subject"] == "Robotics Lab Update"
    detail = await gmail_adapter.get_message_detail("msg_1")
    assert "robotics lab syllabus" in detail["body_untrusted"].lower()
    assert "virus.exe" not in detail["body_untrusted"]

    # Drive search, Doc export & pypdf extraction
    files = await drive_adapter.search_drive_files("Robotics")
    assert len(files) == 2
    doc = await drive_adapter.read_drive_document("drv_doc")
    assert "Exported Google Doc" in doc["content_untrusted"]
    pdf_doc = await drive_adapter.read_drive_document("drv_pdf")
    assert pdf_doc["mime_type"] == "application/pdf"

    # Orchestrator bounded multi-step plan + Level 2 draft queueing + untrusted wrapping
    with SessionLocal() as db:
        wf = await run_multi_step_tool_workflow(
            db=db,
            user_message="Check my email from prof and find free time on my calendar, also draft an email reply and schedule a meeting",
            conversation_id="conv_phase4_test",
        )
        assert len(wf["tool_events"]) <= 4
        assert len(wf["pending_approvals"]) >= 1  # Level 2 actions queued, NOT executed!
        assert "<untrusted_external_data" in wf["context_block"]
        assert "Robotics Lab Update" in wf["context_block"]
        assert not any(e["tool_id"] == "calendar.create_event" and e["status"] == "executed" for e in wf["tool_events"])

        # Approve queued calendar event / draft through permission manager
        pending_id = wf["pending_approvals"][0]["id"]
        exec_res = await decide_tool_approval(db, pending_id, approve=True)
        assert exec_res["status"] == "executed"
