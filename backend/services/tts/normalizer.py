"""Contextual Pronunciation Normalizer & Sentence-Aware Phrase Stream Buffer."""
import re
from dataclasses import dataclass
from typing import List, Tuple

# Abbreviations & technical / Minecraft vocabulary mapped to natural spoken forms
_TERM_REPLACEMENTS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b127\.0\.0\.1(?::\d+)?\b"), "local host"),
    (re.compile(r"\blocalhost(?::\d+)?\b", re.IGNORECASE), "local host"),
    (re.compile(r"-Xmx(\d+(?:\.\d+)?)\s*([GMgm])B?\b"), lambda m: f"X M X {m.group(1)} {'gigabytes' if m.group(2).upper() == 'G' else 'megabytes'}"),  # type: ignore[arg-type]
    (re.compile(r"-Xms(\d+(?:\.\d+)?)\s*([GMgm])B?\b"), lambda m: f"X M S {m.group(1)} {'gigabytes' if m.group(2).upper() == 'G' else 'megabytes'}"),  # type: ignore[arg-type]
    (re.compile(r"\bTPS\b"), "T P S"),
    (re.compile(r"\bMSPT\b"), "M S P T"),
    (re.compile(r"\bJVM\b"), "J V M"),
    (re.compile(r"\bRCON\b", re.IGNORECASE), "R con"),
    (re.compile(r"\bCPU\b"), "C P U"),
    (re.compile(r"\bGPU\b"), "G P U"),
    (re.compile(r"\bVRAM\b"), "V ram"),
    (re.compile(r"\bRAM\b"), "ram"),
    (re.compile(r"\bSSD\b"), "S S D"),
    (re.compile(r"\bAPI\b"), "A P I"),
    (re.compile(r"\bCLI\b"), "C L I"),
    (re.compile(r"\bGUI\b"), "G U I"),
    (re.compile(r"\bUI\b"), "U I"),
    (re.compile(r"\bURL\b"), "U R L"),
    (re.compile(r"\bSQLite\b", re.IGNORECASE), "sequel lite"),
    (re.compile(r"\bSQL\b"), "sequel"),
    (re.compile(r"\bJSON\b"), "jason"),
    (re.compile(r"\bSSE\b"), "S S E"),
    (re.compile(r"\bTTS\b"), "T T S"),
    (re.compile(r"\bSTT\b"), "S T T"),
    (re.compile(r"\bOAuth\b", re.IGNORECASE), "oh auth"),
    (re.compile(r"\bLMS\b"), "L M S"),
    (re.compile(r"\bPID\b"), "P I D"),
    (re.compile(r"\bRTF\b"), "R T F"),
    (re.compile(r"\bPCM\b"), "P C M"),
    (re.compile(r"\bWAV\b"), "wave"),
    (re.compile(r"\bPaperMC\b", re.IGNORECASE), "Paper M C"),
    (re.compile(r"\bNeoForge\b", re.IGNORECASE), "Neo Forge"),
]

_WIN_PATH_RE = re.compile(r"([A-Za-z]):\\([^\s,;\"'()<>]+)")
_POSIX_PATH_RE = re.compile(r"(?<!\w)(/(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+)")
_POSIX_ROUTE_RE = re.compile(r"(?<!\w)/(api/[A-Za-z0-9_./-]+)")
_URL_RE = re.compile(r"https?://([^\s)>]+)")
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_US_DATE_RE = re.compile(r"\b(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])/(\d{4})\b")
_TIME_12H_RE = re.compile(r"\b(1[0-2]|0?[1-9]):([0-5]\d)\s*(am|pm)\b", re.IGNORECASE)
_TIME_24H_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_VERSION_RE = re.compile(r"\bv(\d+)\.(\d+)(?:\.(\d+))?\b", re.IGNORECASE)
_HASH_NUM_RE = re.compile(r"#(\d+)\b")
_COMMA_NUM_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+)\b")
_CURRENCY_CENTS_RE = re.compile(r"\$(\d+)\.(\d{2})\b")
_CURRENCY_WHOLE_RE = re.compile(r"\$(\d+(?:\.\d+)?)\b")
_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(kHz|Hz|KB|MB|GB|TB|Mbps|ms|fps|mph|km/h|km|mi|kg|lbs|lb|%|°C|°F)\b",
    re.IGNORECASE,
)
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")

