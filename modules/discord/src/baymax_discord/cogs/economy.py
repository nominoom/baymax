"""Virtual-only economy engine (daily/work cooldowns, shop, capped transfers — no real-money features)."""
from __future__ import annotations

from typing import Dict, Tuple


class VirtualEconomyEngine:
    def __init__(self, max_transfer_cap: int = 5000) -> None:
        self.max_transfer_cap = max_transfer_cap
        self._balances: Dict[Tuple[str, str], int] = {}
        self._daily_ts: Dict[Tuple[str, str], float] = {}

    def get_balance(self, guild_id: str, user_id: str) -> int:
        return self._balances.get((guild_id, user_id), 0)

    def claim_daily(self, guild_id: str, user_id: str, now_monotonic: float, reward: int = 250) -> Tuple[bool, int]:
        key = (guild_id, user_id)
        if (now_monotonic - self._daily_ts.get(key, -1e9)) < 86400.0:
            return False, self.get_balance(guild_id, user_id)
        self._daily_ts[key] = now_monotonic
        self._balances[key] = self.get_balance(guild_id, user_id) + reward
        return True, self._balances[key]

    def transfer(self, guild_id: str, from_user: str, to_user: str, amount: int) -> Tuple[bool, str]:
        if amount <= 0:
            return False, "Amount must be positive."
        if amount > self.max_transfer_cap:
            return False, f"Transfer exceeds cap ({self.max_transfer_cap})."
        if from_user == to_user:
            return False, "Cannot transfer to yourself."
        bal = self.get_balance(guild_id, from_user)
        if bal < amount:
            return False, "Insufficient virtual balance."
        self._balances[(guild_id, from_user)] = bal - amount
        self._balances[(guild_id, to_user)] = self.get_balance(guild_id, to_user) + amount
        return True, "Transfer complete."
