"""Controlled Windows Shell Execution, Process Control, Application Launch & Safe File Management."""
import asyncio
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil
from send2trash import send2trash
from sqlalchemy.orm import Session

from backend.db.database import AppSetting
from backend.security.credentials import redact_secrets

# Read-only shell commands eligible for Automatic permission classification when safe
SAFE_READONLY_CMD_RE = re.compile(
    r"^\s*(dir|ls|pwd|whoami|hostname|echo|type|cat|Get-Process|Get-Service|Get-ChildItem|Get-Content|Get-Date|systeminfo|python\s+--version|node\s+--version|git\s+(status|log|diff))\b",
    re.IGNORECASE,
)

# Destructive or privileged shell patterns that MUST require Protected approval
PROTECTED_CMD_RE = re.compile(
    r"(\bRemove-Item\b|\brm\s+-|\bdel\s+|\brmdir\b|\brd\s+/s|\bformat\b|\bdiskpart\b|\breg\s+(add|delete)\b|"
    r"\bnet\s+(user|localgroup)\b|\bSet-ExecutionPolicy\b|\bRunAs\b|\btakeown\b|\bicacls\b|"
    r"\bStop-Computer\b|\bRestart-Computer\b|\bshutdown\b|\bStop-Process\b|\btaskkill\b|"
    r"\biex\b|\bInvoke-Expression\b|\bcurl\b.*\|\s*(iex|sh|bash|powershell)|\bchoco\b|\bwinget\s+(install|uninstall)\b)",
    re.IGNORECASE,
)

