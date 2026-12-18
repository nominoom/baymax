"""Local Windows utility tools: Open-Meteo weather, clipboard, audio/media control, and safe AST calculator/unit converter."""
from __future__ import annotations

import ast
import ctypes
import math
import operator
import os
import subprocess
from typing import Any, Dict, Optional

import httpx

# ---------------------------------------------------------------------------
# 1. Open-Meteo Weather (No API Key Required)
# ---------------------------------------------------------------------------

_WMO_CODES: Dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Severe thunderstorm with hail",
}


async def fetch_weather_open_meteo(
    location: str = "Ann Arbor, MI",
    days: int = 3,
    units: str = "fahrenheit",
) -> Dict[str, Any]:
    """Fetch current weather and multi-day forecast using the free no-key Open-Meteo API."""
    loc = (location or "Ann Arbor, MI").strip()
    temp_unit = "celsius" if (units or "").strip().lower().startswith("c") else "fahrenheit"
    wind_unit = "kmh" if temp_unit == "celsius" else "mph"
    forecast_days = max(1, min(7, int(days or 3)))

    async with httpx.AsyncClient(timeout=10.0) as client:
        geo_resp = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": loc, "count": 1, "language": "en", "format": "json"},
        )
        if geo_resp.status_code != 200:
            raise RuntimeError(f"Open-Meteo geocoding returned HTTP {geo_resp.status_code}")
        geo_data = geo_resp.json()
        results = geo_data.get("results") or []
        if not results:
            raise ValueError(f"Could not find location '{loc}'. Try 'City, State' or 'City, Country'.")

        place = results[0]
        lat = place["latitude"]
        lon = place["longitude"]
        resolved_name = ", ".join(
            p for p in (place.get("name"), place.get("admin1"), place.get("country")) if p
        )

        fc_resp = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "temperature_unit": temp_unit,
                "wind_speed_unit": wind_unit,
                "forecast_days": forecast_days,
                "timezone": "auto",
            },
        )
        if fc_resp.status_code != 200:
            raise RuntimeError(f"Open-Meteo forecast returned HTTP {fc_resp.status_code}")
        fc = fc_resp.json()

    cur = fc.get("current") or {}
    daily = fc.get("daily") or {}
    dates = daily.get("time") or []
    max_t = daily.get("temperature_2m_max") or []
    min_t = daily.get("temperature_2m_min") or []
    precip = daily.get("precipitation_probability_max") or []
    codes = daily.get("weather_code") or []

    forecast_list = []
    for i, d_str in enumerate(dates[:forecast_days]):
        code = int(codes[i]) if i < len(codes) and codes[i] is not None else 0
        forecast_list.append(
            {
                "date": d_str,
                "condition": _WMO_CODES.get(code, f"Code {code}"),
                "high": max_t[i] if i < len(max_t) else None,
                "low": min_t[i] if i < len(min_t) else None,
                "precip_chance_pct": precip[i] if i < len(precip) else None,
            }
        )

    cur_code = int(cur.get("weather_code") or 0)
    return {
        "location": resolved_name,
        "latitude": lat,
        "longitude": lon,
        "units": temp_unit,
        "current": {
            "temperature": cur.get("temperature_2m"),
            "feels_like": cur.get("apparent_temperature"),
            "humidity_pct": cur.get("relative_humidity_2m"),
            "wind_speed": cur.get("wind_speed_10m"),
            "wind_unit": wind_unit,
            "condition": _WMO_CODES.get(cur_code, f"Code {cur_code}"),
        },
        "forecast": forecast_list,
    }


# ---------------------------------------------------------------------------
# 2. Clipboard Read / Write (Windows Safe)
# ---------------------------------------------------------------------------

def read_clipboard_text(max_chars: int = 4000) -> Dict[str, Any]:
    """Read plain text currently on the Windows clipboard."""
    try:
        import pyperclip

        text_val = pyperclip.paste() or ""
    except Exception:
        if os.name == "nt":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            text_val = out.stdout or ""
        else:
            raise RuntimeError("Clipboard backend unavailable on this OS.")
    truncated = len(text_val) > max_chars
    return {
        "content": text_val[:max_chars],
        "length": len(text_val),
        "truncated": truncated,
    }


