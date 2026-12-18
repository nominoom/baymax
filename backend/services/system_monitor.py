"""System telemetry, hardware monitoring, and activity logging for Baymax."""
import json
import os
import platform
import shutil
import subprocess
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional

import psutil
from sqlalchemy.orm import Session

from backend.core.config import BASE_DIR, DATA_DIR, LOGS_DIR, START_TIME, logger, settings
from backend.db.database import ActivityLog, SessionLocal

# Maintain persistent Process handle so cpu_percent(interval=None) yields real deltas
_CURRENT_PROCESS = psutil.Process(os.getpid())
try:
    psutil.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None, percpu=True)
    _CURRENT_PROCESS.cpu_percent(interval=None)
except Exception:
    pass

# Rate calculation state & cached GPU info so polling stays lightweight
_LAST_IO_SAMPLE: Dict[str, Any] = {
    "ts": 0.0,
    "disk_read": 0,
    "disk_write": 0,
    "net_sent": 0,
    "net_recv": 0,
    "disk_read_kbps": 0.0,
    "disk_write_kbps": 0.0,
    "net_upload_kbps": 0.0,
    "net_download_kbps": 0.0,
}
_GPU_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_METRIC_HISTORY: Deque[Dict[str, Any]] = deque(maxlen=1200)


def log_activity(
    event_type: str,
    title: str,
    details: str = "",
    severity: str = "info",
    metadata: Dict[str, Any] | None = None,
    db: Session | None = None,
    source_event: str | None = None,
    status: str = "completed",
    error_details: str | None = None,
    related_task_id: str | None = None,
    related_conversation_id: str | None = None,
) -> None:
    """Record a persistent event into SQLite activity_logs."""
    owns_session = False
    if db is None:
        db = SessionLocal()
        owns_session = True
    try:
        entry = ActivityLog(
            event_type=event_type,
            severity=severity,
            title=title,
            details=details,
            source_event=source_event or event_type,
            status=status,
            error_details=error_details,
            related_task_id=related_task_id,
            related_conversation_id=related_conversation_id,
            metadata_json=json.dumps(metadata or {}),
        )
        db.add(entry)
        db.commit()
    except Exception as exc:
        logger.warning(f"Failed to write activity log: {exc}")
    finally:
        if owns_session:
            db.close()


