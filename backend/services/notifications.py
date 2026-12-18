"""Persistent notification center manager with deduplication and quiet-hours awareness."""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from backend.core.config import logger, settings
from backend.db.database import AppSetting, NotificationItem, SessionLocal, utc_now


def _get_bool_setting(db: Session, key: str, default: bool) -> bool:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row:
        return default
    try:
        return bool(json.loads(row.value_json))
    except Exception:
        return default


def _get_str_setting(db: Session, key: str, default: str) -> str:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row:
        return default
    try:
        return str(json.loads(row.value_json))
    except Exception:
        return default


def is_in_quiet_hours(db: Session) -> bool:
    if not _get_bool_setting(db, "notifications_quiet_hours_enabled", False):
        return False

    start_str = _get_str_setting(db, "notifications_quiet_start", "22:00")
    end_str = _get_str_setting(db, "notifications_quiet_end", "07:00")
    try:
        sh, sm = [int(x) for x in start_str.split(":")]
        eh, em = [int(x) for x in end_str.split(":")]
        now_local = datetime.now(ZoneInfo(settings.timezone))
        now_mins = now_local.hour * 60 + now_local.minute
        start_mins = sh * 60 + sm
        end_mins = eh * 60 + em
        if start_mins <= end_mins:
            return start_mins <= now_mins < end_mins
        return now_mins >= start_mins or now_mins < end_mins
    except Exception:
        return False


def create_notification(
    category: str,
    title: str,
    message: str = "",
    severity: str = "info",
    dedupe_key: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[str] = None,
    db: Optional[Session] = None,
) -> Optional[Dict[str, Any]]:
    """Create a persistent notification with 15-minute deduplication."""
    owns_session = False
    if db is None:
        db = SessionLocal()
        owns_session = True

    try:
        if not _get_bool_setting(db, "notifications_enabled", True):
            return None

        if dedupe_key:
            cutoff = utc_now() - timedelta(minutes=15)
            existing = (
                db.query(NotificationItem)
                .filter(
                    NotificationItem.dedupe_key == dedupe_key,
                    NotificationItem.dismissed == False,
                    NotificationItem.read == False,
                    NotificationItem.created_at >= cutoff,
                )
                .first()
            )
            if existing:
                return None

        item = NotificationItem(
            category=category,
            severity=severity,
            title=title[:255],
            message=message,
            dedupe_key=dedupe_key,
            source_type=source_type,
            source_id=source_id,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return serialize_notification(item)
    except Exception as exc:
        logger.warning(f"Failed to create notification: {exc}")
        return None
    finally:
        if owns_session:
            db.close()


def serialize_notification(n: NotificationItem) -> Dict[str, Any]:
    return {
        "id": n.id,
        "category": n.category,
        "severity": n.severity,
        "title": n.title,
        "message": n.message,
        "read": n.read,
        "dismissed": n.dismissed,
        "dedupe_key": n.dedupe_key,
        "source_type": n.source_type,
        "source_id": n.source_id,
        "created_at": n.created_at.isoformat() if n.created_at else None,
    }
