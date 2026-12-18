"""Phase 09 tests: Windows Automatic Startup, Minecraft Lifecycle Guard, Bounded Crash Recovery, and Duplicate Prevention."""
import asyncio
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.api.main import app  # noqa: E402
from backend.db.database import SessionLocal, init_db  # noqa: E402
from backend.security.credentials import get_or_create_api_token  # noqa: E402
from backend.run_server import _acquire_single_instance_mutex, _is_port_in_use  # noqa: E402
from backend.services import startup_manager as sm  # noqa: E402

client = TestClient(
    app,
    base_url="http://127.0.0.1:8420",
    headers={"Authorization": f"Bearer {get_or_create_api_token()}"},
)


def test_environment_inspection_preserves_existing_minecraft_installation():
    """Verify real Baymax & C:\\MinecraftServer paths and NeoForge JVM flags (-Xms4G / -Xmx16G) are detected untouched."""
    init_db()
    with SessionLocal() as db:
        env = sm.inspect_startup_environment(db)

    assert env["baymax_dir"].lower() == str(ROOT).lower()
    assert Path(env["python_exe"]).exists()
    assert Path(env["run_server_py"]).exists()
    assert env["web_dist_ready"] is True
    assert env["java_exe"] and Path(env["java_exe"]).exists()
    assert env["minecraft_dir"].lower() == r"c:\minecraftserver"
    assert Path(env["minecraft_script"]).name.lower() == "run.bat"
    assert env["minecraft_xms_mb"] == 4096
    assert env["minecraft_xmx_mb"] == 16384


def test_task_scheduler_xml_validation_and_dry_script():
    """Validate XML task specs (boot triggers, S4U non-interactive logon, battery & time limits) without altering host Task Scheduler."""
    init_db()
    with SessionLocal() as db:
        val = sm.validate_task_definitions(db)

    assert val["valid"] is True, f"Validation failed: {val['checks']} / {val['xml_errors']}"
    assert val["xml_errors"] == []

    xml_dir = Path(val["xml_dir"])
    for task_name, expected_logon, expected_trigger in [
        ("BaymaxMinecraftServer", "S4U", "BootTrigger"),
        ("BaymaxBackendService", "S4U", "BootTrigger"),
        ("BaymaxDesktopUI", "InteractiveToken", "LogonTrigger"),
    ]:
        xml_file = xml_dir / f"{task_name}.xml"
        assert xml_file.exists(), f"Missing XML: {xml_file}"
        raw = xml_file.read_text(encoding="utf-16")
        root = ET.fromstring(raw)
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        assert root.find(f".//t:{expected_trigger}", ns) is not None
        assert root.findtext(".//t:LogonType", default="", namespaces=ns) == expected_logon
        assert root.findtext(".//t:MultipleInstancesPolicy", default="", namespaces=ns) == "IgnoreNew"
        assert root.findtext(".//t:DisallowStartIfOnBatteries", default="", namespaces=ns) == "false"
        assert root.findtext(".//t:StopIfGoingOnBatteries", default="", namespaces=ns) == "false"
        assert root.findtext(".//t:ExecutionTimeLimit", default="", namespaces=ns) == "PT0S"

    # Run PowerShell installer in -ValidateOnly mode (safe: exits 0, mutates nothing on host)
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "install-startup-tasks.ps1"),
            "-ValidateOnly",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "Validation PASSED" in proc.stdout


def test_startup_api_requires_explicit_confirmation():
    """Changing Windows Task Scheduler startup or restarting services MUST require confirm=True."""
    resp_cfg = client.post(
        "/api/services/startup/configure",
        json={"target": "minecraft_server", "enabled": True, "confirm": False},
    )
    assert resp_cfg.status_code == 403

    resp_restart = client.post(
        "/api/services/minecraft_server/restart",
        json={"confirm": False},
    )
    assert resp_restart.status_code == 403

    status_resp = client.get("/api/services/startup")
    assert status_resp.status_code == 200
    payload = status_resp.json()
    assert payload["services"]["baymax_backend"]["running"] is True
    assert payload["environment"]["minecraft_xmx_mb"] == 16384


