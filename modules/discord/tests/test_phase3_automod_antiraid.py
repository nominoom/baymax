"""Phase 3 tests: AutoMod detectors, false-positive allowlist, dry-run, Anti-Raid, and opt-in Anti-Nuke."""
from __future__ import annotations

from baymax_discord.cogs.antiraid import AntiNukeEngine, AntiRaidEngine
from baymax_discord.cogs.automod import AutoModEngine


def test_automod_detectors_dry_run_and_false_positive_allowlist():
    engine = AutoModEngine()
    gid = "1001"

    # Invite blocked
    hit = engine.evaluate_message(guild_id=gid, user_id="u1", channel_id="c1", content="Join https://discord.gg/spam123", now_monotonic=1.0)
    assert hit is not None and hit.rule == "invite_filter" and hit.action == "delete"

    # Phishing lookalike domain blocked
    phish = engine.evaluate_message(guild_id=gid, user_id="u1", channel_id="c1", content="Claim at https://dlscord.com/nitro", now_monotonic=2.0)
    assert phish is not None and phish.rule == "phishing_filter" and phish.action == "timeout"

    # Mark false positive -> subsequent message passes
    engine.mark_false_positive(gid, "dlscord.com")
    after_fp = engine.evaluate_message(guild_id=gid, user_id="u1", channel_id="c1", content="See https://dlscord.com/docs", now_monotonic=3.0)
    assert after_fp is None

    # Dry-run mode logs only without punishing
    engine.get_config(gid).dry_run = True
    dry_hit = engine.evaluate_message(guild_id=gid, user_id="u2", channel_id="c1", content="HELLO EVERYONE STOP EVERYTHING RIGHT NOW", now_monotonic=4.0)
    assert dry_hit is not None and dry_hit.dry_run is True and dry_hit.action == "log_only"


def test_antiraid_join_spike_and_antinuke_opt_in():
    raid = AntiRaidEngine(join_threshold=4, join_window_seconds=10.0)
    alert = None
    for i in range(4):
        alert = raid.record_join(guild_id="1001", user_id=f"u{i}", username=f"bot_{i}", account_age_days=10.0, now_monotonic=100.0 + i)
    assert alert is not None and alert.raid_mode_active is True
    assert raid.end_raid("1001") is True
    assert raid.raid_mode["1001"] is False

    # Anti-nuke is opt-in (default OFF)
    nuke = AntiNukeEngine(destructive_limit=3, window_seconds=30.0)
    assert nuke.record_destructive_action(guild_id="1001", actor_id="bad", owner_id="owner", action_kind="channel_delete", now_monotonic=10.0) is None

    nuke.enabled_guilds["1001"] = True
    res = None
    for i in range(3):
        res = nuke.record_destructive_action(guild_id="1001", actor_id="bad", owner_id="owner", action_kind="channel_delete", now_monotonic=10.0 + i)
    assert res is not None and res["action"] == "strip_dangerous_permissions"
