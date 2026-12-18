"""Utility cog — starts with /ping in Phase 0, expanded with reminders/embeds/tags in Phase 4."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from baymax_discord.core.ui import COMPONENTS_V2_AVAILABLE, SAFE_ALLOWED_MENTIONS, build_panel_view


class UtilityCog(commands.Cog):
    """Basic utility commands (/ping)."""

    REQUIRED_INTENTS: tuple[str, ...] = ()

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="ping", description="Check Baymax Discord bot latency and runtime mode.")
    async def ping(self, interaction: discord.Interaction) -> None:
        latency_ms = round((self.bot.latency or 0.0) * 1000.0, 1)
        runtime = getattr(self.bot, "runtime", None)
        mode = "baymax" if (runtime and runtime.config.is_baymax_mode) else "standalone"
        paused = bool(runtime and runtime.paused)
        lines = [
            f"Gateway latency: **{latency_ms} ms**",
            f"Mode: **{mode}** | Components V2: **{'yes' if COMPONENTS_V2_AVAILABLE else 'embed fallback'}**",
            f"Status: **{'paused (Emergency STOP)' if paused else 'ready'}**",
        ]
        embed, view = build_panel_view("Pong!", lines, tone="success" if not paused else "warning")
        kwargs = {"allowed_mentions": SAFE_ALLOWED_MENTIONS}
        if view is not None:
            kwargs["view"] = view
        elif embed is not None:
            kwargs["embed"] = embed
        await interaction.response.send_message(**kwargs)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UtilityCog(bot))
