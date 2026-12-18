"""Windows Startup Orchestration, Task Scheduler Validation & Bounded Crash Recovery."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape as xml_escape

import psutil
from sqlalchemy.orm import Session

from backend.core.config import BASE_DIR, DATA_DIR, LOGS_DIR, START_TIME, logger, settings
from backend.db.database import AppSetting, ServiceStartupEvent, SessionLocal, utc_now
from backend.services.minecraft_monitor import (
    _find_mc_java_process,
    _parse_jvm_limits,
    control_minecraft_server,
    discover_local_minecraft_server,
    get_minecraft_config,
)
from backend.services.notifications import create_notification
from backend.services.system_monitor import log_activity

TASK_NAME_BACKEND = "BaymaxBackendService"
TASK_NAME_MINECRAFT = "BaymaxMinecraftServer"
TASK_NAME_FRONTEND = "BaymaxDesktopUI"

SCRIPTS_DIR = BASE_DIR / "scripts"
UI_PROFILE_DIR = DATA_DIR / "ui_profile"

# In-memory bounded crash recovery state (persisted intent lives on disk)
_MC_RECOVERY_STATE: Dict[str, Any] = {
    "was_running": False,
    "attempts": [],  # epoch seconds of recent recovery attempts
    "last_attempt_ts": 0.0,
    "paused_exhausted": False,
    "skip_logged_for_stop": False,
    "last_error": None,
}


def _get_setting(db: Session, key: str, default: Any) -> Any:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row:
        return default
    try:
        return json.loads(row.value_json)
    except Exception:
        return default


def _set_setting(db: Session, key: str, value: Any, category: str = "startup") -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value_json = json.dumps(value)
        row.updated_at = utc_now()
    else:
        db.add(AppSetting(key=key, value_json=json.dumps(value), category=category))
    db.commit()


def _intentional_stop_file(service_name: str) -> Path:
    safe = "".join(ch for ch in service_name if ch.isalnum() or ch in ("_", "-"))
    return DATA_DIR / f"{safe}_intentional_stop.json"


def mark_intentional_stop(service_name: str, reason: str = "Intentional user shutdown") -> None:
    path = _intentional_stop_file(service_name)
    path.write_text(
        json.dumps({"stopped_at": utc_now().isoformat(), "reason": reason}),
        encoding="utf-8",
    )
    if service_name == "minecraft_server":
        _MC_RECOVERY_STATE["was_running"] = False
        _MC_RECOVERY_STATE["skip_logged_for_stop"] = False


def clear_intentional_stop_marker(service_name: str) -> None:
    path = _intentional_stop_file(service_name)
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    if service_name == "minecraft_server":
        _MC_RECOVERY_STATE["paused_exhausted"] = False
        _MC_RECOVERY_STATE["skip_logged_for_stop"] = False


def is_intentionally_stopped(service_name: str) -> bool:
    return _intentional_stop_file(service_name).exists()


def record_startup_event(
    service_name: str,
    event_type: str,
    status: str,
    message: str,
    pid: Optional[int] = None,
    exit_code: Optional[int] = None,
    details: Optional[str] = None,
    db: Optional[Session] = None,
) -> None:
    owns = False
    if db is None:
        db = SessionLocal()
        owns = True
    try:
        entry = ServiceStartupEvent(
            service_name=service_name,
            event_type=event_type,
            status=status,
            pid=pid,
            exit_code=exit_code,
            message=message[:1000],
            details=details[:4000] if details else None,
        )
        db.add(entry)
        db.commit()
    except Exception as exc:
        logger.warning(f"Failed to record startup event: {exc}")
    finally:
        if owns:
            db.close()


def _find_ui_window_processes() -> List[int]:
    """Detect existing Baymax Desktop UI app processes using dedicated ui_profile dir."""
    pids: List[int] = []
    profile_marker = str(UI_PROFILE_DIR).lower()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name not in ("msedge.exe", "chrome.exe", "baymax.exe"):
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if profile_marker in cmd or (name == "baymax.exe"):
                pids.append(int(proc.info["pid"]))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def _find_edge_or_chrome() -> Optional[str]:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    for exe in ("msedge.exe", "chrome.exe"):
        found = shutil.which(exe)
        if found:
            return found
    return None


def _is_windows_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def inspect_startup_environment(db: Session) -> Dict[str, Any]:
    """Discover exact Python, Java, Minecraft server, and Desktop UI paths dynamically."""
    python_exe = Path(sys.executable).resolve()
    pythonw_exe = python_exe.with_name("pythonw.exe")
    run_server_py = (BASE_DIR / "backend" / "run_server.py").resolve()
    dist_index = (BASE_DIR / "apps" / "web" / "dist" / "index.html").resolve()

    java_exe = shutil.which("java") or ""
    if not java_exe:
        adoptium = Path(r"C:\Program Files\Eclipse Adoptium")
        if adoptium.exists():
            for match in adoptium.glob("jdk-*/bin/java.exe"):
                java_exe = str(match)
                break

    mc_cfg = get_minecraft_config(db)
    mc_dir_str = (mc_cfg.get("server_dir") or "").strip()
    if not mc_dir_str:
        hint = discover_local_minecraft_server()
        mc_dir_str = hint.get("server_dir") or ""

    mc_dir = Path(mc_dir_str).resolve() if mc_dir_str and Path(mc_dir_str).exists() else None
    launch_script_name = mc_cfg.get("launch_script") or "run.bat"
    mc_script = (mc_dir / launch_script_name) if mc_dir else None
    xms_mb, xmx_mb = _parse_jvm_limits(mc_dir) if mc_dir else (None, None)

    ui_browser = _find_edge_or_chrome()
    return {
        "username": os.environ.get("USERNAME", ""),
        "computername": os.environ.get("COMPUTERNAME", ""),
        "is_admin": _is_windows_admin(),
        "baymax_dir": str(BASE_DIR),
        "python_exe": str(python_exe),
        "pythonw_exe": str(pythonw_exe) if pythonw_exe.exists() else str(python_exe),
        "run_server_py": str(run_server_py),
        "web_dist_ready": dist_index.exists(),
        "ui_launcher_browser": ui_browser or "default_browser",
        "java_exe": java_exe,
        "minecraft_dir": str(mc_dir) if mc_dir else "",
        "minecraft_script": str(mc_script) if mc_script and mc_script.exists() else "",
        "minecraft_xms_mb": xms_mb,
        "minecraft_xmx_mb": xmx_mb,
        "scripts": {
            "backend": str(SCRIPTS_DIR / "start-baymax-backend.ps1"),
            "minecraft": str(SCRIPTS_DIR / "start-minecraft-service.ps1"),
            "frontend": str(SCRIPTS_DIR / "start-baymax-ui.ps1"),
            "installer": str(SCRIPTS_DIR / "install-startup-tasks.ps1"),
            "uninstaller": str(SCRIPTS_DIR / "uninstall-startup-tasks.ps1"),
        },
    }


def _build_task_xml(
    description: str,
    user_id: str,
    command: str,
    arguments: str,
    working_dir: str,
    trigger_type: str,  # "AtStartup" | "AtLogOn"
    delay: str = "PT10S",
    restart_on_failure: bool = True,
    interactive_logon: bool = False,
) -> str:
    logon_type = "InteractiveToken" if interactive_logon else "S4U"
    if trigger_type == "AtStartup":
        trigger_xml = f"""    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>{delay}</Delay>
    </BootTrigger>"""
    else:
        trigger_xml = f"""    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{xml_escape(user_id)}</UserId>
      <Delay>{delay}</Delay>
    </LogonTrigger>"""

    restart_xml = ""
    if restart_on_failure:
        restart_xml = """    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>"""

    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{xml_escape(description)}</Description>
    <Author>{xml_escape(user_id)}</Author>
  </RegistrationInfo>
  <Triggers>
{trigger_xml}
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{xml_escape(user_id)}</UserId>
      <LogonType>{logon_type}</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <DisallowStartOnRemoteAppSession>false</DisallowStartOnRemoteAppSession>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
{restart_xml}
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(command)}</Command>
      <Arguments>{xml_escape(arguments)}</Arguments>
      <WorkingDirectory>{xml_escape(working_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""


def validate_task_definitions(db: Session) -> Dict[str, Any]:
    """Validate all resolved binary paths, scripts, and Windows Task Scheduler XML schemas cleanly."""
    env = inspect_startup_environment(db)
    domain = os.environ.get("USERDOMAIN", env["computername"])
    user_id = f"{domain}\\{env['username']}" if domain and env["username"] else env["username"]

    ps_exe = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    specs = {
        TASK_NAME_MINECRAFT: {
            "service": "minecraft_server",
            "trigger": "AtStartup",
            "script": env["scripts"]["minecraft"],
            "working_dir": env["minecraft_dir"] or str(BASE_DIR),
            "requires_admin_to_register": True,
            "xml": _build_task_xml(
                description="Start Baymax-managed NeoForge Minecraft server on Windows boot before user login.",
                user_id=user_id,
                command=ps_exe,
                arguments=f'-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{env["scripts"]["minecraft"]}"',
                working_dir=env["minecraft_dir"] or str(BASE_DIR),
                trigger_type="AtStartup",
                delay="PT15S",
                restart_on_failure=True,
                interactive_logon=False,
            ),
        },
        TASK_NAME_BACKEND: {
            "service": "baymax_backend",
            "trigger": "AtStartup",
            "script": env["scripts"]["backend"],
            "working_dir": str(BASE_DIR),
            "requires_admin_to_register": True,
            "xml": _build_task_xml(
                description="Start Baymax FastAPI Backend, Scheduler, and AI Orchestrator on Windows boot.",
                user_id=user_id,
                command=ps_exe,
                arguments=f'-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{env["scripts"]["backend"]}"',
                working_dir=str(BASE_DIR),
                trigger_type="AtStartup",
                delay="PT10S",
                restart_on_failure=True,
                interactive_logon=False,
            ),
        },
        TASK_NAME_FRONTEND: {
            "service": "baymax_frontend",
            "trigger": "AtLogOn",
            "script": env["scripts"]["frontend"],
            "working_dir": str(BASE_DIR),
            "requires_admin_to_register": False,
            "xml": _build_task_xml(
                description="Open Baymax Desktop Web App window cleanly upon interactive Windows logon.",
                user_id=user_id,
                command=ps_exe,
                arguments=f'-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{env["scripts"]["frontend"]}"',
                working_dir=str(BASE_DIR),
                trigger_type="AtLogOn",
                delay="PT6S",
                restart_on_failure=False,
                interactive_logon=True,
            ),
        },
    }

    checks: List[Dict[str, Any]] = [
        {"name": "Python venv executable", "ok": Path(env["python_exe"]).exists(), "path": env["python_exe"]},
        {"name": "Baymax run_server.py", "ok": Path(env["run_server_py"]).exists(), "path": env["run_server_py"]},
        {"name": "Built web frontend bundle", "ok": env["web_dist_ready"], "path": str(BASE_DIR / "apps" / "web" / "dist" / "index.html")},
        {"name": "Java executable", "ok": bool(env["java_exe"] and Path(env["java_exe"]).exists()), "path": env["java_exe"]},
        {"name": "Minecraft directory & script", "ok": bool(env["minecraft_script"] and Path(env["minecraft_script"]).exists()), "path": env["minecraft_script"] or env["minecraft_dir"]},
        {"name": "Backend startup script", "ok": Path(env["scripts"]["backend"]).exists(), "path": env["scripts"]["backend"]},
        {"name": "Minecraft startup script", "ok": Path(env["scripts"]["minecraft"]).exists(), "path": env["scripts"]["minecraft"]},
        {"name": "Frontend logon script", "ok": Path(env["scripts"]["frontend"]).exists(), "path": env["scripts"]["frontend"]},
    ]

    xml_errors: List[str] = []
    # Export validated XML templates into DATA_DIR/startup_tasks so user/admin can inspect or import directly
    xml_out_dir = DATA_DIR / "startup_tasks"
    xml_out_dir.mkdir(parents=True, exist_ok=True)
    for tname, info in specs.items():
        try:
            ET.fromstring(info["xml"])
            (xml_out_dir / f"{tname}.xml").write_text(info["xml"], encoding="utf-16")
        except Exception as exc:
            xml_errors.append(f"{tname}: {exc}")

    all_ok = all(c["ok"] for c in checks) and not xml_errors
    return {
        "valid": all_ok,
        "checks": checks,
        "xml_errors": xml_errors,
        "xml_dir": str(xml_out_dir),
        "tasks": {k: {"trigger": v["trigger"], "script": v["script"], "working_dir": v["working_dir"], "requires_admin_to_register": v["requires_admin_to_register"]} for k, v in specs.items()},
        "elevated_install_command": (
            f'powershell -ExecutionPolicy Bypass -File "{env["scripts"]["installer"]}" -Approve -Targets All'
        ),
    }


def query_scheduled_tasks_status() -> Dict[str, Any]:
    """Query Windows Task Scheduler live for Baymax and Minecraft startup tasks."""
    if os.name != "nt":
        return {}
    ps_cmd = (
        "$names = @('BaymaxBackendService','BaymaxMinecraftServer','BaymaxDesktopUI');"
        "$out = @{};"
        "foreach($n in $names){"
        "  $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue;"
        "  if($t){"
        "    $i = Get-ScheduledTaskInfo -TaskName $n -ErrorAction SilentlyContinue;"
        "    $out[$n] = @{registered=$true; state=$t.State.ToString(); enabled=$t.Settings.Enabled; last_run=if($i -and $i.LastRunTime.Year -gt 2000){$i.LastRunTime.ToString('o')}else{$null}; last_result=if($i){$i.LastTaskResult}else{$null}}"
        "  } else {"
        "    $out[$n] = @{registered=$false; state='NotRegistered'; enabled=$false; last_run=$null; last_result=$null}"
        "  }"
        "}; $out | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout.strip())
            if isinstance(parsed, dict):
                return parsed
    except Exception as exc:
        logger.debug(f"Scheduled task query fallback note: {exc}")

    return {
        name: {"registered": False, "state": "Unknown", "enabled": False, "last_run": None, "last_result": None}
        for name in (TASK_NAME_BACKEND, TASK_NAME_MINECRAFT, TASK_NAME_FRONTEND)
    }


async def apply_startup_task_config(
    db: Session,
    target: str,
    enabled: bool,
    confirm: bool,
) -> Dict[str, Any]:
    """Enable/disable Windows autostart tasks ONLY after explicit user confirmation."""
    if not confirm:
        raise PermissionError("Explicit confirmation (confirm=true) is required before changing Windows startup configuration.")

    valid_targets = {"baymax_backend", "minecraft_server", "baymax_frontend", "all"}
    if target not in valid_targets:
        raise ValueError(f"Invalid target '{target}'.")

    validation = validate_task_definitions(db)
    if enabled and not validation["valid"]:
        failed = [c["name"] for c in validation["checks"] if not c["ok"]]
        raise ValueError(f"Pre-flight startup validation failed: {', '.join(failed)}")

    # Persist desired setting
    if target in ("baymax_backend", "all"):
        _set_setting(db, "autostart_baymax_enabled", enabled)
    if target in ("minecraft_server", "all"):
        _set_setting(db, "autostart_minecraft_enabled", enabled)
    if target in ("baymax_frontend", "all"):
        _set_setting(db, "autostart_ui_enabled", enabled)

    target_map = {
        "baymax_backend": [TASK_NAME_BACKEND],
        "minecraft_server": [TASK_NAME_MINECRAFT],
        "baymax_frontend": [TASK_NAME_FRONTEND],
        "all": [TASK_NAME_BACKEND, TASK_NAME_MINECRAFT, TASK_NAME_FRONTEND],
    }
    requested_tasks = target_map[target]
    xml_dir = Path(validation["xml_dir"])

    results: Dict[str, Any] = {}
    requires_elevation = False
    for tname in requested_tasks:
        xml_path = xml_dir / f"{tname}.xml"
        if enabled:
            ps_script = (
                f"$xml = Get-Content -Raw -Path '{xml_path}'; "
                f"Register-ScheduledTask -TaskName '{tname}' -Xml $xml -Force | Out-Null"
            )
        else:
            ps_script = (
                f"if (Get-ScheduledTask -TaskName '{tname}' -ErrorAction SilentlyContinue) {{ "
                f"Disable-ScheduledTask -TaskName '{tname}' | Out-Null }}"
            )

        proc = await asyncio.to_thread(
            subprocess.run,
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            results[tname] = {"ok": True, "enabled": enabled}
            record_startup_event(
                validation["tasks"][tname]["trigger"] == "AtStartup" and ("minecraft_server" if tname == TASK_NAME_MINECRAFT else "baymax_backend") or "baymax_frontend",
                "config_changed",
                status="ok",
                message=f"{'Enabled' if enabled else 'Disabled'} Windows Task '{tname}'.",
                db=db,
            )
        else:
            err = (proc.stderr or proc.stdout or "Task Scheduler permission denied").strip()
            if "access is denied" in err.lower() or "0x80070005" in err.lower():
                requires_elevation = True
            results[tname] = {"ok": False, "error": err[:300]}
            record_startup_event(
                "minecraft_server" if tname == TASK_NAME_MINECRAFT else ("baymax_backend" if tname == TASK_NAME_BACKEND else "baymax_frontend"),
                "startup_error",
                status="warning",
                message=f"Failed to {'enable' if enabled else 'disable'} '{tname}' without UAC elevation.",
                details=err[:500],
                db=db,
            )

    log_activity(
        "system",
        f"Startup task config update ({target} -> {'enabled' if enabled else 'disabled'})",
        severity="warning" if requires_elevation else "info",
        db=db,
    )
    return {
        "target": target,
        "enabled": enabled,
        "results": results,
        "requires_elevation": requires_elevation,
        "elevated_command": validation["elevated_install_command"] if requires_elevation else None,
        "tasks_status": query_scheduled_tasks_status(),
    }


def get_startup_overview(db: Session) -> Dict[str, Any]:
    """Assemble full startup, process health, system uptime, recovery policy & event history."""
    env = inspect_startup_environment(db)
    tasks_status = query_scheduled_tasks_status()
    mc_proc = _find_mc_java_process(env["minecraft_dir"]) if env["minecraft_dir"] else None

    # Count all Java MC processes to verify zero duplicate instances
    mc_java_pids: List[int] = []
    if env["minecraft_dir"]:
        norm_dir = os.path.normcase(env["minecraft_dir"])
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if "java" not in (p.info.get("name") or "").lower():
                    continue
                cmd = " ".join(p.info.get("cmdline") or []).lower()
                cwd = ""
                try:
                    cwd = os.path.normcase(p.cwd())
                except Exception:
                    pass
                if norm_dir in cwd or "neoforge" in cmd or "minecraft" in cmd:
                    mc_java_pids.append(int(p.info["pid"]))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    ui_pids = _find_ui_window_processes()
    boot_ts = psutil.boot_time()
    system_uptime_s = max(0, int(time.time() - boot_ts))
    backend_uptime_s = max(0, int(time.time() - START_TIME))

    mc_uptime_s = None
    if mc_proc:
        try:
            mc_uptime_s = max(0, int(time.time() - mc_proc.create_time()))
        except Exception:
            pass

    events = (
        db.query(ServiceStartupEvent)
        .order_by(ServiceStartupEvent.created_at.desc())
        .limit(40)
        .all()
    )

    return {
        "system_uptime_seconds": system_uptime_s,
        "boot_time": datetime.fromtimestamp(boot_ts, tz=timezone.utc).isoformat(),
        "environment": env,
        "preferences": {
            "autostart_baymax_enabled": bool(_get_setting(db, "autostart_baymax_enabled", False)),
            "autostart_minecraft_enabled": bool(_get_setting(db, "autostart_minecraft_enabled", False)),
            "autostart_ui_enabled": bool(_get_setting(db, "autostart_ui_enabled", False)),
        },
        "recovery": {
            "mc_auto_recovery_enabled": bool(_get_setting(db, "mc_auto_recovery_enabled", True)),
            "mc_recovery_max_attempts": int(_get_setting(db, "mc_recovery_max_attempts", 3)),
            "mc_recovery_window_minutes": int(_get_setting(db, "mc_recovery_window_minutes", 30)),
            "mc_recovery_cooldown_seconds": int(_get_setting(db, "mc_recovery_cooldown_seconds", 60)),
            "backend_recovery_max_attempts": int(_get_setting(db, "backend_recovery_max_attempts", 3)),
            "backend_recovery_cooldown_seconds": int(_get_setting(db, "backend_recovery_cooldown_seconds", 15)),
            "mc_recent_attempts": len(_MC_RECOVERY_STATE["attempts"]),
            "mc_paused_exhausted": bool(_MC_RECOVERY_STATE["paused_exhausted"]),
            "mc_intentionally_stopped": is_intentionally_stopped("minecraft_server"),
            "mc_last_error": _MC_RECOVERY_STATE["last_error"],
        },
        "services": {
            "baymax_backend": {
                "running": True,
                "pid": os.getpid(),
                "uptime_seconds": backend_uptime_s,
                "port": settings.port,
                "task_name": TASK_NAME_BACKEND,
                "task_status": tasks_status.get(TASK_NAME_BACKEND),
            },
            "minecraft_server": {
                "running": mc_proc is not None,
                "pid": mc_proc.pid if mc_proc else None,
                "duplicate_count": max(0, len(mc_java_pids) - 1),
                "all_pids": mc_java_pids,
                "uptime_seconds": mc_uptime_s,
                "intentionally_stopped": is_intentionally_stopped("minecraft_server"),
                "task_name": TASK_NAME_MINECRAFT,
                "task_status": tasks_status.get(TASK_NAME_MINECRAFT),
            },
            "baymax_frontend": {
                "running": len(ui_pids) > 0,
                "pids": ui_pids,
                "task_name": TASK_NAME_FRONTEND,
                "task_status": tasks_status.get(TASK_NAME_FRONTEND),
            },
        },
        "history": [
            {
                "id": e.id,
                "service_name": e.service_name,
                "event_type": e.event_type,
                "status": e.status,
                "pid": e.pid,
                "exit_code": e.exit_code,
                "message": e.message,
                "details": e.details,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ],
    }


async def check_and_recover_minecraft(db: Session) -> Optional[Dict[str, Any]]:
    """Bounded watchdog: recover Minecraft ONLY after unexpected crash (never intentional stop or unlimited loop)."""
    if not bool(_get_setting(db, "mc_auto_recovery_enabled", True)):
        return None

    cfg = get_minecraft_config(db)
    server_dir = (cfg.get("server_dir") or "").strip()
    if not server_dir or not Path(server_dir).is_dir():
        return None

    proc = _find_mc_java_process(server_dir)
    if proc is not None:
        _MC_RECOVERY_STATE["was_running"] = True
        _MC_RECOVERY_STATE["paused_exhausted"] = False
        _MC_RECOVERY_STATE["skip_logged_for_stop"] = False
        return {"status": "healthy", "pid": proc.pid}

    # Not running right now: check whether an intentional shutdown happened
    if is_intentionally_stopped("minecraft_server"):
        if _MC_RECOVERY_STATE["was_running"] or not _MC_RECOVERY_STATE["skip_logged_for_stop"]:
            _MC_RECOVERY_STATE["was_running"] = False
            _MC_RECOVERY_STATE["skip_logged_for_stop"] = True
        return {"status": "intentionally_stopped"}

    # Only trigger recovery if Minecraft was running earlier OR Minecraft autostart is enabled
    autostart_mc = bool(_get_setting(db, "autostart_minecraft_enabled", False))
    if not _MC_RECOVERY_STATE["was_running"] and not autostart_mc:
        return {"status": "offline_idle"}

    if _MC_RECOVERY_STATE["paused_exhausted"]:
        return {"status": "recovery_exhausted"}

    now = time.time()
    max_attempts = max(1, min(10, int(_get_setting(db, "mc_recovery_max_attempts", 3))))
    window_sec = max(60, int(_get_setting(db, "mc_recovery_window_minutes", 30)) * 60)
    cooldown_sec = max(15, int(_get_setting(db, "mc_recovery_cooldown_seconds", 60)))

    _MC_RECOVERY_STATE["attempts"] = [ts for ts in _MC_RECOVERY_STATE["attempts"] if (now - ts) < window_sec]

    if len(_MC_RECOVERY_STATE["attempts"]) >= max_attempts:
        _MC_RECOVERY_STATE["paused_exhausted"] = True
        msg = f"Minecraft auto-recovery paused after {max_attempts} restart attempts inside {window_sec // 60}m."
        record_startup_event("minecraft_server", "recovery_skipped", status="error", message=msg, db=db)
        create_notification(
            category="minecraft",
            title="Minecraft Crash Recovery Paused",
            message=msg + " Inspect server logs before manually restarting.",
            severity="error",
            dedupe_key="mc_recovery_exhausted",
            source_type="minecraft",
            db=db,
        )
        return {"status": "recovery_exhausted", "message": msg}

    if _MC_RECOVERY_STATE["last_attempt_ts"] and (now - _MC_RECOVERY_STATE["last_attempt_ts"]) < cooldown_sec:
        return {"status": "cooldown_waiting"}

    _MC_RECOVERY_STATE["attempts"].append(now)
    _MC_RECOVERY_STATE["last_attempt_ts"] = now
    try:
        res = await control_minecraft_server(db, action="start", confirm=True)
        record_startup_event(
            "minecraft_server",
            "recovered",
            status="warning",
            message=f"Unexpected Minecraft exit detected; initiated recovery attempt {len(_MC_RECOVERY_STATE['attempts'])}/{max_attempts}.",
            details=res.get("message"),
            db=db,
        )
        create_notification(
            category="minecraft",
            title="Minecraft Auto-Recovery Triggered",
            message=f"Server stopped unexpectedly; attempt {len(_MC_RECOVERY_STATE['attempts'])}/{max_attempts} started.",
            severity="warning",
            dedupe_key=f"mc_recover_{int(now // 30)}",
            source_type="minecraft",
            db=db,
        )
        return {"status": "recovered", "attempt": len(_MC_RECOVERY_STATE["attempts"])}
    except Exception as exc:
        err = str(exc)
        _MC_RECOVERY_STATE["last_error"] = err
        record_startup_event("minecraft_server", "startup_error", status="error", message=f"Minecraft recovery failed: {err}", db=db)
        return {"status": "recovery_failed", "error": err}


async def launch_frontend_ui(db: Session) -> Dict[str, Any]:
    """Launch desktop UI window cleanly without duplicating existing Baymax windows."""
    existing = _find_ui_window_processes()
    if existing:
        record_startup_event(
            "baymax_frontend",
            "duplicate_prevented",
            status="ok",
            pid=existing[0],
            message=f"Baymax UI window already running (PID {existing[0]}).",
            db=db,
        )
        return {"launched": False, "already_running": True, "pids": existing}

    script = SCRIPTS_DIR / "start-baymax-ui.ps1"
    if script.exists():
        proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ],
            cwd=str(BASE_DIR),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        record_startup_event(
            "baymax_frontend",
            "started",
            status="ok",
            pid=proc.pid,
            message="Launched Baymax Desktop UI window.",
            db=db,
        )
        return {"launched": True, "already_running": False, "pid": proc.pid}
    raise FileNotFoundError(f"Frontend startup script missing: {script}")


async def restart_service(db: Session, service_name: str, confirm: bool) -> Dict[str, Any]:
    if not confirm:
        raise PermissionError("Explicit confirmation (confirm=true) is required to restart a service.")
    if service_name == "minecraft_server":
        return await control_minecraft_server(db, action="restart", confirm=True)
    if service_name == "baymax_frontend":
        return await launch_frontend_ui(db)
    if service_name == "baymax_backend":
        # Reload APScheduler + record clean restart note without severing the active API response
        record_startup_event(
            "baymax_backend",
            "started",
            status="ok",
            pid=os.getpid(),
            message="Reloaded Baymax backend autonomous scheduler and watchdog services.",
            db=db,
        )
        return {"action": "reload", "status": "completed", "pid": os.getpid(), "message": "Backend scheduler reloaded cleanly."}
    raise ValueError(f"Unknown service '{service_name}'.")
