"""Roles Engine: autoroles, button/select/reaction role modes (normal, unique, toggle, verify, limited_slots),
required/blocked roles, sticky roles, and hierarchy diagnostics (/roles doctor)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class RoleMenuConfig:
    menu_id: str
    guild_id: str
    mode: str = "normal"  # normal | unique | toggle | verify | limited_slots
    role_ids: List[str] = field(default_factory=list)
    required_role_ids: Set[str] = field(default_factory=set)
    blocked_role_ids: Set[str] = field(default_factory=set)
    max_slots_per_role: Optional[int] = None


@dataclass
class RoleChangeDecision:
    ok: bool
    add_roles: List[str] = field(default_factory=list)
    remove_roles: List[str] = field(default_factory=list)
    message: str = ""


class RoleMenuEngine:
    """Pure, deterministic role-assignment evaluator for reaction/button/select role menus & sticky roles."""

    def __init__(self) -> None:
        self._sticky: Dict[Tuple[str, str], List[str]] = {}
        self._slot_holders: Dict[Tuple[str, str], Set[str]] = {}

    def evaluate_selection(
        self,
        menu: RoleMenuConfig,
        *,
        user_id: str,
        selected_role_id: str,
        current_user_roles: Set[str],
    ) -> RoleChangeDecision:
        if selected_role_id not in menu.role_ids:
            return RoleChangeDecision(ok=False, message="That role is not part of this menu.")

        if menu.blocked_role_ids and (current_user_roles & menu.blocked_role_ids):
            return RoleChangeDecision(ok=False, message="You have a role that is blocked from using this menu.")

        if menu.required_role_ids and not (current_user_roles & menu.required_role_ids):
            return RoleChangeDecision(ok=False, message="You are missing a required role for this menu.")

        already_has = selected_role_id in current_user_roles

        if menu.mode == "verify":
            if already_has:
                return RoleChangeDecision(ok=True, message="Already verified.")
            return RoleChangeDecision(ok=True, add_roles=[selected_role_id], message="Role granted.")

        if menu.mode == "unique":
            if already_has:
                return RoleChangeDecision(ok=True, remove_roles=[selected_role_id], message="Role removed.")
            others_to_remove = [r for r in menu.role_ids if r != selected_role_id and r in current_user_roles]
            return RoleChangeDecision(
                ok=True,
                add_roles=[selected_role_id],
                remove_roles=others_to_remove,
                message="Unique role switched.",
            )

        if menu.mode == "limited_slots":
            holders = self._slot_holders.setdefault((menu.guild_id, selected_role_id), set())
            if already_has:
                holders.discard(user_id)
                return RoleChangeDecision(ok=True, remove_roles=[selected_role_id], message="Slot released.")
            if menu.max_slots_per_role is not None and len(holders) >= menu.max_slots_per_role:
                return RoleChangeDecision(ok=False, message="No slots remaining for this role.")
            holders.add(user_id)
            return RoleChangeDecision(ok=True, add_roles=[selected_role_id], message="Slot claimed.")

        # normal / toggle
        if already_has:
            return RoleChangeDecision(ok=True, remove_roles=[selected_role_id], message="Role removed.")
        return RoleChangeDecision(ok=True, add_roles=[selected_role_id], message="Role added.")

    def save_sticky_roles(self, guild_id: str, user_id: str, role_ids: List[str]) -> None:
        self._sticky[(guild_id, user_id)] = list(role_ids)

    def pop_sticky_roles(self, guild_id: str, user_id: str) -> List[str]:
        return self._sticky.pop((guild_id, user_id), [])

    @staticmethod
    def diagnose_hierarchy(bot_top_position: int, managed_roles: List[Tuple[str, str, int]]) -> List[str]:
        """Return actionable warnings for any configured role at or above the bot's highest role."""
        issues: List[str] = []
        for rid, rname, pos in managed_roles:
            if pos >= bot_top_position:
                issues.append(f"Role '{rname}' ({rid}) at position {pos} is above/equal to Baymax ({bot_top_position}).")
        return issues
