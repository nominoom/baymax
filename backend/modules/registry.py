"""Module Registry: persists enabled/disabled state, settings, and per-module bearer tokens."""
from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.core.config import BASE_DIR, logger
from backend.db.database import AppSetting, SessionLocal, utc_now
from backend.modules.manifest import ModuleManifest, discover_manifests
from backend.security.credentials import get_secret, store_secret

MODULES_ROOT = Path(__file__).resolve().parents[2] / "modules"


def _setting_key(module_id: str, suffix: str) -> str:
    return f"module_{module_id}_{suffix}"


def get_or_create_module_token(module_id: str) -> str:
    """Return per-module bearer token stored in Windows Credential Manager (`module_<id>_token`)."""
    key = f"module_{module_id}_token"
    existing = get_secret(key)
    if existing and existing.strip():
        return existing.strip()
    token = secrets.token_urlsafe(32)
    store_secret(key, token)
    return token


class ModuleRegistry:
    """Generic registry of discovered plug-in modules under `<repo>/modules/*`."""

    def __init__(self, modules_dir: Optional[Path] = None) -> None:
        self.modules_dir = modules_dir or MODULES_ROOT
        self._manifests: Dict[str, tuple[Path, ModuleManifest]] = {}
        self.refresh()

    def refresh(self) -> Dict[str, tuple[Path, ModuleManifest]]:
        self._manifests = discover_manifests(self.modules_dir)
        return self._manifests

    def get_entry(self, module_id: str) -> Optional[tuple[Path, ModuleManifest]]:
        self.refresh()
        return self._manifests.get(module_id)

    def list_ids(self) -> List[str]:
        self.refresh()
        return list(self._manifests.keys())

    def is_enabled(self, module_id: str, db: Optional[Session] = None) -> bool:
        own = db is None
        db = db or SessionLocal()
        try:
            row = db.query(AppSetting).filter(AppSetting.key == _setting_key(module_id, "enabled")).first()
            if not row:
                return False
            return bool(json.loads(row.value_json))
        except Exception:
            return False
        finally:
            if own:
                db.close()

    def set_enabled(self, module_id: str, enabled: bool, db: Optional[Session] = None) -> None:
        own = db is None
        db = db or SessionLocal()
        try:
            k = _setting_key(module_id, "enabled")
            row = db.query(AppSetting).filter(AppSetting.key == k).first()
            if row:
                row.value_json = json.dumps(bool(enabled))
                row.updated_at = utc_now()
            else:
                db.add(AppSetting(key=k, value_json=json.dumps(bool(enabled)), category="modules"))
            db.commit()
        finally:
            if own:
                db.close()

    def get_saved_config(self, module_id: str, db: Optional[Session] = None) -> Dict[str, Any]:
        own = db is None
        db = db or SessionLocal()
        try:
            row = db.query(AppSetting).filter(AppSetting.key == _setting_key(module_id, "config")).first()
            if not row:
                return {}
            val = json.loads(row.value_json)
            return val if isinstance(val, dict) else {}
        except Exception:
            return {}
        finally:
            if own:
                db.close()

    def save_config(self, module_id: str, cfg: Dict[str, Any], db: Optional[Session] = None) -> Dict[str, Any]:
        own = db is None
        db = db or SessionLocal()
        try:
            k = _setting_key(module_id, "config")
            row = db.query(AppSetting).filter(AppSetting.key == k).first()
            if row:
                row.value_json = json.dumps(cfg)
                row.updated_at = utc_now()
            else:
                db.add(AppSetting(key=k, value_json=json.dumps(cfg), category="modules"))
            db.commit()
            return cfg
        finally:
            if own:
                db.close()


module_registry = ModuleRegistry()
