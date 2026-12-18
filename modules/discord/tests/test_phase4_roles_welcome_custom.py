"""Phase 4 tests: Reaction-role modes, sticky roles, hierarchy doctor, Pillow welcome banner, custom commands."""
from __future__ import annotations

from baymax_discord.cogs.custom_commands import CustomCommandRule, CustomCommandsEngine
from baymax_discord.cogs.roles import RoleMenuConfig, RoleMenuEngine
from baymax_discord.cogs.welcome import render_welcome_card_png, render_welcome_template


def test_role_menu_modes_sticky_and_doctor():
    eng = RoleMenuEngine()

    # Unique mode switches roles atomically
    m_unique = RoleMenuConfig(menu_id="m1", guild_id="g1", mode="unique", role_ids=["r_red", "r_blue"])
    d1 = eng.evaluate_selection(m_unique, user_id="u1", selected_role_id="r_blue", current_user_roles={"r_red"})
    assert d1.ok is True and d1.add_roles == ["r_blue"] and d1.remove_roles == ["r_red"]

    # Limited slots caps claims
    m_lim = RoleMenuConfig(menu_id="m2", guild_id="g1", mode="limited_slots", role_ids=["r_vip"], max_slots_per_role=1)
    assert eng.evaluate_selection(m_lim, user_id="u1", selected_role_id="r_vip", current_user_roles=set()).ok is True
    assert eng.evaluate_selection(m_lim, user_id="u2", selected_role_id="r_vip", current_user_roles=set()).ok is False

    # Required / blocked role enforcement
    m_req = RoleMenuConfig(menu_id="m3", guild_id="g1", mode="normal", role_ids=["r_dev"], required_role_ids={"r_verified"})
    assert eng.evaluate_selection(m_req, user_id="u3", selected_role_id="r_dev", current_user_roles=set()).ok is False

    # Sticky roles restore on rejoin
    eng.save_sticky_roles("g1", "u1", ["r_member", "r_blue"])
    assert eng.pop_sticky_roles("g1", "u1") == ["r_member", "r_blue"]

    # Hierarchy doctor detects misconfigured role above bot
    issues = eng.diagnose_hierarchy(bot_top_position=10, managed_roles=[("r1", "Admin", 15), ("r2", "Member", 5)])
    assert len(issues) == 1 and "Admin" in issues[0]


def test_welcome_banner_and_custom_commands():
    msg = render_welcome_template("Welcome {user} to {server} (#{count})!", {"user": "Alex", "server": "Baymax", "count": "42"})
    assert msg == "Welcome Alex to Baymax (#42)!"

    png = render_welcome_card_png("Alex", "Baymax Hub", 42)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    cc = CustomCommandsEngine()
    cc.add_rule("g1", CustomCommandRule(name="faq_ip", trigger_type="keyword", pattern="server ip", response_template="Hi {user}, IP is play.local", cooldown_seconds=10.0))
    r1 = cc.match_message(guild_id="g1", user_id="u1", channel_id="c1", content="what is the server ip?", user_roles=set(), variables={"user": "Alex"}, now_monotonic=100.0)
    assert r1 == "Hi Alex, IP is play.local"
    # Within cooldown -> suppressed
    r2 = cc.match_message(guild_id="g1", user_id="u1", channel_id="c1", content="server ip?", user_roles=set(), variables={"user": "Alex"}, now_monotonic=105.0)
    assert r2 is None
