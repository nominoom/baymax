"""Restart-safe persistent timer scheduler (due_at SQLite/Postgres table + injectable Clock)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List

from sqlalchemy import select

from baymax_discord.core.db import DatabaseManager
from baymax_discord.core.models.moderation import PersistentTimer
from baymax_discord.ports import Clock


class PersistentTimerScheduler:
    """Dispatches overdue PersistentTimer records safely across restarts."""

    def __init__(self, db: DatabaseManager, clock: Clock) -> None:
        self.db = db
        self.clock = clock
        self._handlers: Dict[str, Callable[[PersistentTimer, Dict[str, Any]], Awaitable[None]]] = {}

    def register_handler(
        self,
        timer_type: str,
        handler: Callable[[PersistentTimer, Dict[str, Any]], Awaitable[None]],
    ) -> None:
        self._handlers[timer_type] = handler

    async def schedule(
        self,
        *,
        guild_id: str,
        timer_type: str,
        due_at: datetime,
        payload: Dict[str, Any],
    ) -> int:
        async with self.db.session() as sess:
            row = PersistentTimer(
                guild_id=str(guild_id),
                timer_type=timer_type,
                due_at=due_at,
                payload_json=json.dumps(payload or {}),
                completed=False,
                created_at=self.clock.now_utc(),
            )
            sess.add(row)
            await sess.commit()
            await sess.refresh(row)
            return row.id

    async def tick(self) -> List[int]:
        """Process all incomplete timers with due_at <= clock.now_utc(). Returns fired timer IDs."""
        now = self.clock.now_utc()
        fired: List[int] = []
        async with self.db.session() as sess:
            res = await sess.execute(
                select(PersistentTimer)
                .where(PersistentTimer.completed == False, PersistentTimer.due_at <= now)
                .order_by(PersistentTimer.due_at.asc())
                .limit(50)
            )
            due_rows = list(res.scalars().all())
            for row in due_rows:
                handler = self._handlers.get(row.timer_type)
                try:
                    payload = json.loads(row.payload_json or "{}")
                except Exception:
                    payload = {}
                if handler is not None:
                    await handler(row, payload)
                row.completed = True
                fired.append(row.id)
            if fired:
                await sess.commit()
        return fired
