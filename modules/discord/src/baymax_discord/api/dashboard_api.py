"""Dashboard API with Standalone OAuth2 / Embedded Baymax Auth & Strict Cross-Guild Authorization."""
from __future__ import annotations

import hmac
import json
import secrets
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from baymax_discord.api.module_api import ModuleRuntimeState
from baymax_discord.core.db import DatabaseManager
from baymax_discord.core.models.guild import CogToggle, GuildConfig
from baymax_discord.core.models.moderation import ModAppeal, ModCase


class DashboardSession:
    def __init__(self, user_id: str, allowed_guild_ids: List[str], is_owner: bool = False, csrf_token: str = "") -> None:
        self.user_id = user_id
        self.allowed_guild_ids = set(str(g) for g in allowed_guild_ids)
        self.is_owner = is_owner
        self.csrf_token = csrf_token


class GuildToggleUpdate(BaseModel):
    enabled: bool
    config: Optional[Dict[str, Any]] = None


def create_dashboard_router(
    runtime: ModuleRuntimeState,
    db: DatabaseManager,
    sessions_store: Optional[Dict[str, DashboardSession]] = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["dashboard"])
    sessions: Dict[str, DashboardSession] = sessions_store if sessions_store is not None else {}

    def _get_session(
        baymax_discord_session: Optional[str] = Cookie(default=None),
        x_baymax_embedded: Optional[str] = Header(default=None),
        x_baymax_module_token: Optional[str] = Header(default=None),
    ) -> DashboardSession:
        # 1. Embedded Baymax trusted-host mode (only via Baymax authenticated proxy)
        if x_baymax_embedded == "1" and x_baymax_module_token:
            if hmac.compare_digest(x_baymax_module_token.strip(), runtime.token):
                return DashboardSession(user_id="baymax_owner", allowed_guild_ids=["*"], is_owner=True)
            raise HTTPException(status_code=401, detail="Invalid host proxy token")

        # 2. Standalone Discord OAuth2 session cookie
        if not baymax_discord_session or baymax_discord_session not in sessions:
            raise HTTPException(status_code=401, detail="Not authenticated. Sign in with Discord OAuth2.")
        return sessions[baymax_discord_session]

    def _require_guild_access(guild_id: str, sess: DashboardSession) -> None:
        if sess.is_owner or "*" in sess.allowed_guild_ids:
            return
        if str(guild_id) not in sess.allowed_guild_ids:
            raise HTTPException(status_code=403, detail="Forbidden: you do not have Manage Server permission for this guild.")

    @router.get("/guilds")
    async def list_accessible_guilds(user: DashboardSession = Depends(_get_session)):
        async with db.session() as dbs:
            rows = (await dbs.execute(select(GuildConfig))).scalars().all()
        out = []
        for r in rows:
            if user.is_owner or "*" in user.allowed_guild_ids or r.guild_id in user.allowed_guild_ids:
                out.append({"guild_id": r.guild_id, "guild_name": r.guild_name, "plan_tier": r.plan_tier})
        return {"guilds": out}

    @router.get("/guilds/{guild_id}/cases")
    async def list_guild_cases(guild_id: str, user: DashboardSession = Depends(_get_session)):
        _require_guild_access(guild_id, user)
        async with db.session() as dbs:
            rows = (
                await dbs.execute(
                    select(ModCase).where(ModCase.guild_id == guild_id).order_by(ModCase.case_number.desc()).limit(100)
                )
            ).scalars().all()
        return {
            "guild_id": guild_id,
            "cases": [
                {
                    "case_number": c.case_number,
                    "action_type": c.action_type,
                    "target_user_id": c.target_user_id,
                    "moderator_id": c.moderator_id,
                    "reason": c.reason,
                    "active": c.active,
                    "created_at": c.created_at.isoformat() if c.created_at else None,
                }
                for c in rows
            ],
        }

    @router.put("/guilds/{guild_id}/toggles/{cog_name}")
    async def update_cog_toggle(
        guild_id: str,
        cog_name: str,
        body: GuildToggleUpdate,
        user: DashboardSession = Depends(_get_session),
    ):
        _require_guild_access(guild_id, user)
        async with db.session() as dbs:
            existing = (
                await dbs.execute(
                    select(CogToggle).where(CogToggle.guild_id == guild_id, CogToggle.cog_name == cog_name)
                )
            ).scalar_one_or_none()
            if existing:
                existing.enabled = bool(body.enabled)
                if body.config is not None:
                    existing.config_json = json.dumps(body.config)
            else:
                dbs.add(
                    CogToggle(
                        guild_id=guild_id,
                        cog_name=cog_name,
                        enabled=bool(body.enabled),
                        config_json=json.dumps(body.config or {}),
                    )
                )
            await dbs.commit()
        return {"guild_id": guild_id, "cog_name": cog_name, "enabled": bool(body.enabled)}

    @router.get("/guilds/{guild_id}/config/export")
    async def export_guild_config(guild_id: str, user: DashboardSession = Depends(_get_session)):
        _require_guild_access(guild_id, user)
        async with db.session() as dbs:
            g = await dbs.get(GuildConfig, guild_id)
            toggles = (await dbs.execute(select(CogToggle).where(CogToggle.guild_id == guild_id))).scalars().all()
        return {
            "guild_id": guild_id,
            "settings": json.loads(g.settings_json) if g else {},
            "toggles": {
                t.cog_name: {"enabled": t.enabled, "config": json.loads(t.config_json or "{}")}
                for t in toggles
            },
        }

    @router.post("/guilds/{guild_id}/config/import")
    async def import_guild_config(
        guild_id: str,
        payload: Dict[str, Any],
        user: DashboardSession = Depends(_get_session),
    ):
        _require_guild_access(guild_id, user)
        async with db.session() as dbs:
            g = await dbs.get(GuildConfig, guild_id)
            if not g:
                g = GuildConfig(guild_id=guild_id, guild_name=str(payload.get("guild_name") or ""))
                dbs.add(g)
            g.settings_json = json.dumps(payload.get("settings") or {})
            for cname, cdata in (payload.get("toggles") or {}).items():
                existing = (
                    await dbs.execute(
                        select(CogToggle).where(CogToggle.guild_id == guild_id, CogToggle.cog_name == cname)
                    )
                ).scalar_one_or_none()
                if existing:
                    existing.enabled = bool(cdata.get("enabled", True))
                    existing.config_json = json.dumps(cdata.get("config") or {})
                else:
                    dbs.add(
                        CogToggle(
                            guild_id=guild_id,
                            cog_name=cname,
                            enabled=bool(cdata.get("enabled", True)),
                            config_json=json.dumps(cdata.get("config") or {}),
                        )
                    )
            await dbs.commit()
        return {"imported": True, "guild_id": guild_id}

    return router
