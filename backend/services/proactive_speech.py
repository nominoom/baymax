"""Proactive Speech Policy, Presence/DND Detection, Daily Digest, and 'What Did I Miss?' Summary."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from backend.core.config import logger, settings
from backend.core.settings_cache import get_cached_setting
from backend.db.database import NotificationItem, ToolActionApproval, utc_now
from backend.services.notifications import create_notification, is_in_quiet_hours

LOW_PRIORITY_DIGEST_THRESHOLD = 40


def score_notification_importance(
    category: str,
    severity: str = "info",
    title: str = "",
    message: str = "",
    *,
    is_morning_briefing: bool = False,
) -> int:
    """Compute a 0-100 importance score for proactive delivery decisions."""
    if is_morning_briefing:
        return 85
    cat = (category or "").strip().lower()
    sev = (severity or "info").strip().lower()
    low_text = f"{title} {message}".lower()

    base_map = {
        "reminder": 85,
        "approval_required": 82,
        "deadline": 80,
        "automation_failure": 76,
        "connectivity": 72,
        "budget": 75,
        "warning": 70,
        "trigger": 65,
        "morning_briefing": 85,
        "automation_complete": 45,
        "integration": 40,
        "memory_approval": 30,
        "digest": 35,
        "task": 50,
    }
    score = base_map.get(cat, 50)

    if sev == "error":
        score = max(score, 85)
    elif sev == "warning":
        score = max(score, 70)

    if any(k in low_text for k in ("30 min", "30m", "urgent", "overdue", "server down", "crashed")):
        score = min(100, score + 15)
    elif any(k in low_text for k in ("3 hour", "3h", "due soon")):
        score = min(100, score + 8)

    return max(0, min(100, int(score)))


def _parse_iso_dt(raw: str) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(settings.timezone))
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def is_user_in_meeting(now: Optional[datetime] = None) -> bool:
    """Return True if cached Google Calendar events show the user is currently in a meeting."""
    try:
        from backend.agents.context import _CALENDAR_CTX_CACHE

        now_utc = (now or datetime.now(timezone.utc))
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        else:
            now_utc = now_utc.astimezone(timezone.utc)

        for ev in (_CALENDAR_CTX_CACHE.get("events") or []):
            if not isinstance(ev, dict):
                continue
            start_dt = _parse_iso_dt(str(ev.get("start") or ""))
            end_dt = _parse_iso_dt(str(ev.get("end") or ""))
            if start_dt and end_dt and start_dt <= now_utc <= end_dt:
                return True
    except Exception:
        pass
    return False


def is_fullscreen_app_active() -> bool:
    """Best-effort Windows check for whether a full-screen app or game occupies the primary monitor."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        win_w = rect.right - rect.left
        win_h = rect.bottom - rect.top
        # Exclude desktop shell itself (Progman / WorkerW)
        cls_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls_buf, 64)
        if cls_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False
        return screen_w > 0 and screen_h > 0 and win_w >= screen_w and win_h >= screen_h
    except Exception:
        return False


def is_mic_in_use() -> bool:
    """Return True if Baymax's voice pipeline is actively capturing speech or playing audio."""
    try:
        from backend.services.voice.coordinator import voice_coordinator

        return bool(
            getattr(voice_coordinator, "stt_active", False)
            or getattr(voice_coordinator, "state", "") in ("listening", "processing", "speaking")
        )
    except Exception:
        return False


def should_speak_proactively(
    db: Session,
    importance_score: int,
    *,
    is_morning_briefing: bool = False,
    now: Optional[datetime] = None,
    in_meeting: Optional[bool] = None,
    fullscreen: Optional[bool] = None,
    mic_in_use: Optional[bool] = None,
) -> Dict[str, Any]:
    """Evaluate proactive speech policy against DND, quiet hours, meeting, fullscreen, mic, and importance."""
    if not bool(get_cached_setting(db, "proactive_speech_enabled", True)):
        return {"speak": False, "chime_only": False, "reason": "proactive_speech_disabled"}
    if bool(get_cached_setting(db, "proactive_dnd_enabled", False)):
        return {"speak": False, "chime_only": True, "reason": "dnd_enabled"}
    if is_in_quiet_hours(db, now=now):
        return {"speak": False, "chime_only": True, "reason": "quiet_hours"}

    min_imp = int(get_cached_setting(db, "proactive_min_speech_importance", 75) or 75)
    if not is_morning_briefing and importance_score < min_imp:
        return {"speak": False, "chime_only": False, "reason": "below_speech_threshold"}

    meeting_now = is_user_in_meeting(now=now) if in_meeting is None else bool(in_meeting)
    if meeting_now:
        return {"speak": False, "chime_only": True, "reason": "in_meeting"}

    fs_now = is_fullscreen_app_active() if fullscreen is None else bool(fullscreen)
    if fs_now:
        return {"speak": False, "chime_only": True, "reason": "fullscreen_app"}

    mic_now = is_mic_in_use() if mic_in_use is None else bool(mic_in_use)
    if mic_now:
        return {"speak": False, "chime_only": True, "reason": "mic_in_use"}

    return {"speak": True, "chime_only": False, "reason": "ok"}


