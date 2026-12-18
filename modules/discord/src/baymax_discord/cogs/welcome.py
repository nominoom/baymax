"""Welcome/Goodbye/Boost template renderer and off-event-loop Pillow welcome banner generator."""
from __future__ import annotations

import io
from typing import Dict

from PIL import Image, ImageDraw


def render_welcome_template(template: str, variables: Dict[str, str]) -> str:
    out = template or "Welcome {user} to {server}!"
    for k, v in variables.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def render_welcome_card_png(username: str, server_name: str, member_count: int) -> bytes:
    """Render a clean 800x240 welcome banner PNG using Pillow (call via asyncio.to_thread)."""
    img = Image.new("RGB", (800, 240), color=(11, 17, 32))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(12, 12), (788, 228)], outline=(56, 189, 248), width=3)
    draw.text((48, 60), f"Welcome, {username[:32]}!", fill=(241, 245, 249))
    draw.text((48, 115), f"to {server_name[:40]}", fill=(148, 163, 184))
    draw.text((48, 165), f"Member #{member_count}", fill=(56, 189, 248))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
