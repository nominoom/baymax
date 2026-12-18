"""Shared Discord UI helpers: Components V2 detection (ui.LayoutView) + classic Embed/View fallback."""
from __future__ import annotations

from typing import List, Optional, Tuple

import discord

COMPONENTS_V2_AVAILABLE: bool = hasattr(discord.ui, "LayoutView")
SAFE_ALLOWED_MENTIONS = discord.AllowedMentions.none()

THEME_COLORS = {
    "primary": 0x38BDF8,   # Baymax sky blue
    "success": 0x10B981,
    "warning": 0xF59E0B,
    "danger": 0xF43F5E,
    "neutral": 0x64748B,
}


def build_status_embed(
    title: str,
    description: str = "",
    *,
    tone: str = "primary",
    fields: Optional[List[Tuple[str, str, bool]]] = None,
    footer: Optional[str] = None,
) -> discord.Embed:
    """Build a consistent, clean Embed (used as fallback or alongside Components V2)."""
    embed = discord.Embed(
        title=title[:256],
        description=description[:4000] if description else None,
        color=THEME_COLORS.get(tone, THEME_COLORS["primary"]),
    )
    for name, val, inline in (fields or []):
        embed.add_field(name=name[:256], value=val[:1024], inline=inline)
    if footer:
        embed.set_footer(text=footer[:2048])
    return embed


def build_panel_view(
    title: str,
    lines: List[str],
    *,
    tone: str = "primary",
) -> Tuple[Optional[discord.Embed], Optional[discord.ui.View]]:
    """Return a Components V2 LayoutView when supported by discord.py, else classic Embed."""
    if COMPONENTS_V2_AVAILABLE and hasattr(discord.ui, "Container") and hasattr(discord.ui, "TextDisplay"):
        try:
            view = discord.ui.LayoutView(timeout=None)
            container = discord.ui.Container(accent_color=THEME_COLORS.get(tone, THEME_COLORS["primary"]))
            body = "\n".join([f"### {title}", *lines])
            container.add_item(discord.ui.TextDisplay(body[:3900]))
            view.add_item(container)
            return None, view
        except Exception:
            pass
    return build_status_embed(title, "\n".join(lines), tone=tone), None
