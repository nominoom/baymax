"""Role & user permission model (owner > admin > moderator > helper > user) + hierarchy guards."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

LEVEL_RANK = {
    "user": 0,
    "helper": 1,
    "moderator": 2,
    "admin": 3,
    "owner": 4,
}


def resolve_member_level(member: Any, guild_settings: Optional[Dict[str, Any]] = None) -> str:
    """Resolve a Discord member's Baymax permission level from guild ownership, Discord perms, and role mapping."""
    cfg = guild_settings or {}
    guild = getattr(member, "guild", None)
    if guild is not None and getattr(guild, "owner_id", None) == getattr(member, "id", None):
        return "owner"

    perms = getattr(member, "guild_permissions", None)
    if perms is not None and getattr(perms, "administrator", False):
        return "admin"

    role_ids = {str(getattr(r, "id", "")) for r in (getattr(member, "roles", None) or [])}
    uid = str(getattr(member, "id", ""))

    for lvl in ("owner", "admin", "moderator", "helper"):
        if uid in [str(x) for x in (cfg.get(f"{lvl}_user_ids") or [])]:
            return lvl
        if role_ids & {str(x) for x in (cfg.get(f"{lvl}_role_ids") or [])}:
            return lvl

    if perms is not None and (
        getattr(perms, "ban_members", False)
        or getattr(perms, "kick_members", False)
        or getattr(perms, "moderate_members", False)
    ):
        return "moderator"
    return "user"


def has_min_level(member: Any, required_level: str, guild_settings: Optional[Dict[str, Any]] = None) -> bool:
    actual = resolve_member_level(member, guild_settings)
    return LEVEL_RANK.get(actual, 0) >= LEVEL_RANK.get(required_level, 0)


def check_hierarchy_and_permissions(
    actor: Any,
    target: Any,
    bot_member: Any,
    required_bot_perm: Optional[str] = None,
) -> Tuple[bool, str]:
    """Validate actor -> target and bot -> target role hierarchy and required bot permissions."""
    if getattr(actor, "id", None) == getattr(target, "id", None):
        return False, "You cannot perform a moderation action on yourself."

    guild = getattr(target, "guild", None)
    if guild is not None and getattr(guild, "owner_id", None) == getattr(target, "id", None):
        return False, "Cannot moderate the server owner."

    actor_top = getattr(getattr(actor, "top_role", None), "position", 0)
    target_top = getattr(getattr(target, "top_role", None), "position", 0)
    bot_top = getattr(getattr(bot_member, "top_role", None), "position", 0)

    is_guild_owner = guild is not None and getattr(guild, "owner_id", None) == getattr(actor, "id", None)
    if not is_guild_owner and actor_top <= target_top:
        return False, "Role hierarchy check failed: your highest role must be above the target's highest role."

    if bot_top <= target_top:
        return False, "Bot role hierarchy check failed: move Baymax's role above the target's highest role."

    if required_bot_perm:
        bperms = getattr(bot_member, "guild_permissions", None)
        if bperms is None or not getattr(bperms, required_bot_perm, False):
            return False, f"Missing bot permission: `{required_bot_perm}`. Grant it in Server Settings -> Roles."

    return True, "ok"
