"""Official Canvas LMS REST API v1 Adapter with Pagination, Timezone Awareness, and Snapshot Diffing."""
import html
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.db.database import IntegrationConfig, IntegrationSnapshot, utc_now
from backend.security.credentials import get_secret, redact_secrets
from backend.services.notifications import create_notification

HTML_TAG_RE = re.compile(r"<[^>]+>")
NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


def _strip_html(raw: Optional[str]) -> str:
    if not raw:
        return ""
    cleaned = HTML_TAG_RE.sub(" ", raw)
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_base_url(base_url: str) -> str:
    clean = (base_url or "").strip().rstrip("/")
    if clean and not clean.startswith("http"):
        clean = f"https://{clean}"
    return clean


def _to_detroit_iso(iso_str: Optional[str]) -> Optional[str]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(ZoneInfo(settings.timezone)).isoformat()
    except Exception:
        return iso_str


async def _canvas_get_paginated(
    client: httpx.AsyncClient,
    url: str,
    headers: Dict[str, str],
    params: Optional[Dict[str, Any]] = None,
    max_pages: int = 5,
) -> List[Any]:
    results: List[Any] = []
    next_url: Optional[str] = url
    next_params: Optional[Dict[str, Any]] = params

    for _ in range(max_pages):
        if not next_url:
            break
        resp = await client.get(next_url, headers=headers, params=next_params)
        if resp.status_code == 401:
            raise PermissionError("Canvas authentication failed (401 Unauthorized). Reconnect with a valid token.")
        if resp.status_code == 403:
            raise PermissionError("Canvas permission denied (403 Forbidden) for this resource.")
        if resp.status_code == 429:
            raise RuntimeError("Canvas API rate limit exceeded (429). Try again shortly.")
        if resp.status_code != 200:
            raise RuntimeError(f"Canvas API returned HTTP {resp.status_code}: {redact_secrets(resp.text[:200])}")

        data = resp.json()
        if isinstance(data, list):
            results.extend(data)
        else:
            results.append(data)

        link_hdr = resp.headers.get("Link", "")
        m = NEXT_LINK_RE.search(link_hdr)
        next_url = m.group(1) if m else None
        next_params = None  # Link URL already contains query params

    return results


def _get_canvas_credentials(db: Session) -> tuple[str, str, Dict[str, Any]]:
    rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
    if not rec:
        raise PermissionError("Canvas LMS integration is not configured.")
    cfg = json.loads(rec.config_json or "{}")
    base_url = _normalize_base_url(cfg.get("base_url", ""))
    token = get_secret("integration_canvas_lms")
    if not base_url or not token:
        raise PermissionError("Canvas LMS is not authenticated. Configure URL and access token in Integrations.")
    return base_url, token.strip(), cfg


async def verify_canvas_connection(base_url: str, api_token: str) -> Dict[str, Any]:
    """Verify live Canvas LMS API connectivity and fetch authenticated user & active courses."""
    clean_url = _normalize_base_url(base_url)
    if not clean_url:
        raise ValueError("Canvas instance URL is required.")
    headers = {"Authorization": f"Bearer {api_token.strip()}"}
    async with httpx.AsyncClient(timeout=12.0) as client:
        user_resp = await client.get(f"{clean_url}/api/v1/users/self", headers=headers)
        if user_resp.status_code != 200:
            raise PermissionError(f"Canvas API authentication failed (HTTP {user_resp.status_code}).")
        user_data = user_resp.json()

        courses = await _canvas_get_paginated(
            client,
            f"{clean_url}/api/v1/courses",
            headers,
            params={"enrollment_state": "active", "per_page": 25},
            max_pages=2,
        )
        valid_courses = [
            {"id": c.get("id"), "name": c.get("name"), "course_code": c.get("course_code", "")}
            for c in courses
            if isinstance(c, dict) and c.get("name")
        ]
        return {
            "verified": True,
            "user_name": user_data.get("name") or user_data.get("short_name") or "Authenticated Student",
            "user_email": user_data.get("primary_email") or user_data.get("login_id") or "",
            "active_courses_count": len(valid_courses),
            "courses": valid_courses,
        }


