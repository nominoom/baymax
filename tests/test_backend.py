"""Comprehensive test suite for Baymax Backend (API, SQLite persistence, Memory, Scheduler, Tools, Settings)."""
import json
import pytest

from backend.api.main import app
from backend.db.database import init_db
from backend.security.credentials import get_or_create_api_token


@pytest.mark.asyncio
async def test_health_endpoint():
    init_db()
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        res = await client.get("/api/health")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "ok"
        assert data["service"] == "Baymax Personal AI Assistant"
        assert "ollama" in data
        assert "system" in data
        assert data["system"]["ram_total_gb"] > 0


@pytest.mark.asyncio
async def test_dashboard_overview():
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        res = await client.get("/api/dashboard")
        assert res.status_code == 200
        data = res.json()
        assert "ai_engine" in data
        assert "counts" in data
        assert "upcoming_tasks" in data
        assert len(data["upcoming_tasks"]) >= 3


@pytest.mark.asyncio
async def test_conversation_lifecycle_and_search():
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        res = await client.post("/api/conversations", json={"title": "EECS 482 Operating Systems Study", "model": "qwen3:4b"})
        assert res.status_code == 200
        conv = res.json()
        conv_id = conv["id"]
        assert conv["title"] == "EECS 482 Operating Systems Study"

        patch_res = await client.patch(f"/api/conversations/{conv_id}", json={"pinned": True, "title": "EECS 482 Threads & Locks"})
        assert patch_res.status_code == 200
        assert patch_res.json()["pinned"] is True
        assert patch_res.json()["title"] == "EECS 482 Threads & Locks"

        search_res = await client.get("/api/conversations", params={"q": "Threads"})
        assert search_res.status_code == 200
        assert any(c["id"] == conv_id for c in search_res.json())

        del_res = await client.delete(f"/api/conversations/{conv_id}")
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True


@pytest.mark.asyncio
async def test_memory_crud_and_filtering():
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        create_res = await client.post(
            "/api/memories",
            json={
                "content": "My Canvas LMS checks run at 4:00 AM and 11:00 PM America/Detroit time.",
                "category": "coursework",
                "source": "manual",
                "retention": "permanent",
                "importance": 5,
                "approved": True,
                "tags": ["canvas", "schedule"],
            },
        )
        assert create_res.status_code == 200
        mem = create_res.json()
        mem_id = mem["id"]
        assert mem["category"] == "coursework"
        assert mem["importance"] == 5

        list_res = await client.get("/api/memories", params={"q": "America/Detroit", "category": "coursework"})
        assert list_res.status_code == 200
        assert any(m["id"] == mem_id for m in list_res.json())

        upd_res = await client.patch(f"/api/memories/{mem_id}", json={"content": "Updated Canvas schedule note", "importance": 4})
        assert upd_res.status_code == 200
        assert upd_res.json()["importance"] == 4

        del_res = await client.delete(f"/api/memories/{mem_id}")
        assert del_res.status_code == 200


@pytest.mark.asyncio
async def test_automations_and_canvas_truthfulness():
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        auto_res = await client.get("/api/automations")
        assert auto_res.status_code == 200
        tasks = auto_res.json()["tasks"]
        canvas_task = next((t for t in tasks if t["routine_key"] == "canvas_monitor"), None)
        assert canvas_task is not None

        run_res = await client.post(f"/api/automations/{canvas_task['id']}/run")
        assert run_res.status_code == 200
        run_data = run_res.json()
        assert run_data["status"] == "success"
        assert "disconnected" in run_data["output_summary"].lower()


@pytest.mark.asyncio
async def test_tool_permissions_and_approval_workflow():
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        restricted_res = await client.post(
            "/api/tools/invoke",
            json={"tool_id": "system.shell_exec", "parameters": {"command": "whoami"}, "reason": "Test restriction"},
        )
        assert restricted_res.status_code == 403

        write_req = await client.post(
            "/api/tools/invoke",
            json={
                "tool_id": "notes.write",
                "parameters": {"filename": "test_note.md", "content": "# Baymax Test Note\nVerified approval flow."},
                "reason": "Save study summary note",
            },
        )
        assert write_req.status_code == 200
        approval_data = write_req.json()
        assert approval_data["status"] == "pending_approval"
        approval_id = approval_data["approval_id"]

        decide_res = await client.post(f"/api/tools/approvals/{approval_id}/decide", json={"approve": True})
        assert decide_res.status_code == 200
        assert decide_res.json()["status"] == "executed"

        search_res = await client.post(
            "/api/tools/invoke",
            json={"tool_id": "notes.search", "parameters": {"query": "Verified approval"}},
        )
        assert search_res.status_code == 200
        assert search_res.json()["status"] == "executed"
        assert search_res.json()["result"]["count"] >= 1


@pytest.mark.asyncio
async def test_settings_persistence():
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        get_res = await client.get("/api/settings")
        assert get_res.status_code == 200
        initial = get_res.json()
        assert "selected_model" in initial

        put_res = await client.put("/api/settings", json={"updates": {"cpu_limit_percent": 70}})
        assert put_res.status_code == 200
        assert put_res.json()["cpu_limit_percent"] == 70
