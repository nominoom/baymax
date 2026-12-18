"""Per-turn situational context builder and relative date/time resolver for Baymax."""
from __future__ import annotations

import asyncio
import calendar as cal_mod
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from backend.core.config import logger, settings
from backend.db.database import IntegrationConfig, IntegrationSnapshot, utc_now

_WEEKDAY_MAP: Dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_IN_REL_RE = re.compile(
    r"^in\s+(\d+)\s+(minute|minutes|min|mins|hour|hours|hr|hrs|day|days|week|weeks|month|months)$",
    re.IGNORECASE,
)
_AGO_REL_RE = re.compile(
    r"^(\d+)\s+(minute|minutes|min|mins|hour|hours|hr|hrs|day|days|week|weeks|month|months)\s+ago$",
    re.IGNORECASE,
)
_WEEKDAY_EXPR_RE = re.compile(
    r"^(next|this)\s+(monday|mon|tuesday|tue|tues|wednesday|wed|thursday|thu|thur|thurs|friday|fri|saturday|sat|sunday|sun)$",
    re.IGNORECASE,
)

# Short-TTL cache for Google Calendar events in turn context (never blocks the turn)
_CALENDAR_CTX_CACHE: Dict[str, Any] = {"ts": 0.0, "events": []}
_CALENDAR_CTX_TTL_S = 120.0


def invalidate_turn_context_cache() -> None:
    _CALENDAR_CTX_CACHE["ts"] = 0.0
    _CALENDAR_CTX_CACHE["events"] = []


def _add_months(dt: datetime, months: int) -> datetime:
    month_idx = dt.month - 1 + months
    year = dt.year + month_idx // 12
    month = month_idx % 12 + 1
    last_day = cal_mod.monthrange(year, month)[1]
    return dt.replace(year=year, month=month, day=min(dt.day, last_day))


