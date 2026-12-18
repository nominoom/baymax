"""Structured Natural-Language Automation Parser (America/Detroit timezone-aware)."""
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from backend.core.config import settings


WEEKDAY_MAP = {
    "monday": 1, "mon": 1,
    "tuesday": 2, "tue": 2, "tues": 2,
    "wednesday": 3, "wed": 3,
    "thursday": 4, "thu": 4, "thurs": 4,
    "friday": 5, "fri": 5,
    "saturday": 6, "sat": 6,
    "sunday": 0, "sun": 0,
}

SCHEDULING_INTENT_PATTERN = re.compile(
    r"\b(remind me|schedule|every day|daily|every morning|every evening|every night|every week|weekly|every (?:mon|tue|wed|thu|fri|sat|sun)\w*|every hour|hourly|every \d+ (?:minute|hour)s?|tomorrow at|tonight at|at \d{1,2}(?::\d{2})?\s*(?:am|pm))\b",
    re.IGNORECASE,
)

TIME_PATTERN = re.compile(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE)
TIME_24_PATTERN = re.compile(r"\b(?:at\s+)(\d{1,2}):(\d{2})\b")
EVERY_HOURS_PATTERN = re.compile(r"\bevery\s+(\d+)?\s*hours?\b|\bhourly\b", re.IGNORECASE)
EVERY_MINS_PATTERN = re.compile(r"\bevery\s+(\d+)\s*minutes?\b", re.IGNORECASE)
IN_RELATIVE_PATTERN = re.compile(r"\bin\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", re.IGNORECASE)


class ProposedAutomation(BaseModel):
    detected: bool
    needs_clarification: bool = False
    clarification_question: Optional[str] = None
    name: str = ""
    description: str = ""
    routine_key: str = "custom_prompt"
    schedule_type: str = "cron"  # cron | once | interval
    cron_expression: str = "0 9 * * *"
    run_at_iso: Optional[str] = None
    interval_seconds: Optional[int] = None
    timezone: str = settings.timezone
    prompt_or_config: Dict[str, Any] = {}
    natural_language_summary: str = ""


def _parse_hour_minute(text: str) -> Optional[tuple[int, int]]:
    m = TIME_PATTERN.search(text)
    if m:
        hr = int(m.group(1))
        mn = int(m.group(2) or 0)
        ampm = m.group(3).lower()
        if hr == 12:
            hr = 0 if ampm == "am" else 12
        elif ampm == "pm":
            hr += 12
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            return hr, mn

    m24 = TIME_24_PATTERN.search(text)
    if m24:
        hr = int(m24.group(1))
        mn = int(m24.group(2))
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            return hr, mn

    if "morning" in text.lower():
        return 8, 0
    if "evening" in text.lower():
        return 20, 0
    if "tonight" in text.lower() or "night" in text.lower():
        return 21, 0
    return None


def _infer_routine_key(text: str) -> str:
    low = text.lower()
    if any(w in low for w in ("server status", "health check", "system status", "cpu", "ram", "backend")):
        return "system_health"
    if any(w in low for w in ("morning briefing", "daily briefing", "upcoming week", "summarize my week", "summarize my upcoming")):
        return "morning_briefing"
    if any(w in low for w in ("evening review", "due tomorrow", "obligations")):
        return "evening_review"
    if any(w in low for w in ("remind me", "reminder", "assignment", "project", "deadline")):
        return "project_reminder"
    return "custom_prompt"


def _extract_action_description(text: str) -> str:
    cleaned = re.sub(
        r"^(?:hey\s+baymax[, ]*|please\s+|can you\s+)?",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )
    return cleaned.rstrip(".").strip()


