"""Generic Module Process Supervisor: child venv execution, health polling, crash backoff, SSE events & Emergency STOP."""
from __future__ import annotations

import asyncio
import collections
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

import httpx

from backend.core.config import logger, settings
from backend.modules.manifest import ModuleManifest
from backend.modules.registry import ModuleRegistry, get_or_create_module_token, module_registry
from backend.modules.tools_bridge import sync_module_tools
from backend.services.notifications import create_notification
from backend.services.system_monitor import log_activity


@dataclass
class ManagedModuleProcess:
    module_id: str
    module_dir: Path
    manifest: ModuleManifest
    port: int
    token: str
    state: str = "disabled"  # not_installed | disabled | starting | running | degraded | crashed
    proc: Optional[asyncio.subprocess.Process] = None
    health: Dict[str, Any] = field(default_factory=dict)
    logs: Deque[str] = field(default_factory=lambda: collections.deque(maxlen=250))
    restart_attempts: int = 0
    intentional_stop: bool = False
    _stdout_task: Optional[asyncio.Task[None]] = None
    _health_task: Optional[asyncio.Task[None]] = None
    _events_task: Optional[asyncio.Task[None]] = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class ModuleSupervisor:
    """Supervises plug-in module child processes generically via Module API v1."""

    def __init__(self, registry: Optional[ModuleRegistry] = None) -> None:
        self.registry = registry or module_registry
        self._procs: Dict[str, ManagedModuleProcess] = {}

    def is_module_healthy(self, module_id: str) -> bool:
        mp = self._procs.get(module_id)
        return bool(mp and mp.state == "running")

    def get_module_status(self, module_id: str) -> Dict[str, Any]:
        entry = self.registry.get_entry(module_id)
        if not entry:
            # Clean up any leftover state if module folder was deleted (plug-out)
            self._procs.pop(module_id, None)
            return {"id": module_id, "state": "not_installed", "enabled": False}

        mod_dir, manifest = entry
        enabled = self.registry.is_enabled(module_id)
        mp = self._procs.get(module_id)
        state = mp.state if mp else ("disabled" if not enabled else "stopped")
        health = mp.health if mp else {}
        return {
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "api_version": manifest.api_version,
            "description": manifest.description,
            "icon": manifest.icon,
            "capabilities": manifest.capabilities,
            "ui": manifest.ui.model_dump(),
            "enabled": enabled,
            "state": state,
            "port": mp.port if mp else manifest.entrypoint.default_port,
            "health": health,
            "tools": [t.model_dump() for t in manifest.tools],
            "config": self.registry.get_saved_config(module_id),
            "config_schema": manifest.config_schema,
        }

    def list_modules(self) -> List[Dict[str, Any]]:
        ids = self.registry.list_ids()
        # Unregister any deleted modules cleanly
        for stale_id in list(self._procs.keys()):
            if stale_id not in ids:
                mp = self._procs.pop(stale_id)
                sync_module_tools(mp.manifest, mp.base_url, mp.token, active=False)
        return [self.get_module_status(mid) for mid in ids]

    def _resolve_python(self, mod_dir: Path, venv_rel: str) -> Path:
        win_py = mod_dir / venv_rel / "Scripts" / "python.exe"
        if win_py.exists():
            return win_py
        unix_py = mod_dir / venv_rel / "bin" / "python"
        if unix_py.exists():
            return unix_py
        return Path(sys.executable)

    async def start_module(self, module_id: str) -> Dict[str, Any]:
        entry = self.registry.get_entry(module_id)
        if not entry:
            raise FileNotFoundError(f"Module '{module_id}' is not installed.")
        mod_dir, manifest = entry
        token = get_or_create_module_token(module_id)
        port = manifest.entrypoint.default_port

        existing = self._procs.get(module_id)
        if existing and existing.proc and existing.proc.returncode is None:
            return self.get_module_status(module_id)

        mp = ManagedModuleProcess(
            module_id=module_id,
            module_dir=mod_dir,
            manifest=manifest,
            port=port,
            token=token,
            state="starting",
            intentional_stop=False,
        )
        self._procs[module_id] = mp

        py_exe = self._resolve_python(mod_dir, manifest.entrypoint.venv)
        env = os.environ.copy()
        env["BAYMAX_HOST_URL"] = f"http://{settings.host}:{settings.port}"
        env["BAYMAX_MODULE_TOKEN"] = token
        env["DISCORD_API_HOST"] = "127.0.0.1"
        env["DISCORD_API_PORT"] = str(port)
        env["PYTHONUNBUFFERED"] = "1"

        # Pass module-specific bot token from keyring if stored under module_<id>_bot_token
        from backend.security.credentials import get_secret

        bot_tok = get_secret(f"module_{module_id}_bot_token")
        if bot_tok:
            env["DISCORD_BOT_TOKEN"] = bot_tok

        mp.proc = await asyncio.create_subprocess_exec(
            str(py_exe),
            "-m",
            manifest.entrypoint.module,
            cwd=str(mod_dir),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        mp._stdout_task = asyncio.create_task(self._pump_stdout(mp))
        mp._health_task = asyncio.create_task(self._poll_health_loop(mp))
        mp._events_task = asyncio.create_task(self._subscribe_events_loop(mp))

        log_activity("system", f"Module '{manifest.name}' starting (PID {mp.proc.pid})", severity="info")
        return self.get_module_status(module_id)

    async def stop_module(self, module_id: str) -> Dict[str, Any]:
        mp = self._procs.get(module_id)
        if not mp:
            return self.get_module_status(module_id)
        mp.intentional_stop = True
        sync_module_tools(mp.manifest, mp.base_url, mp.token, active=False)

        for t in (mp._health_task, mp._events_task, mp._stdout_task):
            if t and not t.done():
                t.cancel()
        if mp.proc and mp.proc.returncode is None:
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    await client.post(
                        f"{mp.base_url}/module/v1/lifecycle/stop",
                        headers={"Authorization": f"Bearer {mp.token}"},
                    )
            except Exception:
                pass
            try:
                mp.proc.terminate()
                await asyncio.wait_for(mp.proc.wait(), timeout=5.0)
            except Exception:
                try:
                    mp.proc.kill()
                except Exception:
                    pass
        mp.state = "disabled" if not self.registry.is_enabled(module_id) else "stopped"
        mp.health = {}
        log_activity("system", f"Module '{mp.manifest.name}' stopped", severity="info")
        return self.get_module_status(module_id)

    async def pause_all_modules(self) -> Dict[str, bool]:
        """Called by Baymax Emergency STOP: pauses outbound actions on all running modules."""
        results: Dict[str, bool] = {}
        for mid, mp in list(self._procs.items()):
            if mp.state not in ("running", "degraded", "starting"):
                continue
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    r = await client.post(
                        f"{mp.base_url}/module/v1/lifecycle/pause",
                        headers={"Authorization": f"Bearer {mp.token}"},
                    )
                    results[mid] = r.status_code == 200
            except Exception:
                results[mid] = False
        return results

    async def resume_all_modules(self) -> Dict[str, bool]:
        results: Dict[str, bool] = {}
        for mid, mp in list(self._procs.items()):
            if mp.state not in ("running", "degraded"):
                continue
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    r = await client.post(
                        f"{mp.base_url}/module/v1/lifecycle/resume",
                        headers={"Authorization": f"Bearer {mp.token}"},
                    )
                    results[mid] = r.status_code == 200
            except Exception:
                results[mid] = False
        return results

    async def start_enabled_modules(self) -> None:
        for mid in self.registry.list_ids():
            if self.registry.is_enabled(mid):
                try:
                    await self.start_module(mid)
                except Exception as exc:
                    logger.warning(f"Auto-start failed for module '{mid}': {exc}")

    async def shutdown_all(self) -> None:
        for mid in list(self._procs.keys()):
            await self.stop_module(mid)

    def get_logs(self, module_id: str) -> List[str]:
        mp = self._procs.get(module_id)
        return list(mp.logs) if mp else []

    def get_managed(self, module_id: str) -> Optional[ManagedModuleProcess]:
        return self._procs.get(module_id)

    async def _pump_stdout(self, mp: ManagedModuleProcess) -> None:
        if not mp.proc or not mp.proc.stdout:
            return
        try:
            while True:
                line = await mp.proc.stdout.readline()
                if not line:
                    break
                mp.logs.append(line.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _poll_health_loop(self, mp: ManagedModuleProcess) -> None:
        headers = {"Authorization": f"Bearer {mp.token}"}
        try:
            while not mp.intentional_stop:
                if mp.proc and mp.proc.returncode is not None:
                    mp.state = "crashed"
                    sync_module_tools(mp.manifest, mp.base_url, mp.token, active=False)
                    if not mp.intentional_stop and mp.restart_attempts < 3:
                        mp.restart_attempts += 1
                        backoff = min(30, 2 ** mp.restart_attempts)
                        logger.warning(
                            f"Module '{mp.module_id}' exited unexpectedly (code {mp.proc.returncode}); "
                            f"restarting in {backoff}s (attempt {mp.restart_attempts}/3)."
                        )
                        await asyncio.sleep(backoff)
                        if not mp.intentional_stop:
                            await self.start_module(mp.module_id)
                    return

                try:
                    async with httpx.AsyncClient(timeout=4.0) as client:
                        resp = await client.get(
                            f"{mp.base_url}{mp.manifest.entrypoint.health_path}",
                            headers=headers,
                        )
                    if resp.status_code == 200:
                        data = resp.json()
                        mp.health = data
                        st = str(data.get("status") or "ready")
                        new_state = "running" if st == "ready" else ("degraded" if st == "degraded" else "starting")
                        if mp.state != new_state:
                            mp.state = new_state
                            sync_module_tools(
                                mp.manifest,
                                mp.base_url,
                                mp.token,
                                active=(new_state in ("running", "degraded")),
                            )
                        mp.restart_attempts = 0
                except Exception:
                    if mp.state == "running":
                        mp.state = "degraded"
                await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            pass

    async def _subscribe_events_loop(self, mp: ManagedModuleProcess) -> None:
        headers = {"Authorization": f"Bearer {mp.token}"}
        try:
            await asyncio.sleep(2.0)
            while not mp.intentional_stop:
                try:
                    async with httpx.AsyncClient(timeout=None) as client:
                        async with client.stream("GET", f"{mp.base_url}/module/v1/events", headers=headers) as resp:
                            if resp.status_code != 200:
                                await asyncio.sleep(5.0)
                                continue
                            async for line in resp.aiter_lines():
                                if mp.intentional_stop:
                                    break
                                if not line.startswith("data:"):
                                    continue
                                try:
                                    ev = json.loads(line[5:].strip())
                                except Exception:
                                    continue
                                etype = str(ev.get("event_type") or "event")
                                if etype == "connected":
                                    continue
                                sev = str(ev.get("severity") or "info")
                                summary = str(ev.get("summary") or "")[:300]
                                log_activity(
                                    "integration",
                                    f"[{mp.manifest.name}] {etype}",
                                    details=summary,
                                    severity=sev if sev in ("info", "warning", "error", "success") else "info",
                                )
                                if sev in ("warning", "error", "critical") or etype in ("raid_detected", "daily_digest"):
                                    create_notification(
                                        category="integration",
                                        title=f"{mp.manifest.name}: {etype.replace('_', ' ').title()}",
                                        message=summary,
                                        severity="error" if sev in ("error", "critical") else "warning",
                                        source_type=f"module:{mp.module_id}",
                                    )
                except asyncio.CancelledError:
                    break
                except Exception:
                    await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            pass


module_supervisor = ModuleSupervisor()
