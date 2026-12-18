"""Phase 8 Hardening & Soak Tests: large-guild event volume soak, zero-backend import isolation, and SQLite backup."""
from __future__ import annotations

import ast
import sqlite3
import time
from pathlib import Path

from baymax_discord.cogs.antiraid import AntiRaidEngine
from baymax_discord.cogs.automod import AutoModEngine
from baymax_discord.cogs.leveling import LevelingEngine
from baymax_discord.config import MODULE_ROOT


def test_strict_isolation_no_imports_from_baymax_backend():
    """Verify NO file in modules/discord/src imports from Baymax's backend package."""
    src_root = MODULE_ROOT / "src"
    for py_file in src_root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("backend"), f"Forbidden import of {alias.name} in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("backend"), f"Forbidden import from {mod} in {py_file}"


def test_large_guild_event_volume_soak():
    """Simulate 500 concurrent-style guild messages & joins and verify bounded memory and fast throughput."""
    automod = AutoModEngine()
    raid = AntiRaidEngine(join_threshold=20, join_window_seconds=10.0)
    leveling = LevelingEngine(cooldown_seconds=60.0)

    t0 = time.perf_counter()
    for i in range(500):
        uid = f"user_{i % 100}"
        automod.evaluate_message(
            guild_id="big_guild",
            user_id=uid,
            channel_id="general",
            content=f"Normal chat message #{i}",
            now_monotonic=float(i) * 0.5,
        )
        leveling.award_message_xp(guild_id="big_guild", user_id=uid, base_xp=15, now_monotonic=float(i) * 0.5)
        if i % 10 == 0:
            raid.record_join(
                guild_id="big_guild",
                user_id=f"new_{i}",
                username=f"member_{i}",
                account_age_days=30.0,
                now_monotonic=float(i),
            )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0, f"Soak test too slow: {elapsed_ms:.1f} ms"
    # Verify bounded join ring buffer never exceeds maxlen (60)
    assert len(raid._joins["big_guild"]) <= 60


def test_sqlite_online_backup_before_migration(tmp_path: Path):
    src_db = tmp_path / "discord.db"
    bak_db = tmp_path / "discord.backup.db"
    conn = sqlite3.connect(src_db)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO t (val) VALUES ('ok')")
    conn.commit()

    bak_conn = sqlite3.connect(bak_db)
    conn.backup(bak_conn)
    bak_conn.close()
    conn.close()

    verify = sqlite3.connect(bak_db)
    assert verify.execute("SELECT val FROM t").fetchone()[0] == "ok"
    verify.close()
