"""Minecraft Server Monitoring, Log Parsing, SLP Query, RCON & Lifecycle Control for Baymax."""
import asyncio
import gzip
import json
import os
import re
import struct
import subprocess
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import psutil
from sqlalchemy.orm import Session

from backend.core.config import logger
from backend.db.database import AppSetting, SessionLocal, utc_now
from backend.security.credentials import delete_secret, get_secret, redact_secrets, store_secret
from backend.services.notifications import create_notification
from backend.services.system_monitor import log_activity

MC_SETTING_KEY = "minecraft_config"
MC_RCON_SECRET_KEY = "minecraft_rcon_password"

NEOFORGE_LOG_RE = re.compile(
    r"^\[(?P<ts>[^\]]+)\]\s+\[(?P<thread>[^/\]]+)/(?P<level>[A-Z]+)\]\s+\[(?P<logger>[^\]]+)\]:\s*(?P<msg>.*)$"
)
VANILLA_LOG_RE = re.compile(
    r"^\[(?P<ts>\d{2}:\d{2}:\d{2})\]\s+\[(?P<thread>[^/\]]+)/(?P<level>[A-Z]+)\]:\s*(?P<msg>.*)$"
)
JOIN_RE = re.compile(r"^([A-Za-z0-9_]{3,16}) joined the game\b")
LEAVE_RE = re.compile(r"^([A-Za-z0-9_]{3,16}) left the game\b")
OVERLOAD_RE = re.compile(r"Can't keep up!.*?Running\s+(\d+)ms\s+or\s+(\d+)\s+ticks behind", re.IGNORECASE)
DEATH_WORDS_RE = re.compile(
    r"^([A-Za-z0-9_]{3,16})\s+(was slain by|fell from|drowned|burned|was blown up|hit the ground|tried to swim in lava|withered|starved|suffocated|was shot by|died|was killed by)\b"
)
SPARK_TPS_RE = re.compile(r"TPS.*?:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
SPARK_MSPT_RE = re.compile(r"MSPT.*?:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
XMX_RE = re.compile(r"-Xmx(\d+)([GMgm])")
XMS_RE = re.compile(r"-Xms(\d+)([GMgm])")

_MC_HISTORY: Deque[Dict[str, Any]] = deque(maxlen=1200)
_STORAGE_CACHE: Dict[str, Any] = {"ts": 0.0, "dir": "", "world_mb": None, "backups_mb": None}
_PEAK_PLAYERS: Dict[str, int] = {"count": 0}
_PROC_CACHE: Dict[int, psutil.Process] = {}


def default_minecraft_config() -> Dict[str, Any]:
    return {
        "server_dir": "",
        "host": "127.0.0.1",
        "port": 25565,
        "rcon_enabled": False,
        "rcon_host": "127.0.0.1",
        "rcon_port": 25575,
        "launch_script": "run.bat",
        "allow_commands": False,
    }


def get_minecraft_config(db: Session) -> Dict[str, Any]:
    row = db.query(AppSetting).filter(AppSetting.key == MC_SETTING_KEY).first()
    cfg = default_minecraft_config()
    if row and row.value_json:
        try:
            loaded = json.loads(row.value_json)
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    cfg["has_rcon_password"] = bool(get_secret(MC_RCON_SECRET_KEY))
    return cfg


def save_minecraft_config(db: Session, updates: Dict[str, Any], rcon_password: Optional[str] = None) -> Dict[str, Any]:
    current = get_minecraft_config(db)
    current.pop("has_rcon_password", None)
    for k in ("server_dir", "host", "port", "rcon_enabled", "rcon_host", "rcon_port", "launch_script", "allow_commands"):
        if k in updates and updates[k] is not None:
            current[k] = updates[k]

    if rcon_password is not None:
        if rcon_password.strip():
            store_secret(MC_RCON_SECRET_KEY, rcon_password.strip())
        else:
            delete_secret(MC_RCON_SECRET_KEY)

    row = db.query(AppSetting).filter(AppSetting.key == MC_SETTING_KEY).first()
    if row:
        row.value_json = json.dumps(current)
        row.updated_at = utc_now()
    else:
        db.add(AppSetting(key=MC_SETTING_KEY, value_json=json.dumps(current), category="minecraft"))
    db.commit()
    return get_minecraft_config(db)


def discover_local_minecraft_server() -> Dict[str, Any]:
    """Safely detect a running or local Minecraft server directory without hardcoding assumptions."""
    discovered_dir = ""
    pid = None
    loader_hint = "Unknown"

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if "java" not in pname:
                continue
            cmd = " ".join(proc.info.get("cmdline") or [])
            if any(k in cmd.lower() for k in ("neoforge", "forge", "fabric", "paper", "minecraft", "server.jar", "user_jvm_args")):
                pid = proc.info["pid"]
                if "neoforge" in cmd.lower():
                    loader_hint = "NeoForge"
                elif "fabric" in cmd.lower():
                    loader_hint = "Fabric"
                elif "paper" in cmd.lower():
                    loader_hint = "Paper"
                try:
                    cwd = proc.cwd()
                    if cwd and (Path(cwd) / "server.properties").exists():
                        discovered_dir = cwd
                        break
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    pass
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not discovered_dir:
        # Check root folders on local fixed drive containing server.properties + logs/latest.log
        for candidate in [Path("C:/MinecraftServer"), Path("C:/Server"), Path.home() / "MinecraftServer"]:
            if (candidate / "server.properties").exists() and (candidate / "logs").exists():
                discovered_dir = str(candidate)
                break

    props = parse_server_properties(Path(discovered_dir) / "server.properties") if discovered_dir else {}
    return {
        "found": bool(discovered_dir or pid),
        "server_dir": discovered_dir,
        "pid": pid,
        "loader_hint": loader_hint,
        "port": int(props.get("server-port", 25565)) if props else 25565,
        "rcon_enabled_in_properties": props.get("enable-rcon") == "true",
        "rcon_port": int(props.get("rcon.port", 25575)) if props else 25575,
        "launch_script": "run.bat" if discovered_dir and (Path(discovered_dir) / "run.bat").exists() else "start.bat",
    }


def parse_server_properties(prop_path: Path) -> Dict[str, str]:
    props: Dict[str, str] = {}
    if not prop_path.exists():
        return props
    try:
        for line in prop_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip()
    except Exception:
        pass
    return props


def _parse_jvm_limits(server_dir: Path) -> Tuple[Optional[int], Optional[int]]:
    jvm_file = server_dir / "user_jvm_args.txt"
    if not jvm_file.exists():
        return None, None
    try:
        text = jvm_file.read_text(encoding="utf-8", errors="replace")
        xms_mb = None
        xmx_mb = None
        for line in text.splitlines():
            clean = line.strip()
            if clean.startswith("#"):
                continue
            m1 = XMS_RE.search(clean)
            if m1:
                val, unit = int(m1.group(1)), m1.group(2).upper()
                xms_mb = val * 1024 if unit == "G" else val
            m2 = XMX_RE.search(clean)
            if m2:
                val, unit = int(m2.group(1)), m2.group(2).upper()
                xmx_mb = val * 1024 if unit == "G" else val
        return xms_mb, xmx_mb
    except Exception:
        return None, None


def _dir_size_mb(path: Path) -> Optional[float]:
    if not path.exists() or not path.is_dir():
        return None
    total = 0
    try:
        for root, _, files in os.walk(path):
            for f in files:
                try:
                    total += (Path(root) / f).stat().st_size
                except OSError:
                    continue
        return round(total / (1024 * 1024), 1)
    except Exception:
        return None


def _find_mc_java_process(server_dir: str) -> Optional[psutil.Process]:
    norm_dir = os.path.normcase(os.path.abspath(server_dir)) if server_dir else ""
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if "java" not in pname:
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if not any(k in cmd for k in ("neoforge", "forge", "fabric", "paper", "minecraft", "server.jar", "user_jvm_args")):
                continue
            if norm_dir:
                try:
                    cwd = os.path.normcase(os.path.abspath(proc.cwd()))
                    if cwd != norm_dir and norm_dir not in cmd:
                        continue
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    pass
            pid = proc.info["pid"]
            if pid not in _PROC_CACHE:
                proc.cpu_percent(interval=None)
                _PROC_CACHE[pid] = proc
            return _PROC_CACHE[pid]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def _pack_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val != 0:
            byte |= 0x80
        out.append(byte)
        if val == 0:
            break
    return bytes(out)


async def _read_varint(reader: asyncio.StreamReader) -> int:
    num_read = 0
    result = 0
    while True:
        b = await reader.readexactly(1)
        val = b[0]
        result |= (val & 0x7F) << (7 * num_read)
        num_read += 1
        if num_read > 5:
            raise ValueError("VarInt too big")
        if (val & 0x80) == 0:
            break
    return result


async def query_minecraft_slp(host: str, port: int, timeout: float = 1.8) -> Dict[str, Any]:
    """Query Minecraft Server List Ping (SLP) TCP protocol for live online status & players."""
    t0 = time.perf_counter()
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except Exception as exc:
        return {"online": False, "error": str(exc), "latency_ms": None}

    try:
        host_bytes = host.encode("utf-8")
        handshake_data = (
            b"\x00"
            + _pack_varint(767)
            + _pack_varint(len(host_bytes))
            + host_bytes
            + struct.pack(">H", port)
            + b"\x01"
        )
        writer.write(_pack_varint(len(handshake_data)) + handshake_data)
        writer.write(b"\x01\x00")
        await writer.drain()

        _ = await asyncio.wait_for(_read_varint(reader), timeout=timeout)
        pkt_id = await asyncio.wait_for(_read_varint(reader), timeout=timeout)
        if pkt_id != 0x00:
            return {"online": False, "error": f"Unexpected SLP packet ID {pkt_id}", "latency_ms": None}
        str_len = await asyncio.wait_for(_read_varint(reader), timeout=timeout)
        raw_json = await asyncio.wait_for(reader.readexactly(str_len), timeout=timeout)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        data = json.loads(raw_json.decode("utf-8", errors="replace"))

        desc = data.get("description")
        if isinstance(desc, dict):
            motd = desc.get("text", "")
        else:
            motd = str(desc or "")

        players = data.get("players") or {}
        sample = [p.get("name") for p in (players.get("sample") or []) if p.get("name")]
        return {
            "online": True,
            "latency_ms": latency_ms,
            "version": (data.get("version") or {}).get("name"),
            "protocol": (data.get("version") or {}).get("protocol"),
            "motd": motd.strip(),
            "players_online": players.get("online", 0),
            "players_max": players.get("max"),
            "players_sample": sample,
        }
    except Exception as exc:
        return {"online": False, "error": str(exc), "latency_ms": None}
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def _rcon_send_packet(
    writer: asyncio.StreamWriter,
    reader: asyncio.StreamReader,
    req_id: int,
    pkt_type: int,
    payload: str,
    timeout: float = 3.0,
) -> Tuple[int, int, str]:
    body = struct.pack("<ii", req_id, pkt_type) + payload.encode("utf-8") + b"\x00\x00"
    writer.write(struct.pack("<i", len(body)) + body)
    await writer.drain()

    hdr = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
    (length,) = struct.unpack("<i", hdr)
    if length < 10 or length > 65536:
        raise ValueError("Invalid RCON response length")
    data = await asyncio.wait_for(reader.readexactly(length), timeout=timeout)
    resp_id, resp_type = struct.unpack("<ii", data[:8])
    text = data[8:-2].decode("utf-8", errors="replace")
    return resp_id, resp_type, text


async def execute_rcon_command(host: str, port: int, password: str, command: str) -> str:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=2.5)
    try:
        auth_id, _, _ = await _rcon_send_packet(writer, reader, 101, 3, password)
        if auth_id == -1:
            raise PermissionError("RCON authentication failed: incorrect password.")
        _, _, output = await _rcon_send_packet(writer, reader, 102, 2, command)
        return output.strip()
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


def parse_minecraft_logs(
    server_dir: str,
    max_lines: int = 350,
    include_history_gz: bool = False,
) -> Dict[str, Any]:
    """Read & structure Minecraft latest.log (and optional archived .gz logs) safely."""
    if not server_dir:
        return {"entries": [], "player_events": [], "active_sessions": [], "overload_count": 0, "deaths": []}

    logs_dir = Path(server_dir) / "logs"
    latest_path = logs_dir / "latest.log"
    raw_lines: List[str] = []

    if include_history_gz and logs_dir.exists():
        gz_files = sorted(logs_dir.glob("*.log.gz"), key=lambda p: p.stat().st_mtime)[-2:]
        for gzf in gz_files:
            try:
                with gzip.open(gzf, "rt", encoding="utf-8", errors="replace") as fh:
                    raw_lines.extend(fh.read().splitlines()[-200:])
            except Exception:
                continue

    if latest_path.exists():
        try:
            # Tail efficiently even if latest.log grows large
            size = latest_path.stat().st_size
            read_bytes = min(size, 512 * 1024)
            with open(latest_path, "rb") as fh:
                if size > read_bytes:
                    fh.seek(size - read_bytes)
                chunk = fh.read().decode("utf-8", errors="replace")
            lines = chunk.splitlines()
            if size > read_bytes and lines:
                lines = lines[1:]
            raw_lines.extend(lines)
        except Exception as exc:
            logger.warning(f"Failed reading Minecraft latest.log: {exc}")

    entries: List[Dict[str, Any]] = []
    player_events: List[Dict[str, Any]] = []
    active_players: Dict[str, str] = {}
    deaths: List[Dict[str, Any]] = []
    overload_events: List[Dict[str, Any]] = []

    for line in raw_lines:
        ts_str, thread, level, logger_name, msg = "", "Server", "INFO", "minecraft", line
        m = NEOFORGE_LOG_RE.match(line)
        if m:
            ts_str = m.group("ts")
            thread = m.group("thread")
            level = m.group("level")
            logger_name = m.group("logger")
            msg = m.group("msg")
        else:
            vm = VANILLA_LOG_RE.match(line)
            if vm:
                ts_str = vm.group("ts")
                thread = vm.group("thread")
                level = vm.group("level")
                msg = vm.group("msg")
            elif entries:
                # Continuation line (stack trace)
                entries[-1]["message"] += "\n" + line
                continue

        highlight = level in ("WARN", "ERROR", "FATAL")
        jm = JOIN_RE.match(msg)
        lm = LEAVE_RE.match(msg)
        dm = DEATH_WORDS_RE.match(msg)
        om = OVERLOAD_RE.search(msg)

        if jm:
            player = jm.group(1)
            active_players[player] = ts_str
            player_events.append({"player": player, "event": "join", "timestamp": ts_str, "detail": msg})
            highlight = True
        elif lm:
            player = lm.group(1)
            active_players.pop(player, None)
            player_events.append({"player": player, "event": "leave", "timestamp": ts_str, "detail": msg})
            highlight = True
        elif dm:
            player = dm.group(1)
            deaths.append({"player": player, "timestamp": ts_str, "message": msg})
            player_events.append({"player": player, "event": "death", "timestamp": ts_str, "detail": msg})
            highlight = True
        elif om:
            overload_events.append(
                {
                    "timestamp": ts_str,
                    "behind_ms": int(om.group(1)),
                    "behind_ticks": int(om.group(2)),
                    "message": msg,
                }
            )

        entries.append(
            {
                "timestamp": ts_str,
                "source": "minecraft_console",
                "thread": thread,
                "severity": level,
                "logger": logger_name,
                "message": msg,
                "highlight": highlight,
            }
        )

    active_sessions = [{"name": p, "joined_at": jts} for p, jts in active_players.items()]
    return {
        "entries": entries[-max_lines:],
        "player_events": player_events[-40:],
        "active_sessions": active_sessions,
        "overload_count": len(overload_events),
        "latest_overload": overload_events[-1] if overload_events else None,
        "deaths": deaths[-20:],
    }


async def collect_minecraft_telemetry(db: Session, include_logs: bool = False) -> Dict[str, Any]:
    """Collect truthful, real-time Minecraft telemetry from process, SLP, properties, logs, and optional RCON."""
    cfg = get_minecraft_config(db)
    server_dir = (cfg.get("server_dir") or "").strip()

    # Auto-detect silently once if never configured and local directory exists
    if not server_dir:
        hint = discover_local_minecraft_server()
        if hint.get("server_dir"):
            cfg = save_minecraft_config(
                db,
                {
                    "server_dir": hint["server_dir"],
                    "port": hint.get("port", 25565),
                    "rcon_port": hint.get("rcon_port", 25575),
                    "launch_script": hint.get("launch_script", "run.bat"),
                },
            )
            server_dir = cfg["server_dir"]

    if not server_dir:
        return {
            "configured": False,
            "status": "not_configured",
            "online": False,
            "config": cfg,
            "capabilities": {
                "process": False,
                "slp": False,
                "logs": False,
                "rcon": False,
                "spark_mod": False,
                "tps_source": "unavailable",
            },
        }

    sdir = Path(server_dir)
    props = parse_server_properties(sdir / "server.properties")
    xms_mb, xmx_mb = _parse_jvm_limits(sdir)
    mods_dir = sdir / "mods"
    spark_installed = bool(mods_dir.exists() and list(mods_dir.glob("spark*.jar")))
    mod_count = len(list(mods_dir.glob("*.jar"))) if mods_dir.exists() else 0

    proc = _find_mc_java_process(server_dir)
    process_info: Dict[str, Any] = {"running": False, "pid": None, "cpu_percent": None, "ram_mb": None, "uptime_seconds": None}
    if proc:
        try:
            logical_cores = psutil.cpu_count(logical=True) or 8
            mem = proc.memory_info()
            raw_cpu = proc.cpu_percent(interval=None)
            process_info = {
                "running": True,
                "pid": proc.pid,
                "cpu_percent": round(min(100.0, raw_cpu / logical_cores), 1),
                "ram_mb": round(mem.rss / (1024 * 1024), 1),
                "threads": proc.num_threads(),
                "uptime_seconds": max(0, int(time.time() - proc.create_time())),
            }
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    port = int(cfg.get("port") or props.get("server-port", 25565))
    slp = await query_minecraft_slp(cfg.get("host") or "127.0.0.1", port)

    # Storage measurement cached every 30s to keep monitoring light
    now_mono = time.monotonic()
    if _STORAGE_CACHE["dir"] != server_dir or (now_mono - _STORAGE_CACHE["ts"]) > 30.0:
        world_name = props.get("level-name", "world")
        _STORAGE_CACHE["dir"] = server_dir
        _STORAGE_CACHE["ts"] = now_mono
        _STORAGE_CACHE["world_mb"] = _dir_size_mb(sdir / world_name)
        _STORAGE_CACHE["backups_mb"] = _dir_size_mb(sdir / "backups")

    parsed_logs = parse_minecraft_logs(server_dir, max_lines=250 if include_logs else 40)

    rcon_props_enabled = props.get("enable-rcon") == "true"
    rcon_active = bool(cfg.get("rcon_enabled") and rcon_props_enabled and cfg.get("has_rcon_password"))
    tps_value: Optional[float] = None
    mspt_value: Optional[float] = None
    tps_status = "unavailable_rcon_disabled" if not rcon_props_enabled else "unavailable"

    if rcon_active and slp.get("online"):
        pwd = get_secret(MC_RCON_SECRET_KEY) or ""
        try:
            if spark_installed:
                tps_out = await execute_rcon_command(
                    cfg.get("rcon_host") or "127.0.0.1",
                    int(cfg.get("rcon_port") or props.get("rcon.port", 25575)),
                    pwd,
                    "spark tps",
                )
                m_tps = SPARK_TPS_RE.search(tps_out)
                m_mspt = SPARK_MSPT_RE.search(tps_out)
                if m_tps:
                    tps_value = float(m_tps.group(1))
                if m_mspt:
                    mspt_value = float(m_mspt.group(1))
                tps_status = "spark_rcon"
            else:
                tps_status = "rcon_no_spark"
        except Exception as exc:
            tps_status = f"rcon_error: {redact_secrets(str(exc))}"

    online_count = slp.get("players_online")
    if online_count is None:
        online_count = len(parsed_logs["active_sessions"]) if process_info["running"] else 0
    if isinstance(online_count, int) and online_count > _PEAK_PLAYERS["count"]:
        _PEAK_PLAYERS["count"] = online_count

    max_players = slp.get("players_max") or (int(props["max-players"]) if props.get("max-players") else None)

    is_online = bool(slp.get("online") or process_info["running"])
    status = "online" if slp.get("online") else ("starting_or_unresponsive" if process_info["running"] else "offline")

    if parsed_logs.get("latest_overload") and parsed_logs["latest_overload"].get("behind_ms", 0) > 15000:
        create_notification(
            category="minecraft",
            title="Minecraft Server Overload Warning",
            message=parsed_logs["latest_overload"]["message"][:220],
            severity="warning",
            dedupe_key=f"mc_overload_{parsed_logs['latest_overload']['timestamp']}",
            source_type="minecraft",
            db=db,
        )

    snapshot = {
        "ts": int(time.time() * 1000),
        "players": online_count or 0,
        "cpu": process_info.get("cpu_percent") or 0.0,
        "ram_mb": process_info.get("ram_mb") or 0.0,
        "latency_ms": slp.get("latency_ms"),
        "tps": tps_value,
    }
    _MC_HISTORY.append(snapshot)

    return {
        "configured": True,
        "status": status,
        "online": is_online,
        "loader": "NeoForge" if spark_installed or any(sdir.glob("neoforge*")) else "Java Server",
        "version": slp.get("version"),
        "motd": slp.get("motd") or props.get("motd"),
        "mod_count": mod_count,
        "spark_installed": spark_installed,
        "tps": tps_value,
        "mspt": mspt_value,
        "tps_status": tps_status,
        "latency_ms": slp.get("latency_ms"),
        "process": process_info,
        "jvm": {
            "xms_mb": xms_mb,
            "xmx_mb": xmx_mb,
            "jmx_enabled": props.get("enable-jmx-monitoring") == "true",
        },
        "players": {
            "online": online_count,
            "max": max_players,
            "peak": _PEAK_PLAYERS["count"],
            "sample": slp.get("players_sample") or [],
            "sessions": parsed_logs["active_sessions"],
            "recent_events": parsed_logs["player_events"][-15:],
            "deaths": parsed_logs["deaths"][-10:],
        },
        "storage": {
            "world_mb": _STORAGE_CACHE["world_mb"],
            "backups_mb": _STORAGE_CACHE["backups_mb"],
        },
        "overload": {
            "warning_count": parsed_logs["overload_count"],
            "latest": parsed_logs["latest_overload"],
        },
        "logs": parsed_logs["entries"] if include_logs else parsed_logs["entries"][-20:],
        "history": list(_MC_HISTORY),
        "config": cfg,
        "capabilities": {
            "process": True,
            "slp": True,
            "logs": (sdir / "logs" / "latest.log").exists(),
            "rcon": rcon_active,
            "rcon_enabled_in_properties": rcon_props_enabled,
            "spark_mod": spark_installed,
            "tps_source": tps_status,
        },
    }


async def control_minecraft_server(db: Session, action: str, confirm: bool) -> Dict[str, Any]:
    """Perform permissioned lifecycle control (start / stop / restart) with explicit confirmation."""
    if not confirm:
        raise PermissionError("Explicit confirmation (confirm=true) is required for server lifecycle operations.")
    if action not in ("start", "stop", "restart"):
        raise ValueError("Invalid Minecraft control action. Use start, stop, or restart.")

    cfg = get_minecraft_config(db)
    server_dir = (cfg.get("server_dir") or "").strip()
    if not server_dir or not Path(server_dir).is_dir():
        raise ValueError("Minecraft server directory is not configured or does not exist.")

    sdir = Path(server_dir).resolve()
    proc = _find_mc_java_process(server_dir)

    async def _stop_proc() -> str:
        nonlocal proc
        if not proc:
            return "Server process was already stopped."
        props = parse_server_properties(sdir / "server.properties")
        rcon_ready = bool(
            cfg.get("rcon_enabled") and props.get("enable-rcon") == "true" and cfg.get("has_rcon_password")
        )
        if rcon_ready:
            try:
                pwd = get_secret(MC_RCON_SECRET_KEY) or ""
                await execute_rcon_command(
                    cfg.get("rcon_host") or "127.0.0.1",
                    int(cfg.get("rcon_port") or props.get("rcon.port", 25575)),
                    pwd,
                    "stop",
                )
                for _ in range(20):
                    if not proc.is_running():
                        return "Gracefully stopped server via RCON."
                    await asyncio.sleep(0.5)
            except Exception as exc:
                logger.warning(f"RCON graceful stop failed, falling back to terminate: {redact_secrets(str(exc))}")

        proc.terminate()
        try:
            proc.wait(timeout=12)
            return "Sent termination signal and stopped Java process cleanly."
        except psutil.TimeoutExpired:
            proc.kill()
            return "Force-killed Java process after timeout."

    def _start_proc() -> int:
        script_name = os.path.basename(cfg.get("launch_script") or "run.bat")
        script_path = (sdir / script_name).resolve()
        if not str(script_path).startswith(str(sdir)) or not script_path.exists():
            raise ValueError(f"Launch script '{script_name}' was not found inside {sdir}.")
        creation = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        # Pass nogui and NUL stdin so trailing `pause` in run.bat never blocks headless recovery
        args = ["cmd.exe", "/c", str(script_path)]
        if script_path.name.lower() == "run.bat":
            args.append("nogui")
        child = subprocess.Popen(
            args,
            cwd=str(sdir),
            stdin=subprocess.DEVNULL,
            creationflags=creation,
        )
        return child.pid

    from backend.services.startup_manager import (
        clear_intentional_stop_marker,
        mark_intentional_stop,
        record_startup_event,
    )

    detail_msg = ""
    if action == "stop":
        mark_intentional_stop("minecraft_server", reason="Stopped intentionally via Baymax control")
        detail_msg = await _stop_proc()
        record_startup_event(
            "minecraft_server",
            "stopped_intentional",
            status="ok",
            message=detail_msg,
            db=db,
        )
    elif action == "start":
        if proc:
            record_startup_event(
                "minecraft_server",
                "duplicate_prevented",
                status="warning",
                pid=proc.pid,
                message=f"Blocked duplicate Minecraft start; Java already running (PID {proc.pid}).",
                db=db,
            )
            raise ValueError(f"Minecraft server already appears to be running (PID {proc.pid}).")
        clear_intentional_stop_marker("minecraft_server")
        new_pid = _start_proc()
        detail_msg = f"Started Minecraft launch script (launcher PID {new_pid})."
        record_startup_event(
            "minecraft_server",
            "started",
            status="ok",
            pid=new_pid,
            message=detail_msg,
            db=db,
        )
    elif action == "restart":
        clear_intentional_stop_marker("minecraft_server")
        stop_note = await _stop_proc()
        await asyncio.sleep(1.5)
        new_pid = _start_proc()
        detail_msg = f"{stop_note} Restarted launcher PID {new_pid}."
        record_startup_event(
            "minecraft_server",
            "started",
            status="ok",
            pid=new_pid,
            message=detail_msg,
            db=db,
        )

    log_activity(
        "minecraft",
        f"Minecraft server action: {action}",
        details=detail_msg,
        severity="warning" if action in ("stop", "restart") else "info",
        db=db,
    )
    return {"action": action, "status": "completed", "message": detail_msg}


async def run_minecraft_command(db: Session, command: str) -> Dict[str, Any]:
    """Execute a server console command over RCON ONLY when RCON and command permissions are enabled."""
    clean_cmd = (command or "").strip().lstrip("/")
    if not clean_cmd:
        raise ValueError("Command cannot be empty.")

    cfg = get_minecraft_config(db)
    if not cfg.get("allow_commands"):
        raise PermissionError("Minecraft console command execution is disabled in Baymax configuration.")

    server_dir = (cfg.get("server_dir") or "").strip()
    props = parse_server_properties(Path(server_dir) / "server.properties") if server_dir else {}
    if props.get("enable-rcon") != "true" or not cfg.get("rcon_enabled"):
        raise PermissionError("RCON is disabled in server.properties or Baymax Minecraft settings.")

    pwd = get_secret(MC_RCON_SECRET_KEY)
    if not pwd:
        raise PermissionError("RCON password is not stored in Windows Credential Manager.")

    output = await execute_rcon_command(
        cfg.get("rcon_host") or "127.0.0.1",
        int(cfg.get("rcon_port") or props.get("rcon.port", 25575)),
        pwd,
        clean_cmd,
    )
    log_activity(
        "minecraft",
        f"Executed RCON command: {clean_cmd.split()[0]}",
        details=output[:300],
        severity="info",
        db=db,
    )
    return {"command": clean_cmd, "output": output}