async def fetch_canvas_courses(db: Session, include_grades: bool = True) -> List[Dict[str, Any]]:
    base_url, token, cfg = _get_canvas_credentials(db)
    headers = {"Authorization": f"Bearer {token}"}
    params: Dict[str, Any] = {"enrollment_state": "active", "per_page": 30}
    if include_grades:
        params["include[]"] = ["total_scores", "term"]

    async with httpx.AsyncClient(timeout=15.0) as client:
        raw_courses = await _canvas_get_paginated(client, f"{base_url}/api/v1/courses", headers, params=params)

    selected_ids = set(cfg.get("selected_course_ids") or [])
    courses = []
    for c in raw_courses:
        if not isinstance(c, dict) or not c.get("id") or not c.get("name"):
            continue
        cid = int(c["id"])
        if selected_ids and cid not in selected_ids:
            continue
        enrollments = c.get("enrollments") or []
        grade_info = None
        for enr in enrollments:
            if isinstance(enr, dict) and enr.get("type") == "student":
                score = enr.get("computed_current_score")
                letter = enr.get("computed_current_grade")
                if score is not None or letter is not None:
                    grade_info = {"current_score": score, "current_grade": letter}
                break
        courses.append(
            {
                "id": cid,
                "name": c.get("name"),
                "course_code": c.get("course_code", ""),
                "term": (c.get("term") or {}).get("name"),
                "grade": grade_info,  # None if unavailable; never displays missing grade as failing
            }
        )
    return courses


async def fetch_canvas_assignments(
    db: Session,
    course_id: Optional[int] = None,
    bucket: Optional[str] = None,
) -> List[Dict[str, Any]]:
    base_url, token, _ = _get_canvas_credentials(db)
    headers = {"Authorization": f"Bearer {token}"}
    courses = await fetch_canvas_courses(db, include_grades=False)
    if course_id is not None:
        courses = [c for c in courses if c["id"] == int(course_id)]

    all_assignments: List[Dict[str, Any]] = []
    now_utc = datetime.now(timezone.utc)

    async with httpx.AsyncClient(timeout=18.0) as client:
        for course in courses:
            cid = course["id"]
            params: Dict[str, Any] = {"per_page": 40, "include[]": "submission", "order_by": "due_at"}
            if bucket in ("upcoming", "overdue", "unsubmitted", "past", "future"):
                params["bucket"] = bucket
            raw_list = await _canvas_get_paginated(
                client, f"{base_url}/api/v1/courses/{cid}/assignments", headers, params=params, max_pages=3
            )
            for a in raw_list:
                if not isinstance(a, dict) or not a.get("id"):
                    continue
                due_raw = a.get("due_at")
                due_detroit = _to_detroit_iso(due_raw)
                sub = a.get("submission") or {}
                workflow_state = sub.get("workflow_state") if isinstance(sub, dict) else None
                submitted = workflow_state in ("submitted", "graded", "pending_review")

                is_overdue = False
                if due_raw and not submitted:
                    try:
                        due_dt = datetime.fromisoformat(due_raw.replace("Z", "+00:00"))
                        is_overdue = due_dt < now_utc
                    except Exception:
                        pass

                all_assignments.append(
                    {
                        "id": a.get("id"),
                        "course_id": cid,
                        "course_name": course["name"],
                        "course_code": course["course_code"],
                        "name": a.get("name", "Untitled Assignment"),
                        "description": _strip_html(a.get("description"))[:600],
                        "due_at_utc": due_raw,
                        "due_at": due_detroit,
                        "points_possible": a.get("points_possible"),
                        "html_url": a.get("html_url"),
                        "submission_status": workflow_state or "unavailable",
                        "submitted": submitted,
                        "overdue": is_overdue,
                        "score": sub.get("score") if isinstance(sub, dict) else None,
                    }
                )

    all_assignments.sort(key=lambda x: x["due_at_utc"] or "9999-12-31T23:59:59Z")
    return all_assignments