def parse_natural_language_automation(
    user_message: str,
    tz_name: str = settings.timezone,
) -> ProposedAutomation:
    """Detect and parse a structured automation proposal from natural-language chat."""
    text = user_message.strip()
    if not SCHEDULING_INTENT_PATTERN.search(text):
        return ProposedAutomation(detected=False)

    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    low = text.lower()
    action_text = _extract_action_description(text)
    routine_key = _infer_routine_key(text)

    # 0. Relative one-off countdown reminders ("remind me in 20 minutes to check the oven")
    m_rel = IN_RELATIVE_PATTERN.search(low)
    if m_rel and "remind" in low:
        qty = max(1, int(m_rel.group(1)))
        unit = m_rel.group(2).lower()
        delta = timedelta(hours=qty) if unit.startswith("h") else timedelta(minutes=qty)
        run_dt = now_local + delta
        msg_clean = re.sub(
            r"^(?:hey\s+baymax[, ]*)?(?:please\s+)?remind\s+me\s+in\s+\d+\s*(?:minutes?|mins?|hours?|hrs?)\s*(?:to\s+)?",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip(" .") or action_text
        return ProposedAutomation(
            detected=True,
            name=f"Reminder: {msg_clean[:60]}",
            description=f"Spoken reminder in {qty} {unit}: {msg_clean}",
            routine_key="spoken_reminder",
            schedule_type="once",
            cron_expression="0 9 * * *",
            run_at_iso=run_dt.isoformat(),
            timezone=tz_name,
            prompt_or_config={"message": msg_clean, "action": msg_clean},
            natural_language_summary=f"In {qty} {unit} ({run_dt.strftime('%I:%M %p').lstrip('0')}), remind you to {msg_clean}.",
        )

    # 1. Interval schedules ("every hour", "every 2 hours", "every 30 minutes")
    m_hrs = EVERY_HOURS_PATTERN.search(low)
    m_mins = EVERY_MINS_PATTERN.search(low)
    if m_hrs:
        hours = int(m_hrs.group(1)) if m_hrs.group(1) else 1
        hours = max(1, min(24, hours))
        interval_sec = hours * 3600
        cron_expr = "0 * * * *" if hours == 1 else f"0 */{hours} * * *"
        name = "Hourly System Health Check" if routine_key == "system_health" else f"Every {hours}h Automation"
        summary = f"Run every {hours} hour(s) ({tz_name}): {action_text}"
        return ProposedAutomation(
            detected=True,
            name=name,
            description=action_text,
            routine_key=routine_key,
            schedule_type="interval",
            cron_expression=cron_expr,
            interval_seconds=interval_sec,
            timezone=tz_name,
            prompt_or_config={"action": action_text, "custom_prompt": action_text},
            natural_language_summary=summary,
        )

    if m_mins:
        mins = max(5, min(59, int(m_mins.group(1))))
        interval_sec = mins * 60
        cron_expr = f"*/{mins} * * * *"
        summary = f"Run every {mins} minutes ({tz_name}): {action_text}"
        return ProposedAutomation(
            detected=True,
            name=f"Every {mins}m Check",
            description=action_text,
            routine_key=routine_key,
            schedule_type="interval",
            cron_expression=cron_expr,
            interval_seconds=interval_sec,
            timezone=tz_name,
            prompt_or_config={"action": action_text, "custom_prompt": action_text},
            natural_language_summary=summary,
        )

    hm = _parse_hour_minute(text)

    # 2. Weekly weekday schedule ("every Monday at 9 AM")
    found_weekday = None
    for day_word, cron_dow in WEEKDAY_MAP.items():
        if re.search(rf"\bevery\s+{day_word}\b", low):
            found_weekday = (day_word.capitalize(), cron_dow)
            break

    if found_weekday:
        if hm is None:
            return ProposedAutomation(
                detected=True,
                needs_clarification=True,
                clarification_question=f"What time on {found_weekday[0]} ({tz_name}) would you like me to run this automation?",
            )
        hr, mn = hm
        cron_expr = f"{mn} {hr} * * {found_weekday[1]}"
        time_label = f"{hr:02d}:{mn:02d}"
        summary = f"Every {found_weekday[0]} at {time_label} ({tz_name}): {action_text}"
        return ProposedAutomation(
            detected=True,
            name=f"Weekly {found_weekday[0]} Routine",
            description=action_text,
            routine_key=routine_key,
            schedule_type="cron",
            cron_expression=cron_expr,
            timezone=tz_name,
            prompt_or_config={"action": action_text, "custom_prompt": action_text},
            natural_language_summary=summary,
        )

    # 3. Daily recurring ("every day", "daily", "every morning", "every evening")
    if any(phrase in low for phrase in ("every day", "daily", "every morning", "every evening", "every night")):
        if hm is None:
            return ProposedAutomation(
                detected=True,
                needs_clarification=True,
                clarification_question=f"What time of day ({tz_name}) should this daily task run?",
            )
        hr, mn = hm
        cron_expr = f"{mn} {hr} * * *"
        summary = f"Daily at {hr:02d}:{mn:02d} ({tz_name}): {action_text}"
        return ProposedAutomation(
            detected=True,
            name="Daily Scheduled Routine",
            description=action_text,
            routine_key=routine_key,
            schedule_type="cron",
            cron_expression=cron_expr,
            timezone=tz_name,
            prompt_or_config={"action": action_text, "custom_prompt": action_text},
            natural_language_summary=summary,
        )

    # 4. One-time reminder ("tomorrow at 8 PM", "today at 5 PM", "tonight at 9 PM")
    if "tomorrow" in low or "tonight" in low or "today" in low or "remind me" in low:
        if hm is None:
            return ProposedAutomation(
                detected=True,
                needs_clarification=True,
                clarification_question=f"I can schedule that reminder for you. What specific date and time ({tz_name}) should it trigger?",
            )
        hr, mn = hm
        target_date = now_local.date()
        if "tomorrow" in low:
            target_date = target_date + timedelta(days=1)
        target_dt = datetime(target_date.year, target_date.month, target_date.day, hr, mn, 0, tzinfo=tz)
        if target_dt <= now_local and "tomorrow" not in low:
            target_dt = target_dt + timedelta(days=1)

        # Clean reminder label
        rem_match = re.search(r"\bto\s+(.+)$", action_text, re.IGNORECASE)
        short_label = rem_match.group(1).strip() if rem_match else action_text
        name = f"Reminder: {short_label[:60]}"
        summary = f"One-time reminder on {target_dt.strftime('%Y-%m-%d at %I:%M %p %Z')}: {short_label}"
        return ProposedAutomation(
            detected=True,
            name=name,
            description=action_text,
            routine_key="project_reminder",
            schedule_type="once",
            cron_expression="",
            run_at_iso=target_dt.isoformat(),
            timezone=tz_name,
            prompt_or_config={"reminder_text": short_label, "action": action_text},
            natural_language_summary=summary,
        )

    return ProposedAutomation(
        detected=True,
        needs_clarification=True,
        clarification_question=f"Please specify when and how often ({tz_name}) this task should run (for example: 'tomorrow at 8 PM' or 'every Monday at 9 AM').",
    )
