"""Thread-safe in-memory cache for Baymax AppSetting rows with automatic write invalidation."""
from __future__ import annotations

import json
import threading
from typing import Any, Dict, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

from backend.db.database import AppSetting

_LOCK = threading.RLock()
_CACHE: Optional[Dict[str, Any]] = None


def _parse_val(raw: str) -> Any:
    try:
        return json.loads(raw)
    except Exception:
        return raw


def _load_all_from_db(db: Session) -> Dict[str, Any]:
    rows = db.query(AppSetting).all()
    return {r.key: _parse_val(r.value_json) for r in rows}


def get_all_cached_settings(db: Session) -> Dict[str, Any]:
    """Return a shallow copy of all AppSetting values from the in-memory cache."""
    global _CACHE
    with _LOCK:
        if _CACHE is None:
            _CACHE = _load_all_from_db(db)
        return dict(_CACHE)


def get_cached_setting(db: Session, key: str, default: Any = None) -> Any:
    """Return a single AppSetting value from the in-memory cache (populates on first miss)."""
    global _CACHE
    with _LOCK:
        if _CACHE is None:
            _CACHE = _load_all_from_db(db)
        return _CACHE.get(key, default)


def invalidate_settings_cache() -> None:
    """Clear the in-memory AppSetting cache so the next read reloads from SQLite."""
    global _CACHE
    with _LOCK:
        _CACHE = None


@event.listens_for(AppSetting, "after_insert")
@event.listens_for(AppSetting, "after_update")
@event.listens_for(AppSetting, "after_delete")
def _on_app_setting_mutated(_mapper, _connection, _target) -> None:
    invalidate_settings_cache()
