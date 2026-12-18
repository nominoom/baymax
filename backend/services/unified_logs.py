"""Unified Multi-Source Log Aggregator & Filtering Service for Baymax."""
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.core.config import LOGS_DIR
from backend.db.database import ActivityLog, Message, TaskExecution, ToolActionApproval, utc_now
from backend.services.minecraft_monitor import get_minecraft_config, parse_minecraft_logs

BAYMAX_LOG_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+\|\s+(?P<level>[A-Z]+)\s+\|\s+(?P<name>[^|]+)\|\s+(?P<msg>.*)$"
)


def _norm_severity(raw: Optional[str]) -> str:
    s = (raw or "INFO").upper()
    if s in ("WARNING", "WARN"):
        return "WARN"
    if s in ("CRITICAL", "FATAL", "ERROR", "FAILED"):
        return "ERROR"
    if s in ("DEBUG",):
        return "DEBUG"
    return "INFO"


def query_unified_logs(
    db: Session,
    sources: Optional[List[str]] = None,
    severity: Optional[str] = None,
    query: Optional[str] = None,
    since_minutes: Optional[int] = None,
    include_mc_history: bool = False,
    limit: int = 350,
) -> Dict[str, Any]:
    """Aggregate structured logs across Baymax, AI runtime, Minecraft, Automations, Integrations, and System."""
    all_sources = {
        "baymax_backend",
        "ai_runtime",
        "minecraft_console",
        "automation_events",
        "integration_errors",
        "system_monitoring",
    }
    wanted = set(sources) if sources and "all" not in sources else all_sources
    entries: List[Dict[str, Any]] = []

    cutoff_dt = utc_now() - timedelta(minutes=since_minutes) if since_minutes and since_minutes > 0 else None

    # 1. Baymax backend rotating file log
    if "baymax_backend" in wanted:
        log_path = LOGS_DIR / "baymax.log"
        if log_path.exists():
            try:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-250:]
                for idx, line in enumerate(lines):
                    m = BAYMAX_LOG_LINE_RE.match(line)
                    if m:
                        entries.append(
                            {
                                "id": f"bmx_{idx}",
                                "timestamp": m.group("ts"),
                                "source": "baymax_backend",
                                "severity": _norm_severity(m.group("level")),
                                "logger": m.group("name").strip(),
                                "message": m.group("msg"),
                            }
                        )
                    else:
                        entries.append(
                            {
                                "id": f"bmx_raw_{idx}",
                                "timestamp": "",
                                "source": "baymax_backend",
                                "severity": "INFO",
                                "logger": "baymax",
                                "message": line,
                            }
                        )
            except Exception:
                pass

    # 2. AI inference runtime logs (recent completed/failed assistant generations)
    if "ai_runtime" in wanted:
        q_msgs = (
            db.query(Message)
            .filter(Message.role == "assistant")
            .order_by(Message.created_at.desc())
            .limit(40)
            .all()
        )
        for m in q_msgs:
            if cutoff_dt and m.created_at:
                cdt = m.created_at
                if cdt.tzinfo is None:
                    cdt = cdt.replace(tzinfo=cutoff_dt.tzinfo)
                if cdt < cutoff_dt:
                    continue
            sev = "ERROR" if m.status == "error" else ("WARN" if m.status == "cancelled" else "INFO")
            stats_str = (
                f"model={m.model or 'unknown'} status={m.status} "
                f"ttft={m.ttft_ms}ms duration={m.duration_ms}ms speed={m.tokens_per_second}tok/s tokens={m.token_count}"
            )
            if m.error_message:
                stats_str += f" | error={m.error_message}"
            entries.append(
                {
                    "id": f"ai_{m.id}",
                    "timestamp": m.created_at.isoformat() if m.created_at else "",
                    "source": "ai_runtime",
                    "severity": sev,
                    "logger": "ollama",
                    "message": stats_str,
                }
            )

    # 3. Minecraft console logs
    if "minecraft_console" in wanted:
        mc_cfg = get_minecraft_config(db)
        if mc_cfg.get("server_dir"):
            mc_data = parse_minecraft_logs(
                mc_cfg["server_dir"],
                max_lines=250,
                include_history_gz=include_mc_history,
            )
            for idx, item in enumerate(mc_data.get("entries", [])):
                entries.append(
                    {
                        "id": f"mc_{idx}",
                        "timestamp": item.get("timestamp", ""),
                        "source": "minecraft_console",
                        "severity": _norm_severity(item.get("severity")),
                        "logger": item.get("logger", "minecraft"),
                        "message": item.get("message", ""),
                        "highlight": bool(item.get("highlight")),
                    }
                )

    # 4. Automation events
    if "automation_events" in wanted:
        execs = db.query(TaskExecution).order_by(TaskExecution.started_at.desc()).limit(45).all()
        for ex in execs:
            if cutoff_dt and ex.started_at:
                edt = ex.started_at
                if edt.tzinfo is None:
                    edt = edt.replace(tzinfo=cutoff_dt.tzinfo)
                if edt < cutoff_dt:
                    continue
            sev = "ERROR" if ex.status == "failed" else ("WARN" if ex.retry_count > 0 else "INFO")
            msg = f"[{ex.task.name if ex.task else ex.task_id}] ({ex.trigger_type}) {ex.status}: {ex.output_summary or ex.error_details or ''}"
            entries.append(
                {
                    "id": f"auto_{ex.id}",
                    "timestamp": ex.started_at.isoformat() if ex.started_at else "",
                    "source": "automation_events",
                    "severity": sev,
                    "logger": "scheduler",
                    "message": msg.strip(),
                }
            )

    # 5. Integration & Tool events / errors
    if "integration_errors" in wanted:
        tools = db.query(ToolActionApproval).order_by(ToolActionApproval.created_at.desc()).limit(45).all()
        for t in tools:
            if cutoff_dt and t.created_at:
                tdt = t.created_at
                if tdt.tzinfo is None:
                    tdt = tdt.replace(tzinfo=cutoff_dt.tzinfo)
                if tdt < cutoff_dt:
                    continue
            sev = "ERROR" if t.status in ("failed", "rejected") else ("WARN" if t.status in ("pending", "expired") else "INFO")
            msg = f"[{t.tool_id}] status={t.status} | {t.summary or t.error_message or t.reason}"
            entries.append(
                {
                    "id": f"tool_{t.id}",
                    "timestamp": t.created_at.isoformat() if t.created_at else "",
                    "source": "integration_errors",
                    "severity": sev,
                    "logger": t.trigger_source or "tools",
                    "message": msg,
                }
            )

    # 6. System monitoring events
    if "system_monitoring" in wanted:
        acts = (
            db.query(ActivityLog)
            .filter(ActivityLog.event_type.in_(["system", "minecraft", "integration"]))
            .order_by(ActivityLog.created_at.desc())
            .limit(50)
            .all()
        )
        for a in acts:
            if cutoff_dt and a.created_at:
                adt = a.created_at
                if adt.tzinfo is None:
                    adt = adt.replace(tzinfo=cutoff_dt.tzinfo)
                if adt < cutoff_dt:
                    continue
            entries.append(
                {
                    "id": f"sys_{a.id}",
                    "timestamp": a.created_at.isoformat() if a.created_at else "",
                    "source": "system_monitoring",
                    "severity": _norm_severity(a.severity),
                    "logger": a.source_event or a.event_type,
                    "message": f"{a.title} — {a.details or a.error_details or ''}".strip(" —"),
                }
            )

    # Apply severity & search filters
    sev_filter = severity.upper() if severity and severity.lower() != "all" else None
    q_filter = query.strip().lower() if query and query.strip() else None

    filtered: List[Dict[str, Any]] = []
    for item in entries:
        if sev_filter and item["severity"] != sev_filter:
            continue
        if q_filter:
            hay = f"{item.get('source', '')} {item.get('logger', '')} {item.get('message', '')} {item.get('timestamp', '')}".lower()
            if q_filter not in hay:
                continue
        filtered.append(item)

    return {
        "total": len(filtered),
        "entries": filtered[-limit:],
    }