def _probe_gpu_telemetry() -> Dict[str, Any]:
    """Query GPU metrics via nvidia-smi when available; report unsupported/unavailable truthfully otherwise."""
    now = time.monotonic()
    if _GPU_CACHE["data"] is not None and (now - _GPU_CACHE["ts"]) < 6.0:
        return _GPU_CACHE["data"]

    result: Dict[str, Any] = {
        "available": False,
        "name": "Integrated / Driver Counters Unavailable",
        "utilization_percent": None,
        "vram_used_mb": None,
        "vram_total_mb": None,
        "temperature_c": None,
        "status": "unsupported",
    }

    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            proc = subprocess.run(
                [
                    nvidia_smi,
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                line = proc.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 5:
                    result = {
                        "available": True,
                        "name": parts[0],
                        "utilization_percent": float(parts[1]),
                        "vram_used_mb": float(parts[2]),
                        "vram_total_mb": float(parts[3]),
                        "temperature_c": float(parts[4]),
                        "status": "connected",
                    }
        except Exception:
            pass

    _GPU_CACHE["ts"] = now
    _GPU_CACHE["data"] = result
    return result


def _read_cpu_temperature() -> Optional[float]:
    try:
        sensors = getattr(psutil, "sensors_temperatures", None)
        if not sensors:
            return None
        readings = sensors()
        if not readings:
            return None
        for entries in readings.values():
            for entry in entries:
                if entry.current and entry.current > 0:
                    return round(float(entry.current), 1)
    except Exception:
        return None
    return None


def _compute_io_rates() -> Dict[str, float]:
    now = time.monotonic()
    try:
        disk_io = psutil.disk_io_counters()
        d_read = disk_io.read_bytes if disk_io else 0
        d_write = disk_io.write_bytes if disk_io else 0
    except Exception:
        d_read, d_write = 0, 0

    try:
        net_io = psutil.net_io_counters()
        n_sent = net_io.bytes_sent if net_io else 0
        n_recv = net_io.bytes_recv if net_io else 0
    except Exception:
        n_sent, n_recv = 0, 0

    prev_ts = _LAST_IO_SAMPLE["ts"]
    if prev_ts > 0:
        dt = max(0.2, now - prev_ts)
        _LAST_IO_SAMPLE["disk_read_kbps"] = round(max(0, d_read - _LAST_IO_SAMPLE["disk_read"]) / dt / 1024.0, 1)
        _LAST_IO_SAMPLE["disk_write_kbps"] = round(max(0, d_write - _LAST_IO_SAMPLE["disk_write"]) / dt / 1024.0, 1)
        _LAST_IO_SAMPLE["net_upload_kbps"] = round(max(0, n_sent - _LAST_IO_SAMPLE["net_sent"]) / dt / 1024.0, 1)
        _LAST_IO_SAMPLE["net_download_kbps"] = round(max(0, n_recv - _LAST_IO_SAMPLE["net_recv"]) / dt / 1024.0, 1)

    _LAST_IO_SAMPLE["ts"] = now
    _LAST_IO_SAMPLE["disk_read"] = d_read
    _LAST_IO_SAMPLE["disk_write"] = d_write
    _LAST_IO_SAMPLE["net_sent"] = n_sent
    _LAST_IO_SAMPLE["net_recv"] = n_recv

    return {
        "disk_read_kbps": _LAST_IO_SAMPLE["disk_read_kbps"],
        "disk_write_kbps": _LAST_IO_SAMPLE["disk_write_kbps"],
        "net_upload_kbps": _LAST_IO_SAMPLE["net_upload_kbps"],
        "net_download_kbps": _LAST_IO_SAMPLE["net_download_kbps"],
    }


def get_system_metrics(include_processes: bool = True) -> Dict[str, Any]:
    """Gather real-time system-wide and Baymax-specific CPU, RAM, GPU, disk, network, and process telemetry."""
    cpu_percent = psutil.cpu_percent(interval=None)
    try:
        per_core_raw = psutil.cpu_percent(interval=None, percpu=True)
        per_core = [round(float(x), 1) for x in per_core_raw]
    except Exception:
        per_core = []

    cpu_freq = psutil.cpu_freq()
    vm = psutil.virtual_memory()
    disk = shutil.disk_usage(str(BASE_DIR))
    io_rates = _compute_io_rates()
    gpu_info = _probe_gpu_telemetry()
    cpu_temp_c = _read_cpu_temperature()

    logical_cores = psutil.cpu_count(logical=True) or 8
    proc_mem_mb = round(_CURRENT_PROCESS.memory_info().rss / (1024 * 1024), 1)
    try:
        raw_proc_cpu = _CURRENT_PROCESS.cpu_percent(interval=None)
        proc_cpu_percent = round(min(100.0, raw_proc_cpu / logical_cores), 1)
    except Exception:
        proc_cpu_percent = None

    ollama_running = False
    ollama_mem_mb = 0.0
    top_processes: List[Dict[str, Any]] = []

    try:
        proc_snapshots: List[Dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                info = proc.info
                pname = info.get("name") or ""
                lower_name = pname.lower()
                mem_info = info.get("memory_info")
                rss_mb = round(mem_info.rss / (1024 * 1024), 1) if mem_info else 0.0
                if "ollama" in lower_name:
                    ollama_running = True
                    ollama_mem_mb += rss_mb
                if include_processes and rss_mb >= 15.0:
                    proc_snapshots.append(
                        {
                            "pid": info.get("pid"),
                            "name": pname,
                            "memory_mb": rss_mb,
                            "cpu_percent": round(min(100.0, (info.get("cpu_percent") or 0.0) / logical_cores), 1),
                        }
                    )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if include_processes:
            proc_snapshots.sort(key=lambda item: item["memory_mb"], reverse=True)
            top_processes = proc_snapshots[:10]
    except Exception:
        pass

    db_file = DATA_DIR / "baymax.db"
    db_size_kb = round(db_file.stat().st_size / 1024, 1) if db_file.exists() else 0.0
    uptime_seconds = int(time.time() - START_TIME)
    host_uptime_seconds = max(0, int(time.time() - psutil.boot_time()))

    payload = {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "processor": platform.processor() or "Intel Core i5-1145G7",
        "cpu_cores_physical": psutil.cpu_count(logical=False) or 4,
        "cpu_cores_logical": logical_cores,
        "cpu_usage_percent": round(cpu_percent, 1),
        "per_core_cpu_percent": per_core,
        "cpu_freq_mhz": round(cpu_freq.current, 0) if cpu_freq else None,
        "cpu_temperature_c": cpu_temp_c,
        "ram_total_gb": round(vm.total / (1024**3), 2),
        "ram_used_gb": round(vm.used / (1024**3), 2),
        "ram_available_gb": round(vm.available / (1024**3), 2),
        "ram_usage_percent": round(vm.percent, 1),
        "gpu": gpu_info,
        "disk_total_gb": round(disk.total / (1024**3), 1),
        "disk_used_gb": round(disk.used / (1024**3), 1),
        "disk_free_gb": round(disk.free / (1024**3), 1),
        "disk_usage_percent": round((disk.used / disk.total) * 100, 1) if disk.total else 0.0,
        "disk_read_kbps": io_rates["disk_read_kbps"],
        "disk_write_kbps": io_rates["disk_write_kbps"],
        "net_upload_kbps": io_rates["net_upload_kbps"],
        "net_download_kbps": io_rates["net_download_kbps"],
        "backend_memory_mb": proc_mem_mb,
        "backend_cpu_percent": proc_cpu_percent,
        "ollama_process_running": ollama_running,
        "ollama_memory_mb": round(ollama_mem_mb, 1),
        "database_size_kb": db_size_kb,
        "uptime_seconds": uptime_seconds,
        "host_uptime_seconds": host_uptime_seconds,
        "top_processes": top_processes,
        "budgets": {
            "cpu_limit_percent": settings.cpu_budget_percent,
            "memory_limit_mb": settings.memory_budget_mb,
        },
    }

    _METRIC_HISTORY.append(
        {
            "ts": int(time.time() * 1000),
            "cpu": payload["cpu_usage_percent"],
            "ram": payload["ram_usage_percent"],
            "gpu": gpu_info.get("utilization_percent"),
            "net_down": payload["net_download_kbps"],
            "net_up": payload["net_upload_kbps"],
            "disk_rw": round(payload["disk_read_kbps"] + payload["disk_write_kbps"], 1),
        }
    )
    return payload


def get_system_history(window_seconds: int = 900) -> List[Dict[str, Any]]:
    cutoff_ms = int((time.time() - max(30, window_seconds)) * 1000)
    return [pt for pt in _METRIC_HISTORY if pt.get("ts", 0) >= cutoff_ms]


def read_recent_logs(lines: int = 120) -> List[str]:
    """Return the last N lines from the application log file."""
    log_path = LOGS_DIR / "baymax.log"
    if not log_path.exists():
        return []
    try:
        content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return content[-lines:]
    except Exception as exc:
        return [f"Error reading log file: {exc}"]