def resolve_time_expression(
    timezone_name: Optional[str] = None,
    expression: Optional[str] = None,
    now_override: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Return current local date/time/timezone and optionally resolve relative expressions like 'next Thursday' or 'in 3 weeks'."""
    tz_label = (timezone_name or settings.timezone or "America/Detroit").strip()
    try:
        tz = ZoneInfo(tz_label)
    except Exception:
        tz_label = settings.timezone or "America/Detroit"
        tz = ZoneInfo(tz_label)

    now = now_override.astimezone(tz) if now_override else datetime.now(tz)
    result: Dict[str, Any] = {
        "timezone": tz_label,
        "utc_offset": now.strftime("%z"),
        "now_iso": now.isoformat(),
        "date": now.strftime("%Y-%m-%d"),
        "weekday": now.strftime("%A"),
        "time": now.strftime("%I:%M %p").lstrip("0"),
        "time_24h": now.strftime("%H:%M"),
    }

    expr = (expression or "").strip()
    if not expr:
        return result

    low = re.sub(r"\s+", " ", expr.lower())
    target: Optional[datetime] = None

    if low in ("now", "today"):
        target = now
    elif low == "tomorrow":
        target = now + timedelta(days=1)
    elif low == "yesterday":
        target = now - timedelta(days=1)
    else:
        m_wd = _WEEKDAY_EXPR_RE.match(low)
        m_in = _IN_REL_RE.match(low)
        m_ago = _AGO_REL_RE.match(low)

        if m_wd:
            qualifier = m_wd.group(1)
            target_wd = _WEEKDAY_MAP[m_wd.group(2)]
            days_ahead = (target_wd - now.weekday()) % 7
            if qualifier == "next" and days_ahead == 0:
                days_ahead = 7
            target = now + timedelta(days=days_ahead)
        elif m_in:
            amount = int(m_in.group(1))
            unit = m_in.group(2)
            if unit.startswith("min"):
                target = now + timedelta(minutes=amount)
            elif unit.startswith(("hour", "hr")):
                target = now + timedelta(hours=amount)
            elif unit.startswith("day"):
                target = now + timedelta(days=amount)
            elif unit.startswith("week"):
                target = now + timedelta(weeks=amount)
            elif unit.startswith("month"):
                target = _add_months(now, amount)
        elif m_ago:
            amount = int(m_ago.group(1))
            unit = m_ago.group(2)
            if unit.startswith("min"):
                target = now - timedelta(minutes=amount)
            elif unit.startswith(("hour", "hr")):
                target = now - timedelta(hours=amount)
            elif unit.startswith("day"):
                target = now - timedelta(days=amount)
            elif unit.startswith("week"):
                target = now - timedelta(weeks=amount)
            elif unit.startswith("month"):
                target = _add_months(now, -amount)
        else:
            try:
                parsed = datetime.fromisoformat(expr)
                target = parsed.astimezone(tz) if parsed.tzinfo else parsed.replace(tzinfo=tz)
            except Exception:
                target = None

    result["expression"] = expr
    if target is not None:
        result["resolved_iso"] = target.isoformat()
        result["resolved_date"] = target.strftime("%Y-%m-%d")
        result["resolved_weekday"] = target.strftime("%A")
        result["resolved_time_24h"] = target.strftime("%H:%M")
    else:
        result["resolved_iso"] = None
        result["error"] = f"Unrecognized relative date expression: '{expr}'"
    return result


async def _fetch_calendar_events_nonblocking(timeout_s: float) -> List[Dict[str, Any]]:
    now_mono = time.monotonic()
    if (now_mono - _CALENDAR_CTX_CACHE["ts"]) < _CALENDAR_CTX_TTL_S and _CALENDAR_CTX_CACHE["ts"] > 0:
        return list(_CALENDAR_CTX_CACHE["events"])

    try:
        from backend.integrations.adapters.google_calendar import list_events

        events = await asyncio.wait_for(
            list_events(days_ahead=7, max_results=5),
            timeout=timeout_s,
        )
        _CALENDAR_CTX_CACHE["ts"] = time.monotonic()
        _CALENDAR_CTX_CACHE["events"] = list(events or [])
        return list(_CALENDAR_CTX_CACHE["events"])
    except asyncio.TimeoutError:
        logger.debug(f"Turn context calendar fetch skipped after {int(timeout_s * 1000)}ms timeout.")
        return list(_CALENDAR_CTX_CACHE["events"])
    except Exception as exc:
        logger.debug(f"Turn context calendar fetch skipped: {exc}")
        return list(_CALENDAR_CTX_CACHE["events"])


def _read_canvas_deadlines_cached(db: Session, limit: int = 3) -> List[Dict[str, Any]]:
    try:
        snap = (
            db.query(IntegrationSnapshot)
            .filter(IntegrationSnapshot.id == "canvas_lms:academic_overview")
            .first()
        )
        if not snap or not snap.payload_json:
            return []
        payload = json.loads(snap.payload_json)
        raw_assign = payload.get("assignments") or []
        assignments = list(raw_assign.values()) if isinstance(raw_assign, dict) else list(raw_assign)
        now_iso = utc_now().isoformat()
        upcoming = sorted(
            [
                a
                for a in assignments
                if (a.get("due_at_utc") or a.get("due_at"))
                and str(a.get("due_at_utc") or a.get("due_at")) >= now_iso
                and a.get("workflow_state") not in {"submitted", "graded"}
            ],
            key=lambda item: str(item.get("due_at_utc") or item.get("due_at")),
        )
        return [
            {
                "title": a.get("name") or "Untitled assignment",
                "course": a.get("course_name") or "",
                "due_at": a.get("due_at") or a.get("due_at_utc"),
            }
            for a in upcoming[:limit]
        ]
    except Exception:
        return []


async def build_turn_context(
    db: Session,
    timeout_ms: int = 400,
    now_override: Optional[datetime] = None,
) -> str:
    """Build a compact per-turn situational context block (local date/time + upcoming calendar/Canvas items).

    Never blocks the turn: external calendar fetches are cached and skipped if they exceed `timeout_ms`.
    """
    info = resolve_time_expression(settings.timezone, now_override=now_override)
    lines: List[str] = [
        "[SITUATIONAL CONTEXT]",
        f"Local time: {info['weekday']}, {info['date']} at {info['time']} ({info['timezone']})",
    ]

    try:
        rows = (
            db.query(IntegrationConfig)
            .filter(IntegrationConfig.id.in_(["google_calendar", "canvas_lms"]))
            .all()
        )
        status_map = {r.id: (r.status, r.enabled) for r in rows}
    except Exception:
        status_map = {}

    cal_status, cal_enabled = status_map.get("google_calendar", ("not_configured", False))
    if cal_status == "connected" and cal_enabled:
        events = await _fetch_calendar_events_nonblocking(max(0.05, timeout_ms / 1000.0))
        if events:
            lines.append("Next calendar events:")
            for ev in events[:2]:
                title = str(ev.get("summary") or "(Untitled)").strip()
                start = str(ev.get("start") or "").strip()
                lines.append(f"- {title} ({start})")

    canvas_status, canvas_enabled = status_map.get("canvas_lms", ("not_configured", False))
    if canvas_status == "connected" and canvas_enabled:
        deadlines = _read_canvas_deadlines_cached(db, limit=3)
        if deadlines:
            lines.append("Nearest Canvas deadlines:")
            for d in deadlines:
                course_prefix = f"[{d['course']}] " if d.get("course") else ""
                lines.append(f"- {course_prefix}{d['title']} (due {d['due_at']})")

    return "\n".join(lines)
