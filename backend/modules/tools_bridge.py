"""Generic Tools Bridge: dynamically maps Module API v1 tools into Baymax TOOL_REGISTRY."""
from __future__ import annotations

import uuid
from typing import Any, Dict, List

import httpx
from pydantic import BaseModel, ConfigDict

from backend.modules.manifest import ModuleManifest, ModuleToolSpec


class ExternalModuleToolInput(BaseModel):
    model_config = ConfigDict(extra="allow")


def sync_module_tools(
    manifest: ModuleManifest,
    base_url: str,
    module_token: str,
    active: bool,
) -> List[str]:
    """Register or unregister all tools declared by a module in Baymax's TOOL_REGISTRY.

    Security invariants:
    - Any tool with `side_effect_class == 'external_write'` is NEVER lower than `approval_required`.
    - `auth_requirement` is set to `module:<id>` so tools are only exported while the module is running/healthy.
    - Tools vanish immediately when `active=False` (stopped, disabled, or deleted).
    """
    from backend.agents.tools import register_external_tools, unregister_external_tools

    source_id = f"module:{manifest.id}"
    if not active:
        unregister_external_tools(source_id)
        return []

    specs: List[Dict[str, Any]] = []
    for t in manifest.tools:
        # Enforce: external_write is NEVER lower than approval_required
        perm = t.permission_level
        if t.side_effect_class == "external_write":
            perm = "approval_required"
        elif perm not in ("read_only", "approval_required", "managed"):
            perm = "approval_required"

        def _make_proxy_handler(tool_id_local: str, timeout_s: int):
            async def _proxy(params: Dict[str, Any], _db: Any = None) -> Dict[str, Any]:
                headers = {"Authorization": f"Bearer {module_token}"}
                payload = {"arguments": params or {}, "request_id": str(uuid.uuid4())}
                async with httpx.AsyncClient(timeout=float(timeout_s)) as client:
                    resp = await client.post(
                        f"{base_url.rstrip('/')}/module/v1/tools/{tool_id_local}/invoke",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code != 200:
                        raise RuntimeError(f"Module '{manifest.id}' tool call failed (HTTP {resp.status_code}).")
                    data = resp.json()
                if not data.get("ok"):
                    err = data.get("error") or {}
                    raise RuntimeError(str(err.get("message") or f"Module tool '{tool_id_local}' failed."))
                return data.get("result") or {}

            return _proxy

        specs.append(
            {
                "id": f"{manifest.id}.{t.id}",
                "name": t.name,
                "description": t.description,
                "permission_level": perm,
                "side_effect_class": t.side_effect_class,
                "timeout_seconds": t.timeout_seconds,
                "auth_requirement": source_id,
                "input_model": ExternalModuleToolInput,
                "parameters_schema": t.parameters,
                "handler": _make_proxy_handler(t.id, t.timeout_seconds),
            }
        )

    return register_external_tools(source_id, specs)
