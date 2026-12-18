"""Phase 1 tests: Baymax Module Host — discovery, dynamic tools, external_write safety,
Emergency STOP pause, and plug-in / plug-out (enable, disable, delete folder)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.agents.tools import TOOL_REGISTRY, export_openai_tools
from backend.api.main import app
from backend.db.database import SessionLocal, init_db
from backend.modules.manifest import ModuleManifest, discover_manifests
from backend.modules.registry import ModuleRegistry
from backend.modules.supervisor import ManagedModuleProcess, ModuleSupervisor
from backend.modules.tools_bridge import sync_module_tools
from backend.security.credentials import get_or_create_api_token


def _auth_headers():
    return {
        "Authorization": f"Bearer {get_or_create_api_token()}",
        "Host": "127.0.0.1:8420",
    }


def test_discovers_real_discord_module_manifest():
    client = TestClient(app)
    resp = client.get("/api/modules", headers=_auth_headers())
    assert resp.status_code == 200
    mods = resp.json()["modules"]
    assert any(m["id"] == "discord" for m in mods)


def test_dynamic_tool_registration_enforces_approval_on_external_write_and_vanishes_on_stop(monkeypatch):
    from backend.modules import supervisor as sup_mod

    init_db()
    db = SessionLocal()
    manifest = ModuleManifest.model_validate(
        {
            "id": "demo_mod",
            "name": "Demo Module",
            "version": "1.0.0",
            "api_version": "1",
            "entrypoint": {"module": "demo_mod", "default_port": 8499},
            "tools": [
                {
                    "id": "read_info",
                    "name": "Read Demo Info",
                    "description": "Read demo info.",
                    "permission_level": "read_only",
                    "side_effect_class": "none",
                },
                {
                    "id": "write_thing",
                    "name": "Write Demo Thing",
                    "description": "Write demo thing.",
                    "permission_level": "read_only",  # Attempt to downgrade external_write!
                    "side_effect_class": "external_write",
                },
            ],
        }
    )

    try:
        # Register active tools
        tids = sync_module_tools(manifest, "http://127.0.0.1:8499", "tok_demo", active=True)
        assert "demo_mod.read_info" in tids
        assert "demo_mod.write_thing" in tids

        # Security invariant: external_write MUST NEVER be lower than approval_required
        assert TOOL_REGISTRY["demo_mod.write_thing"].permission_level == "approval_required"
        assert TOOL_REGISTRY["demo_mod.read_info"].permission_level == "read_only"

        # Exported only while healthy
        monkeypatch.setattr(sup_mod.module_supervisor, "is_module_healthy", lambda mid: mid == "demo_mod")
        _, name_map = export_openai_tools(db)
        assert "demo_mod.read_info" in name_map.values()

        # When unhealthy/stopped -> NOT exported
        monkeypatch.setattr(sup_mod.module_supervisor, "is_module_healthy", lambda mid: False)
        _, name_map_stopped = export_openai_tools(db)
        assert "demo_mod.read_info" not in name_map_stopped.values()

        # Unregister on stop/disable -> vanishes completely from TOOL_REGISTRY
        sync_module_tools(manifest, "http://127.0.0.1:8499", "tok_demo", active=False)
        assert "demo_mod.read_info" not in TOOL_REGISTRY
        assert "demo_mod.write_thing" not in TOOL_REGISTRY
    finally:
        sync_module_tools(manifest, "http://127.0.0.1:8499", "tok_demo", active=False)
        db.close()


def test_plug_in_and_plug_out_delete_folder_leaves_baymax_clean(tmp_path: Path):
    # Create an isolated temporary module folder
    mod_dir = tmp_path / "temp_plugin"
    mod_dir.mkdir()
    (mod_dir / "module.json").write_text(
        json.dumps(
            {
                "id": "temp_plugin",
                "name": "Temp Plugin",
                "version": "0.1.0",
                "api_version": "1",
                "entrypoint": {"module": "temp_plugin", "default_port": 8498},
                "tools": [
                    {
                        "id": "ping",
                        "name": "Temp Ping",
                        "description": "Ping",
                        "permission_level": "read_only",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    reg = ModuleRegistry(modules_dir=tmp_path)
    sup = ModuleSupervisor(registry=reg)

    # Plug-in: discovered cleanly
    listed = sup.list_modules()
    assert len(listed) == 1 and listed[0]["id"] == "temp_plugin"

    # Enable & disable state persists in SQLite
    reg.set_enabled("temp_plugin", True)
    assert reg.is_enabled("temp_plugin") is True
    reg.set_enabled("temp_plugin", False)
    assert reg.is_enabled("temp_plugin") is False

    # Plug-out: delete the module folder -> Baymax lists 0 modules with zero errors!
    shutil.rmtree(mod_dir)
    assert sup.list_modules() == []
    assert sup.get_module_status("temp_plugin")["state"] == "not_installed"


@pytest.mark.asyncio
async def test_emergency_stop_pauses_running_module(monkeypatch):
    import httpx

    paused_urls = []

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None):
            paused_urls.append(url)
            return httpx.Response(200, json={"ok": True, "paused": True})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    sup = ModuleSupervisor()
    manifest = ModuleManifest.model_validate(
        {
            "id": "mock_discord",
            "name": "Mock Discord",
            "version": "0.1.0",
            "api_version": "1",
            "entrypoint": {"module": "mock", "default_port": 8497},
        }
    )
    sup._procs["mock_discord"] = ManagedModuleProcess(
        module_id="mock_discord",
        module_dir=Path("."),
        manifest=manifest,
        port=8497,
        token="tok_mock",
        state="running",
    )

    res = await sup.pause_all_modules()
    assert res["mock_discord"] is True
    assert any("/module/v1/lifecycle/pause" in u for u in paused_urls)
