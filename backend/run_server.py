"""Entrypoint script to start the persistent Baymax FastAPI service with duplicate-instance protection and recovery logging."""
import ctypes
import os
import signal
import socket
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import uvicorn
from backend.core.config import DATA_DIR, logger, settings
from backend.db.database import AppSetting, SessionLocal, init_db
from backend.services.startup_manager import (
    clear_intentional_stop_marker,
    mark_intentional_stop,
    record_startup_event,
)


def _is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.8)
        return sock.connect_ex((host, port)) == 0


def _acquire_single_instance_mutex(
    mutex_name: str = "Local\\BaymaxBackendSingleInstanceMutex",
) -> object | None:
    """Create a Windows named kernel mutex to guarantee zero race-condition duplicate instances."""
    if os.name != "nt":
        return None
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
    err = ctypes.windll.kernel32.GetLastError()
    # ERROR_ALREADY_EXISTS = 183
    if err == 183:
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
        return False
    return handle


def _wait_for_dependencies(max_attempts: int = 4) -> None:
    """Ensure SQLite and data directory are writable before binding HTTP server."""
    for attempt in range(1, max_attempts + 1):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            init_db()
            with SessionLocal() as db:
                db.query(AppSetting).first()
            return
        except Exception as exc:
            logger.warning(f"Baymax dependency readiness retry {attempt}/{max_attempts}: {exc}")
            if attempt >= max_attempts:
                record_startup_event(
                    "baymax_backend",
                    "startup_error",
                    status="error",
                    pid=os.getpid(),
                    message=f"Database/storage readiness failed after {max_attempts} retries: {exc}",
                )
                raise
            time.sleep(min(10, attempt * 2))


def _handle_shutdown_signal(signum, _frame) -> None:
    logger.info(f"Received shutdown signal ({signum}); marking clean Baymax backend stop.")
    mark_intentional_stop("baymax_backend", reason=f"Signal {signum}")
    record_startup_event(
        "baymax_backend",
        "stopped_intentional",
        status="ok",
        pid=os.getpid(),
        message=f"Graceful shutdown via signal {signum}.",
    )


if __name__ == "__main__":
    _wait_for_dependencies()

    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is False or _is_port_in_use(settings.host, settings.port):
        msg = (
            f"Baymax service appears to be already running on {settings.host}:{settings.port}. "
            "Refusing to start duplicate instance."
        )
        logger.error(msg)
        record_startup_event("baymax_backend", "duplicate_prevented", status="warning", pid=os.getpid(), message=msg)
        sys.exit(0)

    clear_intentional_stop_marker("baymax_backend")
    signal.signal(signal.SIGINT, _handle_shutdown_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_shutdown_signal)

    pid_file = DATA_DIR / "baymax.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    record_startup_event(
        "baymax_backend",
        "started",
        status="ok",
        pid=os.getpid(),
        message=f"Baymax FastAPI server starting on http://{settings.host}:{settings.port}",
    )

    try:
        uvicorn.run(
            "backend.api.main:app",
            host=settings.host,
            port=settings.port,
            reload=False,
            log_level=settings.log_level.lower(),
        )
    except Exception as exc:
        record_startup_event(
            "baymax_backend",
            "crashed",
            status="error",
            pid=os.getpid(),
            message=f"Baymax backend crashed unexpectedly: {exc}",
        )
        raise
    finally:
        try:
            pid_file.unlink(missing_ok=True)
        except Exception:
            pass
        if os.name == "nt" and mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass
