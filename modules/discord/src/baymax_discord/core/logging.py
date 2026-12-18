"""Structured JSON logging with token redaction and live SSE log ring buffer."""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional

_SECRET_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]+|[MN][A-Za-z\d]{23,28}\.[\w-]{6}\.[\w-]{27,38}|sk-[A-Za-z0-9._-]{16,})",
    re.IGNORECASE,
)


def redact_secrets(text: str) -> str:
    if not text:
        return text
    return _SECRET_RE.sub("[REDACTED]", text)


class ModuleLogBuffer(logging.Handler):
    """Stores recent structured log lines in memory and broadcasts them to SSE /module/v1/logs subscribers."""

    def __init__(self, maxlen: int = 300) -> None:
        super().__init__()
        self.lines: Deque[Dict[str, Any]] = collections.deque(maxlen=maxlen)
        self._subscribers: List[asyncio.Queue[Dict[str, Any]]] = []

    def subscribe(self) -> asyncio.Queue[Dict[str, Any]]:
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Dict[str, Any]]) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    def emit(self, record: logging.LogRecord) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(self.format(record)),
            "guild_id": getattr(record, "guild_id", None),
            "user_id": getattr(record, "user_id", None),
            "command": getattr(record, "command", None),
        }
        self.lines.append(entry)
        for q in list(self._subscribers):
            try:
                q.put_nowait(entry)
            except asyncio.QueueFull:
                pass


log_buffer = ModuleLogBuffer()


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger("baymax_discord")
    logger.setLevel(level)
    if not any(isinstance(h, ModuleLogBuffer) for h in logger.handlers):
        log_buffer.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(log_buffer)
    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, ModuleLogBuffer) for h in logger.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(sh)
    return logger
