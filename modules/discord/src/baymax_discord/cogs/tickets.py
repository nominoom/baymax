"""Ticket Lifecycle, Redacted Transcripts (HTML/MD/JSON), Feedback, Analytics & Applications Service."""
from __future__ import annotations

import csv
import html
import io
import json
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import func, select

from baymax_discord.core.db import DatabaseManager
from baymax_discord.core.logging import redact_secrets
from baymax_discord.core.models.tickets import ApplicationSubmission, TicketFeedback, TicketRecord
from baymax_discord.ports import Clock, HostBridge, ModuleEvent


def render_transcripts(
    ticket: TicketRecord,
    messages: List[Dict[str, str]],
) -> Dict[str, str]:
    """Generate self-contained HTML, Markdown, and JSON transcripts with secrets redacted."""
    clean_msgs = [
        {
            "author": str(m.get("author") or "User"),
            "timestamp": str(m.get("timestamp") or ""),
            "content": redact_secrets(str(m.get("content") or "")),
        }
        for m in messages
    ]

    md_lines = [f"# Ticket #{ticket.ticket_number} ({ticket.ticket_type})", ""]
    html_rows = []
    for m in clean_msgs:
        md_lines.append(f"**{m['author']}** ({m['timestamp']}): {m['content']}")
        html_rows.append(
            f"<div class='msg'><b>{html.escape(m['author'])}</b> "
            f"<small>{html.escape(m['timestamp'])}</small><p>{html.escape(m['content'])}</p></div>"
        )

    html_doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>Ticket #{ticket.ticket_number}</title>"
        "<style>body{font-family:sans-serif;background:#0b1120;color:#e2e8f0;padding:24px}"
        ".msg{border-bottom:1px solid #1e293b;padding:8px 0}</style></head><body>"
        f"<h2>Ticket #{ticket.ticket_number} — {html.escape(ticket.ticket_type)}</h2>"
        + "".join(html_rows)
        + "</body></html>"
    )
    return {
        "html": html_doc,
        "markdown": "\n".join(md_lines),
        "json": json.dumps({"ticket_number": ticket.ticket_number, "messages": clean_msgs}, indent=2),
    }


class TicketService:
    def __init__(self, db: DatabaseManager, host_bridge: HostBridge, clock: Clock) -> None:
        self.db = db
        self.host_bridge = host_bridge
        self.clock = clock
        self.blacklisted_users: Dict[str, Set[str]] = {}

    async def open_ticket(
        self,
        *,
        guild_id: str,
        opener_id: str,
        ticket_type: str = "support",
        max_open_per_user: int = 2,
        channel_id: str = "",
    ) -> TicketRecord:
        if opener_id in self.blacklisted_users.get(guild_id, set()):
            raise PermissionError("You are blacklisted from opening tickets in this server.")

        async with self.db.session() as sess:
            open_cnt = int(
                (
                    await sess.execute(
                        select(func.count(TicketRecord.id)).where(
                            TicketRecord.guild_id == guild_id,
                            TicketRecord.opener_id == opener_id,
                            TicketRecord.status == "open",
                        )
                    )
                ).scalar()
                or 0
            )
            if open_cnt >= max_open_per_user:
                raise ValueError(f"You already have {open_cnt} open ticket(s) (max {max_open_per_user}).")

            next_num = int(
                (
                    await sess.execute(
                        select(func.coalesce(func.max(TicketRecord.ticket_number), 0)).where(
                            TicketRecord.guild_id == guild_id
                        )
                    )
                ).scalar()
                or 0
            ) + 1
            rec = TicketRecord(
                guild_id=guild_id,
                ticket_number=next_num,
                ticket_type=ticket_type,
                opener_id=opener_id,
                channel_id=channel_id,
                status="open",
                created_at=self.clock.now_utc(),
            )
            sess.add(rec)
            await sess.commit()
            await sess.refresh(rec)

        await self.host_bridge.publish_event(
            ModuleEvent(
                event_type="ticket_opened",
                severity="info",
                guild_id=guild_id,
                summary=f"Ticket #{rec.ticket_number} ({ticket_type}) opened by {opener_id}",
            )
        )
        return rec

    async def claim_ticket(self, ticket_id: int, staff_id: str) -> TicketRecord:
        async with self.db.session() as sess:
            rec = await sess.get(TicketRecord, ticket_id)
            if not rec:
                raise ValueError("Ticket not found")
            rec.claimed_by_id = staff_id
            if rec.first_response_seconds is None and rec.created_at:
                from datetime import timezone as _tz

                created_dt = rec.created_at if rec.created_at.tzinfo else rec.created_at.replace(tzinfo=_tz.utc)
                rec.first_response_seconds = max(0, int((self.clock.now_utc() - created_dt).total_seconds()))
            await sess.commit()
            await sess.refresh(rec)
            return rec

    async def close_ticket(
        self,
        ticket_id: int,
        *,
        reason: str = "Resolved",
        messages: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        async with self.db.session() as sess:
            rec = await sess.get(TicketRecord, ticket_id)
            if not rec:
                raise ValueError("Ticket not found")
            transcripts = render_transcripts(rec, messages or [])
            rec.status = "closed"
            rec.close_reason = reason
            rec.transcript_html = transcripts["html"]
            rec.closed_at = self.clock.now_utc()
            await sess.commit()
            await sess.refresh(rec)

        await self.host_bridge.publish_event(
            ModuleEvent(
                event_type="ticket_closed",
                severity="info",
                guild_id=rec.guild_id,
                summary=f"Ticket #{rec.ticket_number} closed: {reason[:120]}",
            )
        )
        return {"ticket": rec, "transcripts": transcripts}

    async def submit_feedback(self, ticket_id: int, rating: int, comment: str = "") -> TicketFeedback:
        rating_clamped = max(1, min(5, int(rating)))
        async with self.db.session() as sess:
            rec = await sess.get(TicketRecord, ticket_id)
            if not rec:
                raise ValueError("Ticket not found")
            fb = TicketFeedback(
                guild_id=rec.guild_id,
                ticket_id=ticket_id,
                staff_id=rec.claimed_by_id,
                rating=rating_clamped,
                comment=comment[:500],
                created_at=self.clock.now_utc(),
            )
            sess.add(fb)
            await sess.commit()
            await sess.refresh(fb)
            return fb

    async def export_analytics_csv(self, guild_id: str) -> str:
        async with self.db.session() as sess:
            rows = (
                await sess.execute(select(TicketRecord).where(TicketRecord.guild_id == guild_id))
            ).scalars().all()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["ticket_number", "type", "status", "opener_id", "claimed_by", "first_response_s"])
        for r in rows:
            writer.writerow([r.ticket_number, r.ticket_type, r.status, r.opener_id, r.claimed_by_id or "", r.first_response_seconds or ""])
        return buf.getvalue()
