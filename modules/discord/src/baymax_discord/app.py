"""Main BaymaxDiscordBot application wiring ports/adapters, DB, cogs, and Module API v1 server."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

import discord
from discord.ext import commands
import uvicorn

from baymax_discord import __version__
from baymax_discord.adapters.baymax import BaymaxAIProvider, BaymaxEnvSecretStore, BaymaxHTTPBridge
from baymax_discord.adapters.standalone import (
    EnvKeyringSecretStore,
    NullHostBridge,
    StandaloneAIProvider,
    SystemClock,
)
from baymax_discord.api.module_api import ModuleRuntimeState, create_module_api_app
from baymax_discord.config import DiscordModuleConfig
from baymax_discord.core.db import DatabaseManager
from baymax_discord.core.logging import setup_logging
from baymax_discord.core.ui import SAFE_ALLOWED_MENTIONS
from baymax_discord.ports import AIProvider, Clock, HostBridge, SecretStore

logger = setup_logging()


def build_adapters(
    config: DiscordModuleConfig,
    runtime: ModuleRuntimeState,
) -> tuple[SecretStore, AIProvider, HostBridge, Clock]:
    clock: Clock = SystemClock()
    if config.is_baymax_mode:
        secrets_store: SecretStore = BaymaxEnvSecretStore(
            {"DISCORD_BOT_TOKEN": config.discord_bot_token} if config.discord_bot_token else None
        )
        ai: AIProvider = BaymaxAIProvider(
            host_url=config.baymax_host_url,
            module_token=config.baymax_module_token,
        )
        bridge: HostBridge = BaymaxHTTPBridge(
            host_url=config.baymax_host_url,
            module_token=config.baymax_module_token,
            event_sink=runtime.emit_event,
        )
    else:
        secrets_store = EnvKeyringSecretStore(
            {"DISCORD_BOT_TOKEN": config.discord_bot_token} if config.discord_bot_token else None
        )
        ai = StandaloneAIProvider(api_key=config.standalone_openai_api_key or secrets_store.get_secret("STANDALONE_OPENAI_API_KEY"))
        bridge = NullHostBridge(event_sink=runtime.emit_event)
    return secrets_store, ai, bridge, clock


def build_intents(config: DiscordModuleConfig) -> discord.Intents:
    intents = discord.Intents.default()
    intents.guilds = True
    intents.members = bool(config.enable_members_intent)
    intents.message_content = bool(config.enable_message_content_intent)
    return intents


class BaymaxDiscordBot(commands.Bot):
    def __init__(
        self,
        config: DiscordModuleConfig,
        runtime: ModuleRuntimeState,
        db: DatabaseManager,
        secrets_store: SecretStore,
        ai_provider: AIProvider,
        host_bridge: HostBridge,
        clock: Clock,
    ) -> None:
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=build_intents(config),
            allowed_mentions=SAFE_ALLOWED_MENTIONS,
        )
        self.config = config
        self.runtime = runtime
        self.db = db
        self.secrets = secrets_store
        self.ai_provider = ai_provider
        self.host_bridge = host_bridge
        self.clock = clock
        self.runtime.bot = self
        self._register_builtin_module_tools()

    def _register_builtin_module_tools(self) -> None:
        async def _list_guilds(_args: Dict[str, Any]) -> Dict[str, Any]:
            guilds = [
                {"id": str(g.id), "name": g.name, "member_count": g.member_count or 0}
                for g in self.guilds
            ]
            return {"guilds": guilds, "count": len(guilds)}

        async def _server_overview(args: Dict[str, Any]) -> Dict[str, Any]:
            gid = str(args.get("guild_id") or "")
            g = self.get_guild(int(gid)) if gid.isdigit() else None
            if g is None:
                raise ValueError(f"Guild '{gid}' not found or bot is not connected to it.")
            return {
                "guild_id": str(g.id),
                "name": g.name,
                "member_count": g.member_count or 0,
                "open_tickets": 0,
                "recent_mod_actions": 0,
                "raid_mode": False,
            }

        self.runtime.register_tool_handler("list_guilds", _list_guilds)
        self.runtime.register_tool_handler("server_overview", _server_overview)

    async def setup_hook(self) -> None:
        await self.load_extension("baymax_discord.cogs.utility")
        try:
            await self.tree.sync()
        except Exception as exc:
            logger.warning(f"Slash command sync skipped/failed: {exc}")

    async def on_ready(self) -> None:
        self.runtime.gateway_connected = True
        self.runtime.status = "ready"
        self.runtime.guild_count = len(self.guilds)
        self.runtime.latency_ms = round((self.latency or 0.0) * 1000.0, 1)
        logger.info(f"Baymax Discord bot ready as {self.user} across {len(self.guilds)} guild(s).")


async def run_module(config: Optional[DiscordModuleConfig] = None, api_only: bool = False) -> None:
    cfg = config or DiscordModuleConfig()
    runtime = ModuleRuntimeState(cfg)
    secrets_store, ai_provider, host_bridge, clock = build_adapters(cfg, runtime)

    db = DatabaseManager(cfg.resolved_database_url)
    await db.init_schema()
    bot = BaymaxDiscordBot(cfg, runtime, db, secrets_store, ai_provider, host_bridge, clock)
    api_app = create_module_api_app(runtime)

    uv_cfg = uvicorn.Config(
        api_app,
        host=cfg.api_host,
        port=cfg.api_port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(uv_cfg)
    api_task = asyncio.create_task(server.serve())

    token = secrets_store.get_secret("DISCORD_BOT_TOKEN")
    if api_only or not token:
        runtime.status = "degraded" if not token else "ready"
        if not token:
            runtime.warnings.append("DISCORD_BOT_TOKEN is not configured; running in API-only standby mode.")
        logger.info(
            f"Module API v1 listening on http://{cfg.api_host}:{cfg.api_port} "
            f"(mode={'baymax' if cfg.is_baymax_mode else 'standalone'}, status={runtime.status})."
        )
        try:
            await api_task
        finally:
            await db.close()
        return

    try:
        async with bot:
            await bot.start(token)
    finally:
        server.should_exit = True
        await asyncio.gather(api_task, return_exceptions=True)
        await db.close()