async def fetch_canvas_announcements(db: Session, days_back: int = 14) -> List[Dict[str, Any]]:
    base_url, token, _ = _get_canvas_credentials(db)
    headers = {"Authorization": f"Bearer {token}"}
    courses = await fetch_canvas_courses(db, include_grades=False)
    if not courses:
        return []

    course_map = {f"course_{c['id']}": c["name"] for c in courses}
    context_codes = list(course_map.keys())[:15]
    start_dt = (datetime.now(timezone.utc) - timedelta(days=days_back)).isoformat()
    end_dt = datetime.now(timezone.utc).isoformat()

    async with httpx.AsyncClient(timeout=15.0) as client:
        raw_ann = await _canvas_get_paginated(
            client,
            f"{base_url}/api/v1/announcements",
            headers,
            params={
                "context_codes[]": context_codes,
                "start_date": start_dt,
                "end_date": end_dt,
                "per_page": 25,
            },
            max_pages=2,
        )

    announcements = []
    for item in raw_ann:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        ctx = item.get("context_code", "")
        announcements.append(
            {
                "id": item.get("id"),
                "course_name": course_map.get(ctx, ctx),
                "title": item.get("title", "Announcement"),
                "message": _strip_html(item.get("message"))[:700],
                "posted_at": _to_detroit_iso(item.get("posted_at")),
                "html_url": item.get("html_url"),
            }
        )
    return announcements


async def fetch_canvas_calendar_events(db: Session, days_ahead: int = 14) -> List[Dict[str, Any]]:
    base_url, token, _ = _get_canvas_credentials(db)
    headers = {"Authorization": f"Bearer {token}"}
    courses = await fetch_canvas_courses(db, include_grades=False)
    if not courses:
        return []
    context_codes = [f"course_{c['id']}" for c in courses][:15]
    start_dt = datetime.now(timezone.utc).isoformat()
    end_dt = (datetime.now(timezone.utc) + timedelta(days=days_ahead)).isoformat()

    async with httpx.AsyncClient(timeout=15.0) as client:
        raw_events = await _canvas_get_paginated(
            client,
            f"{base_url}/api/v1/calendar_events",
            headers,
            params={
                "context_codes[]": context_codes,
                "start_date": start_dt,
                "end_date": end_dt,
                "per_page": 30,
            },
            max_pages=2,
        )

    return [
        {
            "id": ev.get("id"),
            "title": ev.get("title", "Course Event"),
            "start_at": _to_detroit_iso(ev.get("start_at")),
            "end_at": _to_detroit_iso(ev.get("end_at")),
            "context_name": ev.get("context_name", ""),
            "description": _strip_html(ev.get("description"))[:300],
        }
        for ev in raw_events
        if isinstance(ev, dict)
    ]


