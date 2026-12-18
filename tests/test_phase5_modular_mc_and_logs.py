"""Phase 05 automated tests for expanded telemetry, Minecraft monitoring/safeguards, unified logs, and workspace persistence."""
import json
import tempfile
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api.main import app
from backend.db.database import AppSetting, SessionLocal, init_db
from backend.security.credentials import get_or_create_api_token
from backend.services.minecraft_monitor import parse_minecraft_logs
from backend.services.system_monitor import get_system_metrics


@pytest.mark.asyncio
async def test_expanded_system_metrics_and_telemetry_payload():
    init_db()
    metrics = get_system_metrics()
    assert isinstance(metrics.get("per_core_cpu_percent"), list)
    assert len(metrics["per_core_cpu_percent"]) >= 1
    assert "gpu" in metrics and "status" in metrics["gpu"]
    assert "disk_read_kbps" in metrics
    assert "net_download_kbps" in metrics
    assert isinstance(metrics.get("top_processes"), list)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        res = await client.get("/api/telemetry")
        assert res.status_code == 200
        data = res.json()
        assert "system_history" in data
        assert "history" in data["ai_engine"]
        assert "minecraft" in data
        assert "recent_notifications" in data["ui"]


def test_minecraft_log_parser_and_events():
    with tempfile.TemporaryDirectory() as tmp:
        logs_dir = Path(tmp) / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "latest.log").write_text(
            "\n".join(
                [
                    "[18Nov2026 13:20:01.100] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: AlexWolverine joined the game",
                    "[18Nov2026 13:22:10.200] [Server thread/WARN] [net.minecraft.server.MinecraftServer/]: Can't keep up! Is the server overloaded? Running 4200ms or 84 ticks behind",
                    "[18Nov2026 13:24:00.000] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: AlexWolverine fell from a high place",
                    "[18Nov2026 13:25:30.500] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: AlexWolverine left the game",
                ]
            ),
            encoding="utf-8",
        )
        parsed = parse_minecraft_logs(tmp, max_lines=50)
        assert len(parsed["entries"]) == 4
        assert parsed["overload_count"] == 1
        assert parsed["latest_overload"]["behind_ticks"] == 84
        assert len(parsed["deaths"]) == 1
        assert len(parsed["player_events"]) == 3
        assert parsed["active_sessions"] == []  # joined then left


@pytest.mark.asyncio
async def test_minecraft_control_safeguards_and_command_permission():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        # Unconfirmed control must be denied with 403
        unconfirmed = await client.post(
            "/api/minecraft/control",
            json={"action": "stop", "confirm": False},
        )
        assert unconfirmed.status_code == 403

        # Command execution must fail safely when disabled / unconfigured
        cmd_res = await client.post(
            "/api/minecraft/command",
            json={"command": "list"},
        )
        assert cmd_res.status_code == 403


@pytest.mark.asyncio
async def test_unified_logs_filtering_and_workspace_persistence():
    init_db()
    with SessionLocal() as db:
        orig_ws = db.query(AppSetting).filter(AppSetting.key == "ui_workspace_v2").first()
        orig_ws_json = orig_ws.value_json if orig_ws else None

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
            logs_res = await client.get(
                "/api/logs/unified",
                params={"sources": "baymax_backend,system_monitoring", "severity": "all", "limit": 50},
            )
            assert logs_res.status_code == 200
            logs_data = logs_res.json()
            assert "entries" in logs_data
            assert all(e["source"] in ("baymax_backend", "system_monitoring") for e in logs_data["entries"])

            sample_ws = {
                "theme": "dark",
                "activePreset": "minecraft_server",
                "refreshIntervalMs": 5000,
                "presets": {
                    "overview": [],
                    "ai_monitoring": [],
                    "system_monitoring": [],
                    "minecraft_server": [
                        {
                            "id": "test-pad-1",
                            "moduleId": "minecraft_health",
                            "colSpan": 6,
                            "rowSpan": 1,
                            "density": "expanded",
                            "collapsed": False,
                            "hiddenMetrics": [],
                            "refreshBehavior": "stream",
                        }
                    ],
                    "automations": [],
                    "custom": [],
                },
            }
            put_res = await client.put("/api/workspace", json={"workspace": sample_ws})
            assert put_res.status_code == 200
            assert put_res.json()["saved"] is True

            get_res = await client.get("/api/workspace")
            assert get_res.status_code == 200
            loaded = get_res.json()["workspace"]
            assert loaded["theme"] == "dark"
            assert loaded["activePreset"] == "minecraft_server"
            assert loaded["presets"]["minecraft_server"][0]["id"] == "test-pad-1"
    finally:
        with SessionLocal() as db:
            row = db.query(AppSetting).filter(AppSetting.key == "ui_workspace_v2").first()
            if orig_ws_json is not None and row:
                row.value_json = orig_ws_json
            elif orig_ws_json is None and row:
                db.delete(row)
            db.commit()