def test_bounded_crash_recovery_and_intentional_stop_guard():
    """Verify intentional stops never trigger restart, and unexpected exits trigger bounded retries + exhaustion alert."""
    init_db()
    had_marker = sm.is_intentionally_stopped("minecraft_server")
    saved_state = {
        "was_running": sm._MC_RECOVERY_STATE["was_running"],
        "attempts": list(sm._MC_RECOVERY_STATE["attempts"]),
        "last_attempt_ts": sm._MC_RECOVERY_STATE["last_attempt_ts"],
        "paused_exhausted": sm._MC_RECOVERY_STATE["paused_exhausted"],
        "skip_logged_for_stop": sm._MC_RECOVERY_STATE["skip_logged_for_stop"],
        "last_error": sm._MC_RECOVERY_STATE["last_error"],
    }

    async def _run():
        with SessionLocal() as db:
            # Configure max_attempts=2, cooldown=15s (minimum clamped cooldown) cleanly inside test
            sm._set_setting(db, "mc_auto_recovery_enabled", True, category="startup")
            sm._set_setting(db, "mc_recovery_max_attempts", 2, category="startup")
            sm._set_setting(db, "mc_recovery_window_minutes", 30, category="startup")
            sm._set_setting(db, "mc_recovery_cooldown_seconds", 15, category="startup")

            # 1) Server healthy -> marks was_running = True
            sm.clear_intentional_stop_marker("minecraft_server")
            sm._MC_RECOVERY_STATE["attempts"] = []
            sm._MC_RECOVERY_STATE["last_attempt_ts"] = 0.0
            sm._MC_RECOVERY_STATE["paused_exhausted"] = False

            with patch.object(sm, "_find_mc_java_process", return_value=SimpleNamespace(pid=42424)):
                res = await sm.check_and_recover_minecraft(db)
            assert res == {"status": "healthy", "pid": 42424}

            # 2) Intentional stop -> never triggers restart
            sm.mark_intentional_stop("minecraft_server", reason="Unit test planned shutdown")
            with patch.object(sm, "_find_mc_java_process", return_value=None), patch.object(
                sm, "control_minecraft_server", new=AsyncMock()
            ) as mock_ctrl:
                res_stop = await sm.check_and_recover_minecraft(db)
                assert res_stop == {"status": "intentionally_stopped"}
                mock_ctrl.assert_not_called()

            # 3) Unexpected disappearance after running -> attempt 1 recovers
            sm.clear_intentional_stop_marker("minecraft_server")
            sm._MC_RECOVERY_STATE["was_running"] = True
            with patch.object(sm, "_find_mc_java_process", return_value=None), patch.object(
                sm,
                "control_minecraft_server",
                new=AsyncMock(return_value={"status": "started", "message": "Launched"}),
            ) as mock_ctrl:
                res_r1 = await sm.check_and_recover_minecraft(db)
                assert res_r1 == {"status": "recovered", "attempt": 1}
                mock_ctrl.assert_awaited_once_with(db, action="start", confirm=True)

                # Immediate re-check inside cooldown returns cooldown_waiting
                res_cool = await sm.check_and_recover_minecraft(db)
                assert res_cool == {"status": "cooldown_waiting"}

                # Simulate cooldown elapsed -> attempt 2
                sm._MC_RECOVERY_STATE["last_attempt_ts"] -= 20.0
                res_r2 = await sm.check_and_recover_minecraft(db)
                assert res_r2 == {"status": "recovered", "attempt": 2}

                # Simulate cooldown elapsed after max_attempts=2 reached -> pauses exhaustion cleanly!
                sm._MC_RECOVERY_STATE["last_attempt_ts"] -= 20.0
                res_exh = await sm.check_and_recover_minecraft(db)
                assert res_exh["status"] == "recovery_exhausted"
                assert sm._MC_RECOVERY_STATE["paused_exhausted"] is True

            # Restore default max_attempts=3, cooldown=60s
            sm._set_setting(db, "mc_recovery_max_attempts", 3, category="startup")
            sm._set_setting(db, "mc_recovery_cooldown_seconds", 60, category="startup")

    try:
        asyncio.run(_run())
    finally:
        sm._MC_RECOVERY_STATE.update(saved_state)
        if not had_marker:
            sm.clear_intentional_stop_marker("minecraft_server")


def test_single_instance_mutex_and_port_check():
    """Named Windows kernel Mutex blocks second backend acquire cleanly."""
    import ctypes
    import uuid

    test_mutex = f"Local\\BaymaxBackendTestMutex_{uuid.uuid4().hex[:8]}"
    h1 = _acquire_single_instance_mutex(mutex_name=test_mutex)
    assert h1 not in (None, False)
    try:
        h2 = _acquire_single_instance_mutex(mutex_name=test_mutex)
        assert h2 is False
    finally:
        if h1:
            ctypes.windll.kernel32.CloseHandle(h1)

    # Random high ephemeral port should not report in-use
    assert _is_port_in_use("127.0.0.1", 59997) is False
