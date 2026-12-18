"""ActionExecutor: Single choke point for every Discord moderation, role, and channel mutation.

Enforces:
- Module pause / Emergency STOP check
- Role hierarchy & bot permission pre-checks
- Idempotency key deduplication
- Dry-run mode support
- Sequential per-guild case numbering
- Optional templated DM to target
- Structured HostBridge event emission
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Coroutine, Dict, Optional

from sqlalchemy import func, select

from baymax_discord.core.db import DatabaseManager
from baymax_discord.core.models.moderation import ModCase, PersistentTimer
from baymax_discord.core.permissions import check_hierarchy_and_permissions
from baymax_discord.ports import Clock, HostBridge, ModuleEvent

ACTION_REQUIRED_PERM = {
    "warn": None,
    "timeout": "moderate_members",
    "kick": "kick_members",
    "ban": "ban_members",
    "tempban": "ban_members",
    "softban": "ban_members",
    "unban": "ban_members",
}


@dataclass
class ActionResult:
    ok: bool
    case_number: Optional[int] = None
    action_type: str = ""
    dry_run: bool = False
    error: Optional[str] = None
    escalated_action: Optional[str] = None


class ActionExecutor:
    """Single audited execution choke point for moderation actions."""

    def __init__(
        self,
        db: DatabaseManager,
        host_bridge: HostBridge,
        clock: Clock,
        is_paused_fn: Callable[[], bool] = lambda: False,
    ) -> None:
        self.db = db
        self.host_bridge = host_bridge
        self.clock = clock
        self._is_paused_fn = is_paused_fn

    async def _next_case_number(self, sess, guild_id: str) -> int:
        res = await sess.execute(
            select(func.coalesce(func.max(ModCase.case_number), 0)).where(ModCase.guild_id == guild_id)
        )
        return int(res.scalar() or 0) + 1

    async def execute_mod_action(
        self,
        *,
        guild_id: str,
        action_type: str,
        actor: Any,
        target: Any,
        bot_member: Any,
        reason: str = "No reason provided",
        duration_seconds: Optional[int] = None,
        evidence: Optional[str] = None,
        dry_run: bool = False,
        idempotency_key: Optional[str] = None,
        dm_target: bool = True,
        warn_escalation_ladder: Optional[Dict[int, Dict[str, Any]]] = None,
    ) -> ActionResult:
        if self._is_paused_fn():
            return ActionResult(
                ok=False,
                action_type=action_type,
                error="Outbound Discord actions are paused (Baymax Emergency STOP).",
            )

        act = action_type.strip().lower()
        req_perm = ACTION_REQUIRED_PERM.get(act)
        if act != "unban":
            allowed, err = check_hierarchy_and_permissions(actor, target, bot_member, required_bot_perm=req_perm)
            if not allowed:
                return ActionResult(ok=False, action_type=act, error=err)

        # Idempotency check
        if idempotency_key:
            async with self.db.session() as sess:
                existing = await sess.execute(
                    select(ModCase).where(
                        ModCase.guild_id == str(guild_id),
                        ModCase.idempotency_key == idempotency_key,
                    )
                )
                found = existing.scalar_one_or_none()
                if found is not None:
                    return ActionResult(ok=True, case_number=found.case_number, action_type=act, dry_run=dry_run)

        if dry_run:
            return ActionResult(ok=True, case_number=None, action_type=act, dry_run=True)

        now = self.clock.now_utc()
        expires_at: Optional[datetime] = (
            now + timedelta(seconds=int(duration_seconds)) if duration_seconds and duration_seconds > 0 else None
        )

        # Optional templated DM (best effort, never blocks moderation if DMs closed)
        if dm_target and hasattr(target, "send") and act in ("warn", "timeout", "kick", "ban", "tempban"):
            try:
                await target.send(f"Moderation notice ({act}) in server {guild_id}: {reason}")
            except Exception:
                pass

        # Execute Discord API mutation
        if act == "timeout" and hasattr(target, "timeout"):
            await target.timeout(expires_at, reason=reason)
        elif act == "kick" and hasattr(target, "kick"):
            await target.kick(reason=reason)
        elif act in ("ban", "tempban") and hasattr(target, "ban"):
            await target.ban(reason=reason)
        elif act == "softban" and hasattr(target, "ban"):
            await target.ban(reason=f"Softban: {reason}", delete_message_days=1)
            guild = getattr(target, "guild", None)
            if guild and hasattr(guild, "unban"):
                await guild.unban(target, reason="Softban unban")
        elif act == "unban":
            guild = getattr(actor, "guild", None)
            if guild and hasattr(guild, "unban"):
                await guild.unban(target, reason=reason)

        # Persist case + optional persistent timer for tempban
        async with self.db.session() as sess:
            case_num = await self._next_case_number(sess, str(guild_id))
            rec = ModCase(
                guild_id=str(guild_id),
                case_number=case_num,
                action_type=act,
                target_user_id=str(getattr(target, "id", "")),
                moderator_id=str(getattr(actor, "id", "")),
                reason=reason,
                evidence=evidence,
                active=True,
                expires_at=expires_at,
                idempotency_key=idempotency_key,
                created_at=now,
                updated_at=now,
            )
            sess.add(rec)
            if act == "tempban" and expires_at is not None:
                sess.add(
                    PersistentTimer(
                        guild_id=str(guild_id),
                        timer_type="tempban",
                        due_at=expires_at,
                        payload_json=json.dumps({"user_id": str(getattr(target, "id", "")), "case_number": case_num}),
                        completed=False,
                        created_at=now,
                    )
                )
            await sess.commit()

            # Check warn escalation ladder
            escalated: Optional[str] = None
            if act == "warn" and warn_escalation_ladder:
                cnt_res = await sess.execute(
                    select(func.count(ModCase.id)).where(
                        ModCase.guild_id == str(guild_id),
                        ModCase.target_user_id == str(getattr(target, "id", "")),
                        ModCase.action_type == "warn",
                        ModCase.active == True,
                    )
                )
                warn_count = int(cnt_res.scalar() or 0)
                step = warn_escalation_ladder.get(warn_count)
                if step:
                    esc_act = str(step.get("action") or "timeout")
                    esc_dur = step.get("duration_seconds")
                    esc_res = await self.execute_mod_action(
                        guild_id=guild_id,
                        action_type=esc_act,
                        actor=bot_member,
                        target=target,
                        bot_member=bot_member,
                        reason=f"Auto-escalation after {warn_count} warnings",
                        duration_seconds=esc_dur,
                        dm_target=False,
                    )
                    if esc_res.ok:
                        escalated = esc_act

        await self.host_bridge.publish_event(
            ModuleEvent(
                event_type="mod_action",
                severity="warning" if act in ("ban", "tempban", "kick") else "info",
                guild_id=str(guild_id),
                summary=f"Case #{case_num}: {act} on user {getattr(target, 'id', '')} — {reason[:120]}",
                data={"case_number": case_num, "action_type": act, "target_user_id": str(getattr(target, "id", ""))},
            )
        )
        return ActionResult(ok=True, case_number=case_num, action_type=act, escalated_action=escalated)
