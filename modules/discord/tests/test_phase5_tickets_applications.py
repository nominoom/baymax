"""Phase 5 tests: End-to-end ticket flow (open, claim, close, redacted transcripts, feedback, CSV analytics)."""
from __future__ import annotations

from pathlib import Path

import pytest

from baymax_discord.adapters.standalone import NullHostBridge
from baymax_discord.cogs.tickets import TicketService
from baymax_discord.core.db import DatabaseManager
from fake_discord import FakeClock


@pytest.mark.asyncio
async def test_ticket_end_to_end_flow_and_redacted_transcripts(tmp_path: Path):
    db = DatabaseManager(f"sqlite+aiosqlite:///{(tmp_path / 'tickets.db').as_posix()}")
    await db.init_schema()
    clock = FakeClock()
    bridge = NullHostBridge()
    svc = TicketService(db, bridge, clock)

    # Open ticket #1
    t1 = await svc.open_ticket(guild_id="g1", opener_id="u1", ticket_type="billing", max_open_per_user=1)
    assert t1.ticket_number == 1 and t1.status == "open"

    # Duplicate / max-open guard blocks second open ticket
    with pytest.raises(ValueError, match="already have 1 open"):
        await svc.open_ticket(guild_id="g1", opener_id="u1", ticket_type="support", max_open_per_user=1)

    # Blacklist guard
    svc.blacklisted_users["g1"] = {"bad_u"}
    with pytest.raises(PermissionError, match="blacklisted"):
        await svc.open_ticket(guild_id="g1", opener_id="bad_u")

    # Claim after 45s -> tracks first_response_seconds
    clock.advance(45)
    claimed = await svc.claim_ticket(t1.id, staff_id="staff_1")
    assert claimed.claimed_by_id == "staff_1" and claimed.first_response_seconds == 45

    # Close with message containing a leaked secret -> redacted in HTML/MD/JSON transcripts
    closed = await svc.close_ticket(
        t1.id,
        reason="Fixed",
        messages=[
            {"author": "User", "timestamp": "12:00", "content": "My key is sk-proj-1234567890abcdef123456"},
            {"author": "Staff", "timestamp": "12:01", "content": "Issue resolved!"},
        ],
    )
    assert closed["ticket"].status == "closed"
    assert "sk-proj-" not in closed["transcripts"]["html"]
    assert "[REDACTED]" in closed["transcripts"]["html"]
    assert "[REDACTED]" in closed["transcripts"]["markdown"]
    assert "[REDACTED]" in closed["transcripts"]["json"]

    # Feedback & CSV analytics
    fb = await svc.submit_feedback(t1.id, rating=5, comment="Fast help!")
    assert fb.rating == 5 and fb.staff_id == "staff_1"

    csv_out = await svc.export_analytics_csv("g1")
    assert "ticket_number,type,status" in csv_out
    assert "1,billing,closed,u1,staff_1,45" in csv_out
    await db.close()