async def deliver_proactive_alert(
    db: Session,
    category: str,
    title: str,
    message: str,
    *,
    severity: str = "info",
    dedupe_key: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[str] = None,
    importance_score: Optional[int] = None,
    is_morning_briefing: bool = False,
    now: Optional[datetime] = None,
    speak_fn: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Create a scored notification and either speak it proactively, chime softly, or batch for daily digest."""
    score = (
        int(importance_score)
        if importance_score is not None
        else score_notification_importance(
            category, severity, title, message, is_morning_briefing=is_morning_briefing
        )
    )
    batched = score < LOW_PRIORITY_DIGEST_THRESHOLD and not is_morning_briefing
    decision = should_speak_proactively(
        db,
        score,
        is_morning_briefing=is_morning_briefing,
        now=now,
    )

    notif = create_notification(
        category=category,
        title=title,
        message=message,
        severity=severity,
        dedupe_key=dedupe_key,
        source_type=source_type,
        source_id=source_id,
        importance_score=score,
        spoken=bool(decision["speak"]),
        batched_for_digest=batched,
        db=db,
    )

    spoken_text = f"{title}. {message}".strip()
    if decision["speak"]:
        try:
            if speak_fn is not None:
                res = speak_fn(spoken_text)
                if hasattr(res, "__await__"):
                    await res
            else:
                from backend.services.voice.coordinator import voice_coordinator

                await voice_coordinator.broadcast(
                    {
                        "type": "proactive_speech",
                        "title": title,
                        "text": spoken_text[:400],
                        "importance": score,
                    }
                )
                if not voice_coordinator._ui_clients:
                    await voice_coordinator._play_local_tts_headless(spoken_text[:400])
        except Exception as exc:
            logger.debug(f"Proactive speech delivery skipped: {exc}")
    elif decision["chime_only"]:
        try:
            from backend.services.voice.coordinator import voice_coordinator

            await voice_coordinator.broadcast(
                {
                    "type": "proactive_chime",
                    "title": title,
                    "reason": decision["reason"],
                    "importance": score,
                }
            )
        except Exception:
            pass

    return {
        "notification": notif,
        "importance_score": score,
        "decision": decision,
        "batched_for_digest": batched,
    }


def build_what_did_i_miss_summary(db: Session, limit: int = 8) -> str:
    """Summarize unread/unspoken notifications and pending Protected approvals for 'what did I miss?'."""
    unread = (
        db.query(NotificationItem)
        .filter(
            NotificationItem.dismissed == False,
            NotificationItem.read == False,
        )
        .order_by(NotificationItem.importance_score.desc(), NotificationItem.created_at.desc())
        .limit(limit)
        .all()
    )
    pending_approvals = (
        db.query(ToolActionApproval)
        .filter(ToolActionApproval.status == "pending")
        .order_by(ToolActionApproval.created_at.desc())
        .limit(5)
        .all()
    )

    if not unread and not pending_approvals:
        return "You haven't missed anything. All notifications are caught up and no approvals are waiting."

    parts: List[str] = []
    if pending_approvals:
        names = ", ".join(a.tool_name for a in pending_approvals[:3])
        parts.append(
            f"You have {len(pending_approvals)} pending approval{'s' if len(pending_approvals) != 1 else ''}: {names}."
        )
    if unread:
        top_items = [f"{n.title}" for n in unread[:4]]
        parts.append(
            f"You have {len(unread)} unread notification{'s' if len(unread) != 1 else ''}: "
            + "; ".join(top_items)
            + "."
        )
    return " ".join(parts)


def build_and_send_daily_digest(db: Session, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Batch unread low-priority notifications from the last 24h into one daily digest notification."""
    ref_now = now or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    cutoff = (ref_now - timedelta(hours=24)).replace(tzinfo=None)

    low_items = (
        db.query(NotificationItem)
        .filter(
            NotificationItem.batched_for_digest == True,
            NotificationItem.read == False,
            NotificationItem.dismissed == False,
            NotificationItem.created_at >= cutoff,
        )
        .order_by(NotificationItem.created_at.asc())
        .all()
    )
    if not low_items:
        return None

    lines = [f"- {item.title}: {(item.message or '')[:100]}" for item in low_items[:15]]
    digest_body = f"{len(low_items)} low-priority update(s) today:\n" + "\n".join(lines)
    for item in low_items:
        item.read = True
        item.batched_for_digest = False
    db.commit()

    day_key = ref_now.strftime("%Y-%m-%d")
    return create_notification(
        category="digest",
        title=f"Daily Digest ({len(low_items)} updates)",
        message=digest_body,
        severity="info",
        dedupe_key=f"daily_digest_{day_key}",
        source_type="digest",
        importance_score=45,
        batched_for_digest=False,
        db=db,
    )