async def sync_canvas_and_diff(db: Session, notify_changes: bool = True) -> Dict[str, Any]:
    """Fetch live Canvas state, compare deterministically against prior snapshot, and emit notifications only for changes."""
    courses = await fetch_canvas_courses(db, include_grades=True)
    assignments = await fetch_canvas_assignments(db)
    announcements = await fetch_canvas_announcements(db)

    now_utc = utc_now()
    now_iso = now_utc.astimezone(ZoneInfo(settings.timezone)).isoformat()
    week_ahead = datetime.now(timezone.utc) + timedelta(days=7)

    upcoming: List[Dict[str, Any]] = []
    overdue: List[Dict[str, Any]] = []
    for a in assignments:
        if a["overdue"]:
            overdue.append(a)
        elif a["due_at_utc"]:
            try:
                due_dt = datetime.fromisoformat(a["due_at_utc"].replace("Z", "+00:00"))
                if datetime.now(timezone.utc) <= due_dt <= week_ahead:
                    upcoming.append(a)
            except Exception:
                pass

    snap_id = "canvas_lms:academic_overview"
    prev_snap = db.query(IntegrationSnapshot).filter(IntegrationSnapshot.id == snap_id).first()
    prev_payload = json.loads(prev_snap.payload_json) if prev_snap else {}
    prev_assignments = {str(a["id"]): a for a in prev_payload.get("assignments", []) if "id" in a}
    prev_ann_ids = {str(an["id"]) for an in prev_payload.get("announcements", []) if "id" in an}

    new_assignments: List[Dict[str, Any]] = []
    changed_deadlines: List[Dict[str, Any]] = []
    new_announcements: List[Dict[str, Any]] = []

    if prev_payload:
        for a in assignments:
            aid = str(a["id"])
            if aid not in prev_assignments:
                new_assignments.append(a)
            else:
                old_due = prev_assignments[aid].get("due_at_utc")
                if old_due != a.get("due_at_utc"):
                    changed_deadlines.append(
                        {
                            "id": a["id"],
                            "name": a["name"],
                            "course_name": a["course_name"],
                            "old_due_at": _to_detroit_iso(old_due),
                            "new_due_at": a.get("due_at"),
                        }
                    )
        for an in announcements:
            if str(an["id"]) not in prev_ann_ids:
                new_announcements.append(an)

    overview = {
        "retrieved_at": now_iso,
        "courses": courses,
        "assignments": assignments,
        "upcoming_assignments": upcoming,
        "overdue_assignments": overdue,
        "announcements": announcements,
        "changes": {
            "new_assignments": new_assignments,
            "changed_deadlines": changed_deadlines,
            "new_announcements": new_announcements,
        },
    }

    if not prev_snap:
        prev_snap = IntegrationSnapshot(
            id=snap_id,
            integration_id="canvas_lms",
            snapshot_type="academic_overview",
            payload_json=json.dumps(overview),
        )
        db.add(prev_snap)
    else:
        prev_snap.payload_json = json.dumps(overview)
        prev_snap.updated_at = now_utc

    rec = db.query(IntegrationConfig).filter(IntegrationConfig.id == "canvas_lms").first()
    if rec:
        rec.status = "connected"
        rec.enabled = True
        rec.last_synced_at = now_utc
        rec.last_verified_at = now_utc
        rec.last_error = None
    db.commit()

    if notify_changes and prev_payload:
        if new_assignments:
            create_notification(
                category="integration",
                title=f"Canvas: {len(new_assignments)} New Assignment(s)",
                message=", ".join(f"{a['course_code'] or a['course_name']}: {a['name']}" for a in new_assignments[:3]),
                severity="info",
                dedupe_key=f"canvas_new_assign_{len(new_assignments)}_{new_assignments[0]['id']}",
                source_type="canvas_lms",
                db=db,
            )
        if changed_deadlines:
            create_notification(
                category="integration",
                title=f"Canvas: {len(changed_deadlines)} Deadline Change(s)",
                message=", ".join(f"{d['name']} -> {d['new_due_at']}" for d in changed_deadlines[:2]),
                severity="warning",
                dedupe_key=f"canvas_due_chg_{changed_deadlines[0]['id']}_{changed_deadlines[0]['new_due_at']}",
                source_type="canvas_lms",
                db=db,
            )
        if new_announcements:
            create_notification(
                category="integration",
                title=f"Canvas: {len(new_announcements)} New Announcement(s)",
                message=", ".join(f"{an['course_name']}: {an['title']}" for an in new_announcements[:2]),
                severity="info",
                dedupe_key=f"canvas_new_ann_{new_announcements[0]['id']}",
                source_type="canvas_lms",
                db=db,
            )

    return overview
