"""Leveling Engine (MEE6-like curve, cooldowns, voice XP, role rewards, Pillow rank cards).
Does NOT require the Message Content intent."""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from PIL import Image, ImageDraw


def xp_for_level(level: int) -> int:
    """MEE6-style XP needed to advance from `level` to `level + 1`."""
    lvl = max(0, int(level))
    return 5 * (lvl * lvl) + 50 * lvl + 100


def level_from_total_xp(total_xp: int) -> Tuple[int, int, int]:
    """Return (level, xp_into_level, xp_needed_for_next) from total accumulated XP."""
    rem = max(0, int(total_xp))
    lvl = 0
    while True:
        needed = xp_for_level(lvl)
        if rem < needed:
            return lvl, rem, needed
        rem -= needed
        lvl += 1


@dataclass
class XpAwardResult:
    awarded: bool
    xp_gained: int = 0
    total_xp: int = 0
    level: int = 0
    leveled_up: bool = False
    reward_role_id: Optional[str] = None


class LevelingEngine:
    REQUIRED_INTENTS: tuple[str, ...] = ()  # Explicitly does NOT require message_content

    def __init__(self, cooldown_seconds: float = 60.0) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._xp: Dict[Tuple[str, str], int] = {}
        self._last_award: Dict[Tuple[str, str], float] = {}
        self.role_rewards: Dict[Tuple[str, int], str] = {}

    def award_message_xp(
        self,
        *,
        guild_id: str,
        user_id: str,
        base_xp: int = 20,
        multiplier: float = 1.0,
        now_monotonic: float = 0.0,
    ) -> XpAwardResult:
        key = (guild_id, user_id)
        last_ts = self._last_award.get(key, -1e9)
        if (now_monotonic - last_ts) < self.cooldown_seconds:
            cur = self._xp.get(key, 0)
            lvl, _, _ = level_from_total_xp(cur)
            return XpAwardResult(awarded=False, total_xp=cur, level=lvl)

        self._last_award[key] = now_monotonic
        gained = max(1, int(round(base_xp * max(0.1, multiplier))))
        prev_total = self._xp.get(key, 0)
        prev_lvl, _, _ = level_from_total_xp(prev_total)
        new_total = prev_total + gained
        self._xp[key] = new_total
        new_lvl, _, _ = level_from_total_xp(new_total)
        leveled = new_lvl > prev_lvl
        reward = self.role_rewards.get((guild_id, new_lvl)) if leveled else None
        return XpAwardResult(
            awarded=True,
            xp_gained=gained,
            total_xp=new_total,
            level=new_lvl,
            leveled_up=leveled,
            reward_role_id=reward,
        )

    def award_voice_xp(
        self,
        *,
        guild_id: str,
        user_id: str,
        is_muted: bool,
        is_deafened: bool,
        non_bot_members_in_channel: int,
        minutes: int = 1,
    ) -> XpAwardResult:
        """Award voice XP only when user is not muted, not deafened, and not alone."""
        if is_muted or is_deafened or non_bot_members_in_channel < 2:
            cur = self._xp.get((guild_id, user_id), 0)
            lvl, _, _ = level_from_total_xp(cur)
            return XpAwardResult(awarded=False, total_xp=cur, level=lvl)
        key = (guild_id, user_id)
        gained = max(1, int(minutes) * 10)
        prev_total = self._xp.get(key, 0)
        prev_lvl, _, _ = level_from_total_xp(prev_total)
        new_total = prev_total + gained
        self._xp[key] = new_total
        new_lvl, _, _ = level_from_total_xp(new_total)
        return XpAwardResult(
            awarded=True,
            xp_gained=gained,
            total_xp=new_total,
            level=new_lvl,
            leveled_up=new_lvl > prev_lvl,
        )


def render_rank_card_png(username: str, total_xp: int, rank: int = 1) -> bytes:
    """Render a clean 760x200 rank card PNG with Pillow (run off the event loop)."""
    lvl, cur, needed = level_from_total_xp(total_xp)
    pct = min(1.0, cur / float(max(1, needed)))
    img = Image.new("RGB", (760, 200), color=(15, 23, 42))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(10, 10), (750, 190)], outline=(56, 189, 248), width=2)
    draw.text((36, 36), f"#{rank}  {username[:28]}", fill=(241, 245, 249))
    draw.text((36, 76), f"Level {lvl}  —  {cur} / {needed} XP", fill=(148, 163, 184))
    # Progress bar
    draw.rectangle([(36, 128), (724, 156)], fill=(30, 41, 59))
    fill_w = 36 + int((724 - 36) * pct)
    draw.rectangle([(36, 128), (fill_w, 156)], fill=(56, 189, 248))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
