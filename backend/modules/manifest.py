"""Pydantic schema & discovery for Module API v1 manifests (`modules/*/module.json`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ModuleEntrypoint(BaseModel):
    module: str
    venv: str = ".venv"
    default_port: int = Field(default=8431, ge=1024, le=65535)
    health_path: str = "/module/v1/health"


class ModuleUISpec(BaseModel):
    entry: str = "/dashboard/"
    nav_label: str = "Module"


class ModuleToolSpec(BaseModel):
    id: str
    name: str
    description: str
    permission_level: str = "approval_required"  # read_only | approval_required
    side_effect_class: str = "none"              # none | external_write | local_ui
    timeout_seconds: int = Field(default=15, ge=2, le=120)
    parameters: Dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})


class ModuleManifest(BaseModel):
    id: str = Field(..., pattern=r"^[a-z0-9_-]{2,48}$")
    name: str
    version: str
    api_version: str = "1"
    description: str = ""
    icon: str = "box"
    entrypoint: ModuleEntrypoint
    capabilities: List[str] = Field(default_factory=list)
    ui: ModuleUISpec = Field(default_factory=ModuleUISpec)
    config_schema: Dict[str, Any] = Field(default_factory=dict)
    tools: List[ModuleToolSpec] = Field(default_factory=list)
    events: List[str] = Field(default_factory=list)


def discover_manifests(modules_dir: Path) -> Dict[str, tuple[Path, ModuleManifest]]:
    """Scan `<modules_dir>/*/module.json` and return valid manifests keyed by module ID."""
    found: Dict[str, tuple[Path, ModuleManifest]] = {}
    if not modules_dir.exists() or not modules_dir.is_dir():
        return found
    for child in sorted(modules_dir.iterdir()):
        if not child.is_dir():
            continue
        mpath = child / "module.json"
        if not mpath.is_file():
            continue
        try:
            raw = json.loads(mpath.read_text(encoding="utf-8"))
            manifest = ModuleManifest.model_validate(raw)
            found[manifest.id] = (child, manifest)
        except Exception:
            continue
    return found