APPROVED_APP_ALIASES: Dict[str, List[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "powershell": ["powershell.exe"],
    "cmd": ["cmd.exe"],
    "terminal": ["wt.exe"],
    "paint": ["mspaint.exe"],
    "vscode": ["code.cmd", "code"],
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
}


def get_approved_directories(db: Session) -> List[Path]:
    row = db.query(AppSetting).filter(AppSetting.key == "approved_directories").first()
    raw: List[str] = ["C:\\Baymax", "C:\\MinecraftServer"]
    if row and row.value_json:
        try:
            loaded = json.loads(row.value_json)
            if isinstance(loaded, list) and loaded:
                raw = [str(x) for x in loaded if str(x).strip()]
        except Exception:
            pass
    return [Path(p).resolve() for p in raw]


def is_path_approved(path: Path, approved_dirs: List[Path]) -> bool:
    try:
        resolved = path.resolve()
    except Exception:
        return False
    for root in approved_dirs:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def classify_shell_command(command: str, shell_type: str = "powershell") -> str:
    """Classify a shell command into automatic | managed | protected."""
    cmd = (command or "").strip()
    if not cmd:
        return "protected"
    if PROTECTED_CMD_RE.search(cmd):
        return "protected"
    # Chained pipes/redirects or script writes escalate at least to managed/protected
    if any(ch in cmd for ch in (";", "&&", "||", "|", ">", ">>")) and not SAFE_READONLY_CMD_RE.match(cmd):
        return "protected"
    if SAFE_READONLY_CMD_RE.match(cmd) and shell_type in ("powershell", "cmd"):
        return "automatic"
    return "managed"


async def execute_shell_command(
    db: Session,
    shell_type: str,
    command: str,
    working_dir: Optional[str] = None,
    timeout_seconds: int = 20,
) -> Dict[str, Any]:
    approved_dirs = get_approved_directories(db)
    cwd_path = Path(working_dir).resolve() if working_dir else approved_dirs[0]
    if not is_path_approved(cwd_path, approved_dirs):
        raise PermissionError(f"Working directory '{cwd_path}' is outside approved directories.")
    if not cwd_path.exists():
        raise FileNotFoundError(f"Working directory '{cwd_path}' does not exist.")

    stype = shell_type.lower().strip()
    if stype == "powershell":
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]
    elif stype == "cmd":
        argv = ["cmd.exe", "/c", command]
    elif stype == "python":
        argv = [str(Path("C:/Baymax/.venv/Scripts/python.exe")), "-c", command]
    else:
        raise ValueError("Unsupported shell_type. Use powershell, cmd, or python.")

    def _run():
        return subprocess.run(
            argv,
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            timeout=min(45, max(2, timeout_seconds)),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    proc = await asyncio.to_thread(_run)
    return {
        "shell": stype,
        "cwd": str(cwd_path),
        "returncode": proc.returncode,
        "stdout": redact_secrets((proc.stdout or "")[-6000:]),
        "stderr": redact_secrets((proc.stderr or "")[-2500:]),
    }


def list_processes(filter_name: str = "", limit: int = 25) -> List[Dict[str, Any]]:
    q = filter_name.strip().lower()
    procs: List[Dict[str, Any]] = []
    for p in psutil.process_iter(["pid", "name", "memory_info", "status"]):
        try:
            name = p.info.get("name") or ""
            if q and q not in name.lower():
                continue
            mem = p.info.get("memory_info")
            procs.append(
                {
                    "pid": p.info["pid"],
                    "name": name,
                    "memory_mb": round(mem.rss / (1024 * 1024), 1) if mem else 0.0,
                    "status": p.info.get("status"),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    procs.sort(key=lambda x: x["memory_mb"], reverse=True)
    return procs[:limit]


def launch_application(app_name: str, arguments: Optional[List[str]] = None) -> Dict[str, Any]:
    key = (app_name or "").strip().lower()
    candidates = APPROVED_APP_ALIASES.get(key)
    if not candidates:
        raise PermissionError(
            f"Application '{app_name}' is not in the approved launcher allowlist ({', '.join(sorted(APPROVED_APP_ALIASES))})."
        )

    target_exe = None
    for cand in candidates:
        if os.path.isabs(cand):
            if Path(cand).exists():
                target_exe = cand
                break
        else:
            resolved = shutil.which(cand)
            if resolved:
                target_exe = resolved
                break
            target_exe = cand
            break

    if not target_exe:
        raise FileNotFoundError(f"Could not locate executable for '{app_name}'.")

    proc = subprocess.Popen(
        [target_exe, *(arguments or [])],
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    return {"launched": True, "app": app_name, "executable": target_exe, "pid": proc.pid}


def terminate_process(pid: int) -> Dict[str, Any]:
    if pid in (0, 4, os.getpid()):
        raise PermissionError("Cannot terminate critical system or Baymax self process.")
    proc = psutil.Process(int(pid))
    name = proc.name()
    proc.terminate()
    try:
        proc.wait(timeout=5)
        return {"terminated": True, "pid": pid, "name": name}
    except psutil.TimeoutExpired:
        proc.kill()
        return {"terminated": True, "pid": pid, "name": name, "forced": True}


# ---------------------------------------------------------------------------
# Safe Approved-Directory File Operations
# ---------------------------------------------------------------------------

def _resolve_approved(db: Session, raw_path: str) -> Path:
    approved_dirs = get_approved_directories(db)
    target = Path(raw_path).resolve()
    if not is_path_approved(target, approved_dirs):
        raise PermissionError(
            f"Access denied: '{target}' is outside approved directories ({', '.join(str(d) for d in approved_dirs)})."
        )
    return target


def search_files(db: Session, root_path: str, pattern: str = "*", max_results: int = 40) -> List[Dict[str, Any]]:
    base = _resolve_approved(db, root_path)
    if not base.exists() or not base.is_dir():
        raise FileNotFoundError(f"Directory not found: {base}")
    matches: List[Dict[str, Any]] = []
    for item in base.rglob(pattern or "*"):
        if ".venv" in item.parts or "node_modules" in item.parts or ".git" in item.parts:
            continue
        try:
            st = item.stat()
            matches.append(
                {
                    "path": str(item),
                    "is_dir": item.is_dir(),
                    "size_bytes": st.st_size if item.is_file() else 0,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                }
            )
        except OSError:
            continue
        if len(matches) >= max_results:
            break
    return matches


def search_file_contents(
    db: Session,
    root_path: str,
    query: str,
    file_glob: str = "*.txt",
    max_matches: int = 30,
) -> List[Dict[str, Any]]:
    base = _resolve_approved(db, root_path)
    q = (query or "").strip().lower()
    if not q:
        raise ValueError("Search query cannot be empty.")
    hits: List[Dict[str, Any]] = []
    for item in base.rglob(file_glob or "*"):
        if not item.is_file() or ".venv" in item.parts or "node_modules" in item.parts:
            continue
        if item.stat().st_size > 2 * 1024 * 1024:
            continue
        try:
            lines = item.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, line in enumerate(lines, 1):
                if q in line.lower():
                    hits.append({"path": str(item), "line": idx, "snippet": line[:220]})
                    if len(hits) >= max_matches:
                        return hits
        except Exception:
            continue
    return hits


def read_file_safe(db: Session, path: str, start_line: int = 1, max_lines: int = 200) -> Dict[str, Any]:
    target = _resolve_approved(db, path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    text = target.read_text(encoding="utf-8", errors="replace")
    all_lines = text.splitlines()
    s_idx = max(0, start_line - 1)
    sliced = all_lines[s_idx : s_idx + max_lines]
    return {
        "path": str(target),
        "total_lines": len(all_lines),
        "start_line": s_idx + 1,
        "content": redact_secrets("\n".join(sliced)[:12000]),
    }


def get_file_metadata(db: Session, path: str) -> Dict[str, Any]:
    target = _resolve_approved(db, path)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")
    st = target.stat()
    return {
        "path": str(target),
        "name": target.name,
        "is_dir": target.is_dir(),
        "size_bytes": st.st_size,
        "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
    }


def write_or_edit_file_safe(
    db: Session,
    path: str,
    content: str,
    mode: str = "write",
    target_text: Optional[str] = None,
) -> Dict[str, Any]:
    target = _resolve_approved(db, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode == "replace" and target_text is not None:
        if not target.exists():
            raise FileNotFoundError(f"Cannot edit missing file: {target}")
        existing = target.read_text(encoding="utf-8", errors="replace")
        if target_text not in existing:
            raise ValueError("target_text was not found in file.")
        updated = existing.replace(target_text, content, 1)
        target.write_text(updated, encoding="utf-8")
    else:
        target.write_text(content, encoding="utf-8")
    return {"saved": True, "path": str(target), "bytes": len(content.encode("utf-8"))}


def move_or_rename_path_safe(db: Session, src: str, dst: str) -> Dict[str, Any]:
    src_p = _resolve_approved(db, src)
    dst_p = _resolve_approved(db, dst)
    if not src_p.exists():
        raise FileNotFoundError(f"Source path not found: {src_p}")
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_p), str(dst_p))
    return {"moved": True, "from": str(src_p), "to": str(dst_p)}


def move_to_recycle_bin(db: Session, path: str) -> Dict[str, Any]:
    """Reversibly delete a file/folder by moving it to the Windows Recycle Bin."""
    target = _resolve_approved(db, path)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")
    send2trash(str(target))
    return {"recycled": True, "path": str(target)}
