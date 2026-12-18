"""Ticket System & Applications SQLAlchemy models."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from baymax_discord.core.db import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TicketRecord(Base):
    __tablename__ = "tickets"
    __table_args__ = (UniqueConstraint("guild_id", "ticket_number", name="uq_guild_ticket_num"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    ticket_number: Mapped[int] = mapped_column(Integer, nullable=False)
    ticket_type: Mapped[str] = mapped_column(String(64), default="support", nullable=False)
    opener_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    claimed_by_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    channel_id: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", index=True, nullable=False)  # open|closed|deleted
    priority: Mapped[str] = mapped_column(String(16), default="normal", nullable=False)  # low|normal|high|urgent
    tags_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    staff_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    close_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    transcript_html: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    first_response_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TicketFeedback(Base):
    __tablename__ = "ticket_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    ticket_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    staff_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)  # 1..5
    comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ApplicationSubmission(Base):
    __tablename__ = "application_submissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    form_name: Mapped[str] = mapped_column(String(64), nullable=False)
    applicant_id: Mapped[str] = mapped_column(String(32), nullable=False)
    answers_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)  # pending|accepted|denied
    reviewer_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    reviewer_comment: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
