"""Phase 6 tests: Leveling math/cooldowns/voice XP/rank card, virtual economy, and polling RSS/Atom notifiers."""
from __future__ import annotations

from baymax_discord.cogs.economy import VirtualEconomyEngine
from baymax_discord.cogs.leveling import LevelingEngine, level_from_total_xp, render_rank_card_png, xp_for_level
from baymax_discord.cogs.notifiers import FeedDedupeTracker, parse_rss_or_atom_xml


def test_leveling_curve_cooldowns_voice_and_rank_card():
    assert xp_for_level(0) == 100
    assert level_from_total_xp(100)[0] == 1

    eng = LevelingEngine(cooldown_seconds=60.0)
    assert eng.REQUIRED_INTENTS == ()  # No Message Content intent required
    eng.role_rewards[("g1", 1)] = "role_lvl1"

    r1 = eng.award_message_xp(guild_id="g1", user_id="u1", base_xp=105, now_monotonic=100.0)
    assert r1.awarded is True and r1.leveled_up is True and r1.reward_role_id == "role_lvl1"

    # Cooldown suppresses rapid repeat XP
    r2 = eng.award_message_xp(guild_id="g1", user_id="u1", base_xp=20, now_monotonic=120.0)
    assert r2.awarded is False

    # Voice XP denied when muted or alone
    v_muted = eng.award_voice_xp(guild_id="g1", user_id="u1", is_muted=True, is_deafened=False, non_bot_members_in_channel=3)
    v_alone = eng.award_voice_xp(guild_id="g1", user_id="u1", is_muted=False, is_deafened=False, non_bot_members_in_channel=1)
    v_ok = eng.award_voice_xp(guild_id="g1", user_id="u1", is_muted=False, is_deafened=False, non_bot_members_in_channel=2)
    assert v_muted.awarded is False and v_alone.awarded is False and v_ok.awarded is True

    png = render_rank_card_png("Alex", 150, rank=1)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")


def test_virtual_economy_and_polling_notifiers():
    econ = VirtualEconomyEngine(max_transfer_cap=500)
    ok, bal = econ.claim_daily("g1", "u1", now_monotonic=1000.0, reward=300)
    assert ok is True and bal == 300
    # Second daily within 24h denied
    assert econ.claim_daily("g1", "u1", now_monotonic=1100.0)[0] is False
    # Capped transfer
    assert econ.transfer("g1", "u1", "u2", 600)[0] is False
    assert econ.transfer("g1", "u1", "u2", 100)[0] is True
    assert econ.get_balance("g1", "u2") == 100

    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry><id>yt:video:abc</id><title>New Video</title><link href="https://youtu.be/abc"/></entry>
    </feed>"""
    entries = parse_rss_or_atom_xml(atom_xml)
    assert len(entries) == 1 and entries[0]["id"] == "yt:video:abc"
    tracker = FeedDedupeTracker()
    assert len(tracker.filter_new("yt_1", entries)) == 1
    assert len(tracker.filter_new("yt_1", entries)) == 0