_MONTH_NAMES = [
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def _ordinal_day(day: int) -> str:
    if 11 <= (day % 100) <= 13:
        return f"{day}th"
    return f"{day}" + {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def _format_iso_date(match: re.Match[str]) -> str:
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return match.group(0)
    return f"{_MONTH_NAMES[month]} {_ordinal_day(day)}, {year}"


def _format_us_date(match: re.Match[str]) -> str:
    month, day, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return match.group(0)
    return f"{_MONTH_NAMES[month]} {_ordinal_day(day)}, {year}"


def _format_time_12h(match: re.Match[str]) -> str:
    hour = int(match.group(1))
    minute = int(match.group(2))
    ampm = match.group(3).upper()
    if minute == 0:
        return f"{hour} {ampm}"
    if minute < 10:
        return f"{hour} oh {minute} {ampm}"
    return f"{hour} {minute} {ampm}"


def _format_time_24h(match: re.Match[str]) -> str:
    hour = int(match.group(1))
    minute = int(match.group(2))
    ampm = "AM" if hour < 12 else "PM"
    h12 = hour % 12
    if h12 == 0:
        h12 = 12
    if minute == 0:
        return f"{h12} {ampm}"
    if minute < 10:
        return f"{h12} oh {minute} {ampm}"
    return f"{h12} {minute} {ampm}"


def _format_version(match: re.Match[str]) -> str:
    parts = [match.group(1), match.group(2)]
    if match.group(3) is not None:
        parts.append(match.group(3))
    return "version " + " point ".join(parts)


def _format_posix_path(match: re.Match[str]) -> str:
    full = match.group(1)
    trail = ""
    while full and full[-1] in ".?!":
        trail = full[-1] + trail
        full = full[:-1]
    raw = full.strip("/")
    parts = [p.replace("_", " ").replace(".", " dot ") for p in raw.split("/") if p]
    if len(parts) > 3:
        parts = [parts[0], *parts[-2:]]
    return "slash " + " slash ".join(parts) + trail

# Avoid splitting sentences on common abbreviations or decimals/extensions
_NON_SPLIT_ENDINGS = (
    "e.g.",
    "i.e.",
    "etc.",
    "vs.",
    "dr.",
    "mr.",
    "ms.",
    "st.",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".json",
    ".log",
    ".md",
    ".txt",
    ".jar",
    ".onnx",
)


def _format_unit(match: re.Match[str]) -> str:
    val = match.group(1)
    unit = match.group(2).lower()
    mapping = {
        "khz": "kilohertz",
        "hz": "hertz",
        "kb": "kilobytes",
        "mb": "megabytes",
        "gb": "gigabytes",
        "tb": "terabytes",
        "mbps": "megabits per second",
        "ms": "milliseconds",
        "fps": "frames per second",
        "mph": "miles per hour",
        "km/h": "kilometers per hour",
        "km": "kilometers",
        "mi": "miles",
        "kg": "kilograms",
        "lb": "pounds",
        "lbs": "pounds",
        "%": "percent",
        "°c": "degrees Celsius",
        "°f": "degrees Fahrenheit",
    }
    return f"{val} {mapping.get(unit, unit)}"


def _format_win_path(match: re.Match[str]) -> str:
    drive = match.group(1).upper()
    raw = match.group(2)
    trail = ""
    while raw and raw[-1] in ".?!":
        trail = raw[-1] + trail
        raw = raw[:-1]
    rest = raw.strip("\\/")
    parts = [p.replace("_", " ").replace(".", " dot ") for p in rest.split("\\") if p]
    if len(parts) > 3:
        parts = [parts[0], *parts[-2:]]
    return f"{drive} drive " + " ".join(parts) + trail


def _format_currency_cents(match: re.Match[str]) -> str:
    dollars = int(match.group(1))
    cents = int(match.group(2))
    d_word = "dollar" if dollars == 1 else "dollars"
    if cents == 0:
        return f"{dollars} {d_word}"
    c_word = "cent" if cents == 1 else "cents"
    return f"{dollars} {d_word} and {cents} {c_word}"


def normalize_for_speech(text: str) -> str:
    """Convert Baymax markdown/technical output into naturally pronounceable conversational prose."""
    if not text or not text.strip():
        return ""

    out = _CODE_BLOCK_RE.sub(" See the code block on screen. ", text)
    out = _MD_LINK_RE.sub(r"\1", out)
    out = _URL_RE.sub(lambda m: m.group(1).split("/")[0].replace(".", " dot "), out)
    out = _WIN_PATH_RE.sub(_format_win_path, out)
    out = _POSIX_ROUTE_RE.sub(
        lambda m: "slash " + m.group(1).replace("/", " slash ").replace("_", " "),
        out,
    )
    out = _POSIX_PATH_RE.sub(_format_posix_path, out)
    out = _ISO_DATE_RE.sub(_format_iso_date, out)
    out = _US_DATE_RE.sub(_format_us_date, out)
    out = _TIME_12H_RE.sub(_format_time_12h, out)
    out = _TIME_24H_RE.sub(_format_time_24h, out)
    out = _VERSION_RE.sub(_format_version, out)
    out = _HASH_NUM_RE.sub(r"number \1", out)
    out = _CURRENCY_CENTS_RE.sub(_format_currency_cents, out)
    out = _CURRENCY_WHOLE_RE.sub(lambda m: f"{m.group(1)} dollars", out)
    out = _COMMA_NUM_RE.sub(lambda m: m.group(1).replace(",", ""), out)
    out = _UNIT_RE.sub(_format_unit, out)

    for pattern, repl in _TERM_REPLACEMENTS:
        out = pattern.sub(repl, out)

    # Strip markdown decorators cleanly without removing spoken pauses
    out = re.sub(r"^#{1,6}\s*", "", out, flags=re.MULTILINE)
    out = re.sub(r"[*_~`]+", "", out)
    out = re.sub(r"\s*->\s*", " to ", out)
    out = re.sub(r"\s*&\s*", " and ", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


@dataclass
class PhraseChunk:
    seq: int
    display_text: str
    spoken_text: str
    display_start: int
    display_end: int
    prosody_hint: str  # "question" | "exclamation" | "clause" | "statement"


class PhraseStreamBuffer:
    """Incremental LLM token buffer that yields complete, natural speech phrases."""

    def __init__(self) -> None:
        self._full_display = ""
        self._emitted_cursor = 0
        self._seq = 0
        self._first_emitted = False

    def append(self, delta: str) -> List[PhraseChunk]:
        if not delta:
            return []
        self._full_display += delta
        return self._drain(final=False)

    def flush(self) -> List[PhraseChunk]:
        return self._drain(final=True)

    def _find_split_index(self, pending: str) -> Tuple[int, str] | None:
        # 1. Check newline boundary first
        nl = pending.find("\n")
        if nl >= 0 and pending[:nl].strip():
            return nl + 1, "statement"

        # 2. Check sentence terminal punctuation followed by whitespace (avoiding decimals/extensions)
        for m in re.finditer(r"([.!?]+)(\s+|$)", pending):
            end_pos = m.end()
            # Only flush on whitespace after punctuation during live streaming so decimals like 1.5 wait for next char
            if m.group(2) == "":
                continue
            prefix = pending[: m.start() + len(m.group(1))].lower()
            if any(prefix.endswith(abbr) for abbr in _NON_SPLIT_ENDINGS):
                continue
            # Avoid splitting decimals like "19. 8" or "v1.0 "
            if m.group(1) == "." and m.start() > 0 and pending[m.start() - 1].isdigit():
                # Digit followed by period + space *can* be a sentence end like "version 1. "
                pass
            candidate = pending[:end_pos].strip()
            if len(candidate) >= 6:
                hint = (
                    "question"
                    if "?" in m.group(1)
                    else ("exclamation" if "!" in m.group(1) else "statement")
                )
                return end_pos, hint

        # 3. For rapid first audio or very long sentences, split quickly on a natural clause boundary
        min_clause = 20 if not self._first_emitted else 82
        max_len = 76 if not self._first_emitted else 180
        if len(pending) >= min_clause:
            for m in re.finditer(r"([,;:]|\s—\s|\s-\s)\s+", pending):
                if m.end() >= min_clause:
                    return m.end(), "clause"

        # Hard safety cap for huge unpunctuated runs
        if len(pending) >= max_len:
            space_idx = pending.rfind(" ", 40, max_len)
            if space_idx > 20:
                return space_idx + 1, "clause"

        return None

    def _drain(self, final: bool) -> List[PhraseChunk]:
        chunks: List[PhraseChunk] = []
        while True:
            pending = self._full_display[self._emitted_cursor :]
            if not pending.strip():
                if final:
                    self._emitted_cursor = len(self._full_display)
                break

            found = self._find_split_index(pending)
            if found is not None:
                rel_end, hint = found
            elif final:
                rel_end = len(pending)
                hint = (
                    "question"
                    if pending.strip().endswith("?")
                    else ("exclamation" if pending.strip().endswith("!") else "statement")
                )
            else:
                break

            raw_slice = pending[:rel_end]
            display_start = self._emitted_cursor
            display_end = self._emitted_cursor + rel_end
            self._emitted_cursor = display_end

            clean_disp = raw_slice.strip()
            spoken = normalize_for_speech(clean_disp)
            if spoken:
                chunks.append(
                    PhraseChunk(
                        seq=self._seq,
                        display_text=clean_disp,
                        spoken_text=spoken,
                        display_start=display_start,
                        display_end=display_end,
                        prosody_hint=hint,
                    )
                )
                self._seq += 1
                self._first_emitted = True

        return chunks
