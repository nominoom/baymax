"""Official Google Calendar API v3 Adapter (America/Detroit timezone & recurring events)."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import httpx

from backend.core.config import settings
from backend.security.credentials import redact_secrets
from backend.security.google_oauth import get_valid_google_access_token, list_google_accounts

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"


def _parse_event_dt(dt_obj: Dict[str, Any], default_tz: ZoneInfo) -> tuple[Optional[datetime], bool]:
    if not dt_obj:
        return None, False
    if "dateTime" in dt_obj:
        dt = datetime.fromisoformat(dt_obj["dateTime"].replace("Z", "+00:00"))
        return dt.astimezone(default_tz), False
    if "date" in dt_obj:
        d = datetime.fromisoformat(dt_obj["date"])
        return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=default_tz), True
    return None, False


async def list_calendars() -> List[Dict[str, Any]]:
    token, _, _ = await get_valid_google_access_token("calendar")
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get(f"{CALENDAR_API_BASE}/users/me/calendarList", headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Google Calendar API error ({resp.status_code}): {redact_secrets(resp.text[:200])}")
        items = resp.json().get("items", [])
    return [
        {
            "id": c.get("id"),
            "summary": c.get("summary"),
            "primary": bool(c.get("primary")),
            "timeZone": c.get("timeZone", settings.timezone),
            "accessRole": c.get("accessRole"),
        }
        for c in items
    ]


async def list_events(
    calendar_id: str = "primary",
    days_ahead: int = 7,
    time_min_iso: Optional[str] = None,
    time_max_iso: Optional[str] = None,
    query: Optional[str] = None,
    max_results: int = 40,
    account: Optional[str] = None,
) -> List[Dict[str, Any]]:
    accounts = list_google_accounts()
    target_accounts = [account] if account else ([a["account_id"] for a in accounts] or [None])
    tz = ZoneInfo(settings.timezone)
    now_local = datetime.now(tz)
    t_min = time_min_iso or now_local.isoformat()
    t_max = time_max_iso or (now_local + timedelta(days=days_ahead)).isoformat()

    events: List[Dict[str, Any]] = []
    for acc_id in target_accounts:
        try:
            token, _, acc_email = await get_valid_google_access_token("calendar", account=acc_id)
        except PermissionError:
            if account or len(target_accounts) == 1:
                raise
            continue
        acc_label = next((a["label"] for a in accounts if a["account_id"] == acc_id or a["email"] == acc_email), "Personal")
        headers = {"Authorization": f"Bearer {token}"}
        params: Dict[str, Any] = {
            "timeMin": t_min,
            "timeMax": t_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeZone": settings.timezone,
            "maxResults": min(100, max(1, max_results)),
        }
        if query and query.strip():
            params["q"] = query.strip()

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events",
                headers=headers,
                params=params,
            )
            if resp.status_code == 401:
                raise PermissionError(f"Google Calendar authentication expired (401) for {acc_email}. Reconnect Google.")
            if resp.status_code != 200:
                raise RuntimeError(f"Google Calendar API error ({resp.status_code}): {redact_secrets(resp.text[:200])}")
            items = resp.json().get("items", [])

        for ev in items:
            start_dt, all_day = _parse_event_dt(ev.get("start", {}), tz)
            end_dt, _ = _parse_event_dt(ev.get("end", {}), tz)
            events.append(
                {
                    "id": ev.get("id"),
                    "calendar_id": calendar_id,
                    "account_email": acc_email,
                    "account_label": acc_label,
                    "summary": ev.get("summary", "(No Title)"),
                    "description": (ev.get("description") or "")[:400],
                    "location": ev.get("location", ""),
                    "start": start_dt.isoformat() if start_dt else None,
                    "end": end_dt.isoformat() if end_dt else None,
                    "all_day": all_day,
                    "status": ev.get("status"),
                    "html_link": ev.get("htmlLink"),
                    "attendees": [a.get("email") for a in ev.get("attendees", []) if a.get("email")],
                }
            )
    events.sort(key=lambda e: e.get("start") or "")
    return events[:max_results]


async def find_free_slots(
    days_ahead: int = 3,
    min_duration_minutes: int = 60,
    work_start_hour: int = 8,
    work_end_hour: int = 22,
    calendar_id: str = "primary",
    account: Optional[str] = None,
) -> Dict[str, Any]:
    """Find merged open availability slots across all connected Google calendars (or a specific account)."""
    tz = ZoneInfo(settings.timezone)
    now_local = datetime.now(tz)
    events = await list_events(calendar_id=calendar_id, days_ahead=days_ahead, account=account)

    busy_intervals: List[tuple[datetime, datetime, str]] = []
    for ev in events:
        if ev["status"] == "cancelled" or not ev["start"] or not ev["end"]:
            continue
        s = datetime.fromisoformat(ev["start"])
        e = datetime.fromisoformat(ev["end"])
        busy_intervals.append((s, e, ev["summary"]))
    busy_intervals.sort(key=lambda x: x[0])

    # Detect conflicts
    conflicts = []
    for i in range(len(busy_intervals) - 1):
        s1, e1, n1 = busy_intervals[i]
        s2, e2, n2 = busy_intervals[i + 1]
        if s2 < e1:
            conflicts.append({"event_1": n1, "event_2": n2, "overlap_start": s2.isoformat()})

    # Calculate open windows across requested days
    free_slots: List[Dict[str, Any]] = []
    for offset in range(days_ahead):
        day_date = (now_local + timedelta(days=offset)).date()
        window_start = datetime(day_date.year, day_date.month, day_date.day, work_start_hour, 0, tzinfo=tz)
        window_end = datetime(day_date.year, day_date.month, day_date.day, work_end_hour, 0, tzinfo=tz)
        if offset == 0 and now_local > window_start:
            # Round up to next 15 min
            mins = ((now_local.minute // 15) + 1) * 15
            window_start = now_local.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=mins)
        if window_start >= window_end:
            continue

        cursor = window_start
        for bs, be, _ in busy_intervals:
            if be <= cursor:
                continue
            if bs >= window_end:
                break
            if bs > cursor:
                gap_mins = int((bs - cursor).total_seconds() // 60)
                if gap_mins >= min_duration_minutes:
                    free_slots.append(
                        {
                            "start": cursor.isoformat(),
                            "end": bs.isoformat(),
                            "duration_minutes": gap_mins,
                        }
                    )
            cursor = max(cursor, min(be, window_end))

        if cursor < window_end:
            gap_mins = int((window_end - cursor).total_seconds() // 60)
            if gap_mins >= min_duration_minutes:
                free_slots.append(
                    {
                        "start": cursor.isoformat(),
                        "end": window_end.isoformat(),
                        "duration_minutes": gap_mins,
                    }
                )

    return {
        "timezone": settings.timezone,
        "free_slots": free_slots[:20],
        "conflicts": conflicts,
        "events_checked": len(events),
    }


async def create_calendar_event(params: Dict[str, Any]) -> Dict[str, Any]:
    token, _, acc_email = await get_valid_google_access_token(
        "calendar.events", account=params.get("account"), require_explicit=True
    )
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    calendar_id = params.get("calendar_id") or "primary"

    body: Dict[str, Any] = {
        "summary": params["title"],
        "description": params.get("description", ""),
        "location": params.get("location", ""),
        "start": {"dateTime": params["start_iso"], "timeZone": params.get("timezone", settings.timezone)},
        "end": {"dateTime": params["end_iso"], "timeZone": params.get("timezone", settings.timezone)},
    }
    if params.get("attendees"):
        body["attendees"] = [{"email": em} for em in params["attendees"]]

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events",
            headers=headers,
            json=body,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Failed to create event ({resp.status_code}): {redact_secrets(resp.text[:200])}")
        created = resp.json()

    return {
        "created": True,
        "event_id": created.get("id"),
        "account": acc_email,
        "summary": created.get("summary"),
        "start": created.get("start"),
        "end": created.get("end"),
        "html_link": created.get("htmlLink"),
    }


async def update_calendar_event(params: Dict[str, Any]) -> Dict[str, Any]:
    token, _, acc_email = await get_valid_google_access_token(
        "calendar.events", account=params.get("account"), require_explicit=True
    )
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    calendar_id = params.get("calendar_id") or "primary"
    event_id = params["event_id"]

    patch_body: Dict[str, Any] = {}
    if params.get("title"):
        patch_body["summary"] = params["title"]
    if params.get("description") is not None:
        patch_body["description"] = params["description"]
    if params.get("start_iso"):
        patch_body["start"] = {"dateTime": params["start_iso"], "timeZone": settings.timezone}
    if params.get("end_iso"):
        patch_body["end"] = {"dateTime": params["end_iso"], "timeZone": settings.timezone}

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.patch(
            f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events/{event_id}",
            headers=headers,
            json=patch_body,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Failed to update event ({resp.status_code}): {redact_secrets(resp.text[:200])}")
        updated = resp.json()
    return {"updated": True, "event_id": updated.get("id"), "account": acc_email, "summary": updated.get("summary")}


async def delete_calendar_event(params: Dict[str, Any]) -> Dict[str, Any]:
    token, _, acc_email = await get_valid_google_access_token(
        "calendar.events", account=params.get("account"), require_explicit=True
    )
    headers = {"Authorization": f"Bearer {token}"}
    calendar_id = params.get("calendar_id") or "primary"
    event_id = params["event_id"]

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.delete(
            f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events/{event_id}",
            headers=headers,
        )
        if resp.status_code not in (200, 204):
            raise RuntimeError(f"Failed to cancel event ({resp.status_code}): {redact_secrets(resp.text[:200])}")
    return {"cancelled": True, "event_id": event_id, "account": acc_email}
