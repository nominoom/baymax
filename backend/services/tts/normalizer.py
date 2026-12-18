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
_POSIX_ROUTE_RE = re.compile(r"(?<!\w)/(api/[A-Za-z0-9_./-]+)")
_URL_RE = re.compile(r"https?://([^\s)>]+)")
_CURRENCY_CENTS_RE = re.compile(r"\$(\d+)\.(\d{2})\b")
_CURRENCY_WHOLE_RE = re.compile(r"\$(\d+(?:\.\d+)?)\b")
_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kHz|Hz|MB|GB|TB|ms|fps|%|°C)\b", re.IGNORECASE)
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")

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
        "mb": "megabytes",
        "gb": "gigabytes",
        "tb": "terabytes",
        "ms": "milliseconds",
        "fps": "frames per second",
        "%": "percent",
        "°c": "degrees Celsius",
    }
    return f"{val} {mapping.get(unit, unit)}"


def _format_win_path(match: re.Match[str]) -> str:
    drive = match.group(1).upper()
    rest = match.group(2).strip("\\/")
    parts = [p.replace("_", " ").replace(".", " dot ") for p in rest.split("\\") if p]
    if len(parts) > 3:
        parts = [parts[0], *parts[-2:]]
    return f"{drive} drive " + " ".join(parts)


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
    out = _CURRENCY_CENTS_RE.sub(_format_currency_cents, out)
    out = _CURRENCY_WHOLE_RE.sub(lambda m: f"{m.group(1)} dollars", out)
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
