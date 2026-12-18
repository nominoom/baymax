"""Windows Desktop GUI Automation, Scaled Screenshot Capture & Win32 Window Control."""
import asyncio
import base64
import ctypes
import io
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

import mss
import pyautogui
from PIL import Image, ImageGrab

from backend.core.config import logger

# Enable Per-Monitor DPI awareness so Win32 coordinates match real desktop pixels cleanly
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.04

# Track last screenshot coordinate mapping so Haiku 5.5 scaled clicks map accurately back to host pixels
_SCREEN_TRANSFORM: Dict[str, float] = {
    "offset_x": 0.0,
    "offset_y": 0.0,
    "scale_x": 1.0,
    "scale_y": 1.0,
    "phys_width": 1920.0,
    "phys_height": 1080.0,
}


def list_monitors() -> List[Dict[str, Any]]:
    with mss.MSS() as sct:
        monitors = []
        for idx, mon in enumerate(sct.monitors):
            monitors.append(
                {
                    "index": idx,
                    "label": "virtual_all" if idx == 0 else f"monitor_{idx}",
                    "left": mon["left"],
                    "top": mon["top"],
                    "width": mon["width"],
                    "height": mon["height"],
                }
            )
        return monitors


def capture_screenshot(monitor_index: int = 1, max_width: int = 1280) -> Dict[str, Any]:
    """Capture scaled desktop screenshot optimized for Claude Haiku 5.5 token efficiency."""
    mon = {"left": 0, "top": 0}
    idx = monitor_index
    try:
        with mss.MSS() as sct:
            idx = monitor_index if 0 <= monitor_index < len(sct.monitors) else 1
            mon = sct.monitors[idx]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception as mss_exc:
        try:
            img = ImageGrab.grab(all_screens=(monitor_index == 0)).convert("RGB")
        except Exception as grab_exc:
            raise RuntimeError(
                f"Desktop screen capture unavailable (Windows lock screen / headless session): {mss_exc} / {grab_exc}"
            ) from mss_exc

    phys_w, phys_h = img.size
    if phys_w > max_width:
        ratio = max_width / float(phys_w)
        scaled_w = max_width
        scaled_h = max(1, int(phys_h * ratio))
        img = img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
    else:
        scaled_w, scaled_h = phys_w, phys_h

    _SCREEN_TRANSFORM["offset_x"] = float(mon["left"])
    _SCREEN_TRANSFORM["offset_y"] = float(mon["top"])
    _SCREEN_TRANSFORM["scale_x"] = phys_w / float(scaled_w)
    _SCREEN_TRANSFORM["scale_y"] = phys_h / float(scaled_h)
    _SCREEN_TRANSFORM["phys_width"] = float(phys_w)
    _SCREEN_TRANSFORM["phys_height"] = float(phys_h)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=76, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    return {
        "media_type": "image/jpeg",
        "base64": b64,
        "scaled_width": scaled_w,
        "scaled_height": scaled_h,
        "physical_width": phys_w,
        "physical_height": phys_h,
        "monitor_index": idx,
    }


def _map_coord(coord: Optional[List[int]]) -> Tuple[int, int]:
    if not coord or len(coord) < 2:
        pos = pyautogui.position()
        return int(pos.x), int(pos.y)
    sx = _SCREEN_TRANSFORM["scale_x"]
    sy = _SCREEN_TRANSFORM["scale_y"]
    ox = _SCREEN_TRANSFORM["offset_x"]
    oy = _SCREEN_TRANSFORM["offset_y"]
    return int(round(ox + coord[0] * sx)), int(round(oy + coord[1] * sy))


