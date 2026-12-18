"""Intelligent Correlated Diagnostics for Host Hardware + Modded Minecraft Server."""
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from backend.services.minecraft_monitor import collect_minecraft_telemetry, parse_minecraft_logs
from backend.services.system_monitor import get_system_metrics


async def diagnose_minecraft_performance(db: Session) -> Dict[str, Any]:
    """Correlate Minecraft telemetry, latest.log errors/warnings, crash reports, JVM args & host CPU/RAM without restarting."""
    sys_metrics = get_system_metrics(include_processes=True)
    mc = await collect_minecraft_telemetry(db, include_logs=True)

    findings: List[str] = []
    warnings: List[str] = []
    errors: List[str] = []

    if not mc.get("configured"):
        return {
            "configured": False,
            "findings": ["Minecraft server directory is not configured."],
            "system": sys_metrics,
            "minecraft": mc,
        }

    sdir = Path(mc["config"]["server_dir"])
    parsed = parse_minecraft_logs(str(sdir), max_lines=300)
    for entry in parsed.get("entries", []):
        sev = entry.get("severity", "INFO")
        line = f"[{entry.get('timestamp')}] {entry.get('message')}"
        if sev in ("ERROR", "FATAL"):
            errors.append(line[:280])
        elif sev == "WARN":
            warnings.append(line[:280])

    # Check crash reports folder
    crash_dir = sdir / "crash-reports"
    recent_crashes: List[str] = []
    if crash_dir.exists():
        files = sorted(crash_dir.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        recent_crashes = [f.name for f in files[:5]]

    # Diagnostic correlations
    if not mc.get("online"):
        findings.append("Minecraft server appears OFFLINE or unreachable on its configured query port.")
    if parsed.get("overload_count", 0) > 0:
        latest = parsed.get("latest_overload") or {}
        findings.append(
            f"Detected {parsed['overload_count']} server tick overload warning(s); latest ran {latest.get('behind_ms')}ms "
            f"({latest.get('behind_ticks')} ticks) behind."
        )
    if sys_metrics["cpu_usage_percent"] > 80:
        findings.append(
            f"Host CPU saturation is high ({sys_metrics['cpu_usage_percent']}% across {sys_metrics['cpu_cores_logical']} threads), "
            "which can directly starve the Minecraft server thread."
        )
    if sys_metrics["ram_available_gb"] < 3.0:
        findings.append(
            f"Host free RAM is low ({sys_metrics['ram_available_gb']} GB available), increasing Windows paging/GC pause risk."
        )
    if mc.get("process", {}).get("ram_mb") and mc.get("jvm", {}).get("xmx_mb"):
        ratio = mc["process"]["ram_mb"] / float(mc["jvm"]["xmx_mb"])
        if ratio > 0.9:
            findings.append(
                f"Minecraft JVM RSS ({mc['process']['ram_mb']} MB) is above 90% of configured -Xmx ({mc['jvm']['xmx_mb']} MB); "
                "high GC pressure likely."
            )
    if errors:
        findings.append(f"Found {len(errors)} ERROR/FATAL entries in recent server logs requiring inspection.")
    if not findings:
        findings.append("No critical overload or resource bottlenecks detected in current telemetry/logs.")

    return {
        "configured": True,
        "online": mc.get("online"),
        "findings": findings,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "recent_errors": errors[-12:],
        "recent_warnings": warnings[-12:],
        "recent_crash_reports": recent_crashes,
        "system_snapshot": {
            "cpu_percent": sys_metrics["cpu_usage_percent"],
            "ram_used_gb": sys_metrics["ram_used_gb"],
            "ram_available_gb": sys_metrics["ram_available_gb"],
            "disk_free_gb": sys_metrics["disk_free_gb"],
        },
        "minecraft_snapshot": {
            "status": mc.get("status"),
            "tps": mc.get("tps"),
            "mspt": mc.get("mspt"),
            "tps_status": mc.get("tps_status"),
            "process": mc.get("process"),
            "jvm": mc.get("jvm"),
            "players_online": mc.get("players", {}).get("online"),
            "mod_count": mc.get("mod_count"),
        },
    }
