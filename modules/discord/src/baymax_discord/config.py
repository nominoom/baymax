"""Typed configuration for the standalone & Baymax-hosted Discord module."""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import List, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

MODULE_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = MODULE_ROOT / "module.json"
DEFAULT_DB_PATH = MODULE_ROOT.parents[1] / "data" / "discord" / "discord.db"


class DiscordModuleConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(MODULE_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Runtime mode: auto-detected as "baymax" when baymax_host_url + baymax_module_token are provided
    baymax_host_url: str = Field(default="", alias="BAYMAX_HOST_URL")
    baymax_module_token: str = Field(default="", alias="BAYMAX_MODULE_TOKEN")

    # Discord secrets (resolved via SecretStore; env vars supported for standalone or Baymax child injection)
    discord_bot_token: str = Field(default="", alias="DISCORD_BOT_TOKEN")
    discord_client_id: str = Field(default="", alias="DISCORD_CLIENT_ID")
    discord_client_secret: str = Field(default="", alias="DISCORD_CLIENT_SECRET")
    discord_redirect_uri: str = Field(
        default="http://127.0.0.1:8431/auth/callback", alias="DISCORD_REDIRECT_URI"
    )
    standalone_openai_api_key: str = Field(default="", alias="STANDALONE_OPENAI_API_KEY")

    # Loopback HTTP API & dashboard binding (outbound-only networking; never 0.0.0.0 by default)
    api_host: str = Field(default="127.0.0.1", alias="DISCORD_API_HOST")
    api_port: int = Field(default=8431, alias="DISCORD_API_PORT")

    # Database (SQLite WAL by default; Postgres-ready via DATABASE_URL)
    database_url: str = Field(default="", alias="DATABASE_URL")

    # Non-secret runtime toggles (mutable via GET/PUT /module/v1/config)
    enable_members_intent: bool = Field(default=False, alias="ENABLE_MEMBERS_INTENT")
    enable_message_content_intent: bool = Field(default=False, alias="ENABLE_MESSAGE_CONTENT_INTENT")
    use_sharding: bool = Field(default=False, alias="USE_SHARDING")
    message_cache_retention_days: int = Field(default=7, ge=1, le=30)
    owner_console_enabled: bool = Field(default=False)
    owner_discord_ids: List[str] = Field(default_factory=list)

    @property
    def is_baymax_mode(self) -> bool:
        return bool(self.baymax_host_url.strip() and self.baymax_module_token.strip())

    @property
    def resolved_database_url(self) -> str:
        if self.database_url.strip():
            return self.database_url.strip()
        DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite+aiosqlite:///{DEFAULT_DB_PATH.as_posix()}"

    def ensure_module_token(self) -> str:
        if not self.baymax_module_token.strip():
            self.baymax_module_token = secrets.token_urlsafe(32)
        return self.baymax_module_token

    def export_public_config(self) -> dict:
        """Return only non-secret configuration fields."""
        return {
            "mode": "baymax" if self.is_baymax_mode else "standalone",
            "api_host": self.api_host,
            "api_port": self.api_port,
            "enable_members_intent": self.enable_members_intent,
            "enable_message_content_intent": self.enable_message_content_intent,
            "use_sharding": self.use_sharding,
            "message_cache_retention_days": self.message_cache_retention_days,
            "owner_console_enabled": self.owner_console_enabled,
            "owner_discord_ids": list(self.owner_discord_ids),
        }

    def apply_public_config(self, updates: dict) -> dict:
        mutable = {
            "enable_members_intent",
            "enable_message_content_intent",
            "use_sharding",
            "message_cache_retention_days",
            "owner_console_enabled",
            "owner_discord_ids",
        }
        for k, v in updates.items():
            if k in mutable:
                setattr(self, k, v)
        return self.export_public_config()