def write_clipboard_text(text_val: str) -> Dict[str, Any]:
    """Write plain text to the Windows clipboard."""
    clean = str(text_val or "")
    try:
        import pyperclip

        pyperclip.copy(clean)
    except Exception:
        if os.name == "nt":
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $input"],
                input=clean,
                text=True,
                timeout=4,
                check=True,
            )
        else:
            raise RuntimeError("Clipboard backend unavailable on this OS.")
    return {"copied": True, "length": len(clean)}


# ---------------------------------------------------------------------------
# 3. Audio Volume & Media Controls (Windows Virtual Key / Audio)
# ---------------------------------------------------------------------------

_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT_TRACK = 0xB0
_VK_MEDIA_PREV_TRACK = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3


def _send_vk(vk_code: int, repeat: int = 1) -> None:
    if os.name != "nt":
        raise RuntimeError("Windows audio/media controls require Windows.")
    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(max(1, repeat)):
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)


def set_system_audio_volume(
    level_percent: Optional[int] = None,
    mute: Optional[bool] = None,
    step_delta: Optional[int] = None,
) -> Dict[str, Any]:
    """Adjust Windows master volume (0-100%), toggle mute, or step up/down."""
    if mute is True:
        _send_vk(_VK_VOLUME_MUTE, 1)
        return {"ok": True, "action": "mute_toggled"}

    if step_delta is not None and step_delta != 0:
        steps = min(25, max(1, abs(int(step_delta)) // 2))
        vk = _VK_VOLUME_UP if step_delta > 0 else _VK_VOLUME_DOWN
        _send_vk(vk, steps)
        return {"ok": True, "action": "volume_stepped", "step_delta": step_delta}

    if level_percent is not None:
        pct = max(0, min(100, int(level_percent)))
        # Reset to 0 then step up in 2% increments (Windows standard 50 steps)
        _send_vk(_VK_VOLUME_DOWN, 50)
        if pct > 0:
            _send_vk(_VK_VOLUME_UP, max(1, round(pct / 2)))
        return {"ok": True, "action": "volume_set", "level_percent": pct}

    raise ValueError("Provide level_percent (0-100), mute=True, or step_delta.")


def control_media_playback(action: str = "play_pause") -> Dict[str, Any]:
    """Send Windows media transport key: play_pause, next, or previous."""
    act = (action or "play_pause").strip().lower()
    mapping = {
        "play_pause": _VK_MEDIA_PLAY_PAUSE,
        "play": _VK_MEDIA_PLAY_PAUSE,
        "pause": _VK_MEDIA_PLAY_PAUSE,
        "next": _VK_MEDIA_NEXT_TRACK,
        "previous": _VK_MEDIA_PREV_TRACK,
        "prev": _VK_MEDIA_PREV_TRACK,
    }
    vk = mapping.get(act)
    if vk is None:
        raise ValueError(f"Unsupported media action '{action}'. Use play_pause, next, or previous.")
    _send_vk(vk, 1)
    return {"ok": True, "action": act}


# ---------------------------------------------------------------------------
# 4. Safe AST Math Evaluator & Unit Converter (No eval())
# ---------------------------------------------------------------------------

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "floor": math.floor,
    "ceil": math.ceil,
}
_SAFE_CONSTS = {
    "pi": math.pi,
    "e": math.e,
}

_UNIT_FACTORS: Dict[str, tuple[str, float]] = {
    # Length (base: meter)
    "mm": ("length", 0.001),
    "cm": ("length", 0.01),
    "m": ("length", 1.0),
    "km": ("length", 1000.0),
    "in": ("length", 0.0254),
    "inch": ("length", 0.0254),
    "inches": ("length", 0.0254),
    "ft": ("length", 0.3048),
    "feet": ("length", 0.3048),
    "yd": ("length", 0.9144),
    "mi": ("length", 1609.344),
    "miles": ("length", 1609.344),
    # Mass (base: gram)
    "mg": ("mass", 0.001),
    "g": ("mass", 1.0),
    "kg": ("mass", 1000.0),
    "oz": ("mass", 28.349523125),
    "lb": ("mass", 453.59237),
    "lbs": ("mass", 453.59237),
    # Data (base: byte)
    "b": ("data", 1.0),
    "kb": ("data", 1024.0),
    "mb": ("data", 1024.0**2),
    "gb": ("data", 1024.0**3),
    "tb": ("data", 1024.0**4),
    # Time (base: second)
    "ms": ("time", 0.001),
    "s": ("time", 1.0),
    "sec": ("time", 1.0),
    "min": ("time", 60.0),
    "hr": ("time", 3600.0),
    "hour": ("time", 3600.0),
    "hours": ("time", 3600.0),
    "day": ("time", 86400.0),
    "days": ("time", 86400.0),
}


def _eval_ast_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        low = node.id.lower()
        if low in _SAFE_CONSTS:
            return _SAFE_CONSTS[low]
        raise ValueError(f"Unknown identifier '{node.id}'.")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_ast_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast_node(node.left)
        right = _eval_ast_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("Exponent too large.")
        return float(_BIN_OPS[type(node.op)](left, right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = _SAFE_FUNCS.get(node.func.id.lower())
        if not fn:
            raise ValueError(f"Unsupported function '{node.func.id}'.")
        args = [_eval_ast_node(a) for a in node.args]
        return float(fn(*args))
    raise ValueError("Unsupported expression syntax.")


def convert_units(value: float, from_unit: str, to_unit: str) -> float:
    f = from_unit.strip().lower()
    t = to_unit.strip().lower()
    temp_aliases = {"c": "c", "celsius": "c", "f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k"}
    if f in temp_aliases and t in temp_aliases:
        fc, tc = temp_aliases[f], temp_aliases[t]
        # Convert to Celsius
        if fc == "c":
            c_val = value
        elif fc == "f":
            c_val = (value - 32.0) * 5.0 / 9.0
        else:
            c_val = value - 273.15
        if tc == "c":
            return c_val
        if tc == "f":
            return c_val * 9.0 / 5.0 + 32.0
        return c_val + 273.15

    if f not in _UNIT_FACTORS or t not in _UNIT_FACTORS:
        raise ValueError(f"Unsupported unit conversion: '{from_unit}' -> '{to_unit}'.")
    cat_f, fac_f = _UNIT_FACTORS[f]
    cat_t, fac_t = _UNIT_FACTORS[t]
    if cat_f != cat_t:
        raise ValueError(f"Incompatible unit categories: '{from_unit}' ({cat_f}) vs '{to_unit}' ({cat_t}).")
    return (value * fac_f) / fac_t


def safe_calculate(
    expression: Optional[str] = None,
    value: Optional[float] = None,
    from_unit: Optional[str] = None,
    to_unit: Optional[str] = None,
) -> Dict[str, Any]:
    """Safely evaluate arithmetic/scientific expressions via AST or convert units."""
    if from_unit and to_unit:
        base_val = float(value) if value is not None else _eval_ast_node(ast.parse(str(expression or "0"), mode="eval"))
        converted = convert_units(base_val, from_unit, to_unit)
        return {
            "mode": "unit_conversion",
            "input_value": base_val,
            "from_unit": from_unit,
            "to_unit": to_unit,
            "result": round(converted, 6),
        }

    expr = (expression or "").strip()
    if not expr or len(expr) > 300:
        raise ValueError("Provide a valid math expression (1-300 chars) or unit conversion parameters.")
    tree = ast.parse(expr, mode="eval")
    val = _eval_ast_node(tree)
    return {
        "mode": "expression",
        "expression": expr,
        "result": int(val) if val.is_integer() and abs(val) < 1e15 else round(val, 8),
    }