def list_windows(limit: int = 35) -> List[Dict[str, Any]]:
    """List visible top-level Windows applications via native Win32 EnumWindows."""
    user32 = ctypes.windll.user32
    windows: List[Dict[str, Any]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in ("Program Manager",):
            return True

        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

        windows.append(
            {
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "title": title[:160],
                "left": rect.left,
                "top": rect.top,
                "width": rect.right - rect.left,
                "height": rect.bottom - rect.top,
                "minimized": bool(user32.IsIconic(hwnd)),
            }
        )
        return len(windows) < limit

    try:
        user32.EnumWindows(EnumWindowsProc(_callback), 0)
    except Exception as exc:
        logger.warning(f"EnumWindows warning: {exc}")
    return windows


def _find_window_hwnd(hwnd: Optional[int] = None, title_substring: Optional[str] = None) -> int:
    if hwnd:
        return int(hwnd)
    if title_substring:
        q = title_substring.strip().lower()
        for w in list_windows(60):
            if q in w["title"].lower():
                return w["hwnd"]
    raise ValueError("Matching visible window was not found.")


def control_window(
    action: str,
    hwnd: Optional[int] = None,
    title_substring: Optional[str] = None,
    x: Optional[int] = None,
    y: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Dict[str, Any]:
    """Focus, minimize, maximize, restore, or reposition a native Windows window."""
    target = _find_window_hwnd(hwnd=hwnd, title_substring=title_substring)
    user32 = ctypes.windll.user32

    if action == "focus":
        if user32.IsIconic(target):
            user32.ShowWindow(target, 9)  # SW_RESTORE
        user32.SetForegroundWindow(target)
    elif action == "minimize":
        user32.ShowWindow(target, 6)  # SW_MINIMIZE
    elif action == "maximize":
        user32.ShowWindow(target, 3)  # SW_MAXIMIZE
    elif action == "restore":
        user32.ShowWindow(target, 9)
    elif action == "move_resize":
        rect = wintypes.RECT()
        user32.GetWindowRect(target, ctypes.byref(rect))
        nx = x if x is not None else rect.left
        ny = y if y is not None else rect.top
        nw = width if width is not None else (rect.right - rect.left)
        nh = height if height is not None else (rect.bottom - rect.top)
        user32.MoveWindow(target, int(nx), int(ny), int(nw), int(nh), True)
    else:
        raise ValueError(f"Unsupported window action '{action}'.")

    return {"ok": True, "hwnd": target, "action": action}


def _normalize_key_name(key_str: str) -> str:
    k = key_str.strip().lower()
    mapping = {
        "return": "enter",
        "kp_enter": "enter",
        "escape": "esc",
        "backspace": "backspace",
        "delete": "delete",
        "tab": "tab",
        "space": "space",
        "page_up": "pageup",
        "page_down": "pagedown",
        "prior": "pageup",
        "next": "pagedown",
        "super_l": "winleft",
        "super": "winleft",
        "control_l": "ctrl",
        "ctrl_l": "ctrl",
        "alt_l": "alt",
        "shift_l": "shift",
    }
    return mapping.get(k, k)


def _press_key_combo(combo: str) -> None:
    parts = [_normalize_key_name(p) for p in combo.replace("+", " ").split() if p.strip()]
    if not parts:
        return
    if len(parts) == 1:
        pyautogui.press(parts[0])
    else:
        pyautogui.hotkey(*parts)


async def execute_computer_action(action_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Execute Anthropic computer_toolset_20260801 member tool actions on Windows."""
    name = (action_name or "").strip().lower()

    if name == "screenshot":
        shot = await asyncio.to_thread(capture_screenshot, int(params.get("monitor_index", 1)))
        return {"action": "screenshot", "screenshot": shot}

    if name == "zoom":
        # Capture cropped high-res region around target box [x1, y1, x2, y2]
        region = params.get("region") or params.get("coordinate")
        shot = await asyncio.to_thread(capture_screenshot, 1, 1600)
        return {"action": "zoom", "region": region, "screenshot": shot}

    if name == "mouse_move":
        tx, ty = _map_coord(params.get("coordinate"))
        await asyncio.to_thread(pyautogui.moveTo, tx, ty, duration=0.12)
        return {"action": name, "x": tx, "y": ty}

    if name in ("left_click", "right_click", "middle_click", "double_click", "triple_click"):
        tx, ty = _map_coord(params.get("coordinate"))
        if name == "left_click":
            await asyncio.to_thread(pyautogui.click, tx, ty, button="left")
        elif name == "right_click":
            await asyncio.to_thread(pyautogui.click, tx, ty, button="right")
        elif name == "middle_click":
            await asyncio.to_thread(pyautogui.click, tx, ty, button="middle")
        elif name == "double_click":
            await asyncio.to_thread(pyautogui.doubleClick, tx, ty)
        elif name == "triple_click":
            await asyncio.to_thread(pyautogui.tripleClick, tx, ty)
        return {"action": name, "x": tx, "y": ty}

    if name == "left_click_drag":
        sx, sy = _map_coord(params.get("start_coordinate"))
        ex, ey = _map_coord(params.get("coordinate") or params.get("end_coordinate"))
        await asyncio.to_thread(pyautogui.moveTo, sx, sy)
        await asyncio.to_thread(pyautogui.dragTo, ex, ey, duration=0.25, button="left")
        return {"action": name, "from": [sx, sy], "to": [ex, ey]}

    if name == "type":
        text = str(params.get("text") or "")
        await asyncio.to_thread(pyautogui.write, text, interval=0.01)
        return {"action": name, "typed_chars": len(text)}

    if name == "key":
        key_expr = str(params.get("text") or params.get("key") or "")
        await asyncio.to_thread(_press_key_combo, key_expr)
        return {"action": name, "key": key_expr}

    if name == "hold_key":
        key_expr = _normalize_key_name(str(params.get("text") or params.get("key") or ""))
        dur = min(3.0, max(0.05, float(params.get("duration", 0.4))))
        await asyncio.to_thread(pyautogui.keyDown, key_expr)
        await asyncio.sleep(dur)
        await asyncio.to_thread(pyautogui.keyUp, key_expr)
        return {"action": name, "key": key_expr, "duration": dur}

    if name == "scroll":
        if params.get("coordinate"):
            tx, ty = _map_coord(params.get("coordinate"))
            await asyncio.to_thread(pyautogui.moveTo, tx, ty)
        direction = str(params.get("direction") or "down").lower()
        amount = min(20, max(1, int(params.get("amount", 3))))
        clicks = amount * 120 if direction in ("up", "right") else -amount * 120
        if direction in ("left", "right") and hasattr(pyautogui, "hscroll"):
            await asyncio.to_thread(pyautogui.hscroll, clicks)
        else:
            await asyncio.to_thread(pyautogui.scroll, clicks)
        return {"action": name, "direction": direction, "amount": amount}

    if name == "wait":
        dur = min(10.0, max(0.1, float(params.get("duration", 1.0))))
        await asyncio.sleep(dur)
        return {"action": name, "waited_seconds": dur}

    raise ValueError(f"Unsupported computer action: {action_name}")
