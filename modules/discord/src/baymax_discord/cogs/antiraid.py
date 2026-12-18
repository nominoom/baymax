"""Anti-Raid, Verification Gate, and Opt-In Anti-Nuke Protection Engines."""
from __future__ import annotations

import collections
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple


@dataclass
class RaidAlert:
    guild_id: str
    reason: str
    recent_join_count: int
    raid_mode_active: bool


class AntiRaidEngine:
    """Detects join-rate spikes, brand-new account waves, and similar-username raids."""

    REQUIRED_INTENTS: tuple[str, ...] = ("members",)

    def __init__(
        self,
        join_threshold: int = 8,
        join_window_seconds: float = 15.0,
        min_account_age_days: int = 3,
    ) -> None:
        self.join_threshold = join_threshold
        self.join_window_seconds = join_window_seconds
        self.min_account_age_days = min_account_age_days
        self._joins: Dict[str, Deque[Tuple[float, str, str, float]]] = {}
        self.raid_mode: Dict[str, bool] = {}

    def record_join(
        self,
        *,
        guild_id: str,
        user_id: str,
        username: str,
        account_age_days: float,
        now_monotonic: float,
    ) -> Optional[RaidAlert]:
        dq = self._joins.setdefault(guild_id, collections.deque(maxlen=60))
        dq.append((now_monotonic, user_id, username.lower(), account_age_days))

        recent = [j for j in dq if (now_monotonic - j[0]) <= self.join_window_seconds]
        if len(recent) >= self.join_threshold:
            self.raid_mode[guild_id] = True
            return RaidAlert(
                guild_id=guild_id,
                reason=f"Join spike detected ({len(recent)} joins in {self.join_window_seconds}s)",
                recent_join_count=len(recent),
                raid_mode_active=True,
            )

        # Similar-username prefix raid (e.g. 5+ accounts starting with same 5-char prefix)
        prefixes = collections.Counter(j[2][:5] for j in recent if len(j[2]) >= 5)
        if prefixes and prefixes.most_common(1)[0][1] >= 5:
            pref, cnt = prefixes.most_common(1)[0]
            self.raid_mode[guild_id] = True
            return RaidAlert(
                guild_id=guild_id,
                reason=f"Similar-username raid detected ({cnt} accounts starting with '{pref}')",
                recent_join_count=len(recent),
                raid_mode_active=True,
            )

        # Fresh account wave
        fresh = [j for j in recent if j[3] < self.min_account_age_days]
        if len(fresh) >= max(4, self.join_threshold // 2):
            self.raid_mode[guild_id] = True
            return RaidAlert(
                guild_id=guild_id,
                reason=f"New-account wave detected ({len(fresh)} accounts < {self.min_account_age_days}d old)",
                recent_join_count=len(recent),
                raid_mode_active=True,
            )
        return None

    def end_raid(self, guild_id: str) -> bool:
        was_active = bool(self.raid_mode.get(guild_id, False))
        self.raid_mode[guild_id] = False
        return was_active


class AntiNukeEngine:
    """Opt-in anti-nuke guard: rate-limits destructive actions by non-owners (default OFF)."""

    def __init__(self, destructive_limit: int = 3, window_seconds: float = 30.0) -> None:
        self.enabled_guilds: Dict[str, bool] = {}
        self.destructive_limit = destructive_limit
        self.window_seconds = window_seconds
        self._actions: Dict[Tuple[str, str], Deque[Tuple[float, str]]] = {}

    def record_destructive_action(
        self,
        *,
        guild_id: str,
        actor_id: str,
        owner_id: str,
        action_kind: str,  # channel_delete | role_delete | mass_ban | webhook_create
        now_monotonic: float,
    ) -> Optional[Dict[str, str]]:
        if not self.enabled_guilds.get(guild_id, False):
            return None
        if str(actor_id) == str(owner_id):
            return None
        key = (guild_id, str(actor_id))
        dq = self._actions.setdefault(key, collections.deque(maxlen=20))
        dq.append((now_monotonic, action_kind))
        recent = [x for x in dq if (now_monotonic - x[0]) <= self.window_seconds]
        if len(recent) >= self.destructive_limit:
            return {
                "guild_id": guild_id,
                "actor_id": str(actor_id),
                "action": "strip_dangerous_permissions",
                "reason": f"Anti-nuke triggered: {len(recent)} destructive actions ({action_kind}) in {self.window_seconds}s",
            }
        return None
