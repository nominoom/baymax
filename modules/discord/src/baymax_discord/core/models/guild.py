"""Core guild configuration and per-guild cog toggle models."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from baymax_discord.core.db import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class GuildConfig(Base):
    __tablename__ = "guild_configs"

    guild_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    guild_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    plan_tier: Mapped[str] = mapped_column(String(32), default="unlocked", nullable=False)
    locale: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    settings_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class CogToggle(Base):
    __tablename__ = "cog_toggles"
    __table_args__ = (UniqueConstraint("guild_id", "cog_name", name="uq_guild_cog"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    cog_name: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    config_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
