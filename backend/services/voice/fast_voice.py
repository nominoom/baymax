"""Fast hands-free voice helpers: Headless streaming TTS, latency-masking AckBank,
hands-free voice approval parsing, adaptive endpointing, and rolling p50/p95 latency metrics."""
from __future__ import annotations

import asyncio
import collections
import re
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import numpy as np

from backend.core.config import logger
from backend.services.tts.engines import TARGET_SAMPLE_RATE
from backend.services.tts.pipeline import tts_service

# ---------------------------------------------------------------------------
# 1. Pre-Synthesized Latency-Masking Acknowledgments
# ---------------------------------------------------------------------------

GENERIC_ACKS: Tuple[str, ...] = (
    "Let me check.",
    "One sec.",
    "Just a moment.",
    "Checking on that.",
)

TOOL_SPECIFIC_ACKS: Dict[str, Tuple[str, ...]] = {
    "calendar": ("Looking at your calendar.", "Checking your schedule."),
    "gmail": ("Checking your email.", "Looking at your inbox."),
    "canvas": ("Checking Canvas.", "Looking up your courses."),
    "minecraft": ("Checking the Minecraft server.",),
    "files": ("Looking through your files.",),
    "drive": ("Checking your Google Drive.",),
    "weather": ("Checking the weather.",),
}

ALL_ACK_PHRASES: Tuple[str, ...] = GENERIC_ACKS + tuple(
    p for variants in TOOL_SPECIFIC_ACKS.values() for p in variants
)


class AckBank:
    """Caches pre-synthesized short acknowledgment PCM buffers, avoids back-to-back repeats."""

    def __init__(self) -> None:
        self._pcm_cache: Dict[str, Tuple[np.ndarray, int]] = {}
        self._last_phrase: Optional[str] = None
        self._warmed: bool = False

    def choose_phrase(self, tool_id: Optional[str] = None) -> str:
        """Select a short ack phrase (tool-specific when available) and never repeat back-to-back."""
        pool: List[str] = []
        if tool_id:
            prefix = tool_id.split(".", 1)[0].strip().lower()
            if prefix in TOOL_SPECIFIC_ACKS:
                pool.extend(TOOL_SPECIFIC_ACKS[prefix])
        pool.extend(GENERIC_ACKS)

        candidates = [p for p in pool if p != self._last_phrase]
        chosen = candidates[0] if candidates else pool[0]
        self._last_phrase = chosen
        return chosen

    async def warm_cache(self, cfg: Dict[str, Any]) -> int:
        """Pre-synthesize and cache all ack variants at startup."""
        if not cfg.get("enabled", True) or cfg.get("engine") == "browser":
            return 0
        count = 0
        for phrase in ALL_ACK_PHRASES:
            if phrase in self._pcm_cache:
                count += 1
                continue
            try:
                res = await tts_service.synthesize_one_shot(phrase, cfg)
                arr = np.frombuffer(res.pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                if arr.size > 0:
                    self._pcm_cache[phrase] = (arr, res.sample_rate or TARGET_SAMPLE_RATE)
                    count += 1
            except Exception as exc:
                logger.debug(f"Ack warmup skipped for '{phrase}': {exc}")
                break
        self._warmed = count > 0
        return count

    async def get_pcm(self, phrase: str, cfg: Dict[str, Any]) -> Optional[Tuple[np.ndarray, int]]:
        if phrase in self._pcm_cache:
            return self._pcm_cache[phrase]
        try:
            res = await tts_service.synthesize_one_shot(phrase, cfg)
            arr = np.frombuffer(res.pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            if arr.size > 0:
                entry = (arr, res.sample_rate or TARGET_SAMPLE_RATE)
                self._pcm_cache[phrase] = entry
                return entry
        except Exception as exc:
            logger.debug(f"Ack synthesis failed for '{phrase}': {exc}")
        return None


# ---------------------------------------------------------------------------
# 2. Shared Headless Streaming TTS Player (PhraseStreamBuffer -> Queue -> Speaker)
# ---------------------------------------------------------------------------

def _default_play_chunk_sync(
    arr: np.ndarray,
    sample_rate: int,
    is_cancelled: Callable[[], bool],
) -> None:
    import sounddevice as sd

    if arr.size == 0 or is_cancelled():
        return
    sd.play(arr, samplerate=sample_rate, blocking=False)
    dur_s = len(arr) / float(sample_rate or TARGET_SAMPLE_RATE)
    start_t = time.monotonic()
    while (time.monotonic() - start_t) < dur_s:
        if is_cancelled():
            sd.stop()
            return
        time.sleep(0.02)
    sd.stop()


class HeadlessTTSStreamer:
    """Streams LLM tokens through tts_service.create_session (PhraseStreamBuffer -> synthesize)
    and plays completed phrases through a bounded queue to host speakers with instant barge-in cancellation."""

    def __init__(
        self,
        cfg: Dict[str, Any],
        utterance_id: str,
        on_first_audio: Optional[Callable[[], None]] = None,
        on_phrase_played: Optional[Callable[[str], None]] = None,
        play_fn: Optional[Callable[[np.ndarray, int, Callable[[], bool]], None]] = None,
        max_queue_size: int = 4,
    ) -> None:
        self.cfg = dict(cfg)
        self.utterance_id = utterance_id
        self._on_first_audio = on_first_audio
        self._on_phrase_played = on_phrase_played
        self._play_fn = play_fn or _default_play_chunk_sync
        self._queue: asyncio.Queue[Optional[Tuple[np.ndarray, int, str]]] = asyncio.Queue(maxsize=max_queue_size)
        self._cancelled = False
        self._first_audio_fired = False
        self._session = tts_service.create_session(utterance_id, self.cfg)
        self._synth_task: Optional[asyncio.Task[None]] = None
        self._play_task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        self._synth_task = asyncio.create_task(self._pump_synthesis())
        self._play_task = asyncio.create_task(self._pump_playback())

    async def append_token(self, delta: str) -> None:
        if not self._cancelled and delta:
            await self._session.append_token(delta)

    async def finish(self) -> None:
        if not self._cancelled:
            await self._session.finish_input()
        if self._synth_task:
            await asyncio.gather(self._synth_task, return_exceptions=True)
        if self._play_task:
            await asyncio.gather(self._play_task, return_exceptions=True)
        tts_service.remove_session(self.utterance_id)

    def cancel(self, reason: str = "Barge-in") -> None:
        self._cancelled = True
        self._session.cancel(reason)
        tts_service.remove_session(self.utterance_id)
        # Drain bounded queue immediately
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        if self._synth_task and not self._synth_task.done():
            self._synth_task.cancel()
        if self._play_task and not self._play_task.done():
            self._play_task.cancel()

    async def _pump_synthesis(self) -> None:
        try:
            async for ev in self._session.events():
                if self._cancelled:
                    break
                if ev.get("type") == "audio_chunk":
                    pcm = ev.get("pcm16_bytes") or b""
                    if not pcm:
                        continue
                    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                    sr = int(ev.get("sample_rate") or TARGET_SAMPLE_RATE)
                    disp = str(ev.get("display_text") or "")
                    await self._queue.put((arr, sr, disp))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(f"Headless synthesis pump stopped: {exc}")
        finally:
            try:
                await self._queue.put(None)
            except Exception:
                pass

    async def _pump_playback(self) -> None:
        try:
            while not self._cancelled:
                item = await self._queue.get()
                if item is None or self._cancelled:
                    break
                arr, sr, disp = item
                if not self._first_audio_fired:
                    self._first_audio_fired = True
                    if self._on_first_audio:
                        self._on_first_audio()
                if self._on_phrase_played and disp:
                    self._on_phrase_played(disp)
                await asyncio.to_thread(self._play_fn, arr, sr, lambda: self._cancelled)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(f"Headless playback pump stopped: {exc}")


# ---------------------------------------------------------------------------
# 3. Hands-Free Voice Approvals (Strict Affirmative + Destructive Guard)
# ---------------------------------------------------------------------------

DESTRUCTIVE_TOOL_IDS = frozenset(
    {
        "files.recycle",
        "windows.terminate_process",
        "minecraft.control_server",
        "memory.forget",
        "notes.delete",
        "calendar.delete_event",
    }
)

_EXPLICIT_YES_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|approve|approved|confirm|confirmed|go ahead|do it|send it|sounds good|ok do it|okay do it|yes please|please do|proceed)[\s!.,?]*$",
    re.IGNORECASE,
)
_EXPLICIT_NO_RE = re.compile(
    r"^(?:no|nope|nah|cancel|reject|stop|don't|do not|never mind|abort|deny|no thanks|don't do it)[\s!.,?]*$",
    re.IGNORECASE,
)


def is_destructive_approval(approval: Dict[str, Any]) -> bool:
    """Return True if the pending approval is a destructive/process/lifecycle operation."""
    tid = str(approval.get("tool_id") or "").strip().lower()
    if tid in DESTRUCTIVE_TOOL_IDS:
        return True
    if tid == "windows.run_command":
        return True
    if tid == "minecraft.run_command":
        cmd = str((approval.get("parameters") or {}).get("command") or "").strip().lower().lstrip("/")
        if any(cmd.startswith(d) for d in ("stop", "ban", "kick", "op ", "deop ", "kill ")):
            return True
    return False


def parse_voice_approval_decision(transcript: str) -> str:
    """Parse a spoken yes/no/cancel response.

    Requires an explicit affirmative to return 'approve'.
    Treats explicit negatives AND anything ambiguous as 'reject' (fail-safe).
    """
    clean = " ".join((transcript or "").strip().split())
    if not clean:
        return "reject"
    if _EXPLICIT_NO_RE.match(clean):
        return "reject"
    if _EXPLICIT_YES_RE.match(clean):
        return "approve"
    # Ambiguous utterances fail safe to reject!
    return "reject"


def summarize_approval_for_voice(approval: Dict[str, Any]) -> str:
    """Format a concise one-sentence spoken summary of exactly what a pending Protected action will do."""
    tid = str(approval.get("tool_id") or "")
    params = approval.get("parameters") or {}
    tname = str(approval.get("tool_name") or tid)

    if tid in ("gmail.send_message", "gmail.send_draft"):
        to = str(params.get("to") or "the recipient").strip()
        subj = str(params.get("subject") or "").strip()
        if subj:
            return f"I'll send the email '{subj}' to {to} — okay?"
        return f"I'll send this email to {to} — okay?"
    if tid == "gmail.create_draft":
        to = str(params.get("to") or "the recipient").strip()
        return f"I'll create a Gmail draft to {to} — okay?"
    if tid == "calendar.create_event":
        title = str(params.get("title") or "a calendar event").strip()
        return f"I'll add '{title}' to your calendar — okay?"
    if tid == "calendar.update_event":
        title = str(params.get("title") or "that calendar event").strip()
        return f"I'll update '{title}' on your calendar — okay?"
    if tid == "calendar.delete_event":
        return "I'll cancel that calendar event — okay?"
    if tid == "files.write_or_edit":
        path = str(params.get("path") or "that file").split("\\")[-1]
        return f"I'll edit {path} — okay?"
    if tid == "files.recycle":
        path = str(params.get("path") or "that file").split("\\")[-1]
        return f"I'll move {path} to the Recycle Bin — okay?"
    if tid == "drive.create_document":
        title = str(params.get("title") or "a new document").strip()
        return f"I'll create the Google Doc '{title}' — okay?"
    if tid == "drive.append_to_document":
        return "I'll append those notes to your Google Drive document — okay?"
    if tid == "tools.undo_last":
        return "I'll undo the last action — okay?"
    if tid == "memory.forget":
        return "I'll permanently delete that memory — okay?"
    return f"I'll run {tname} — okay?"


# ---------------------------------------------------------------------------
# 4. Adaptive End-of-Speech Silence Window
# ---------------------------------------------------------------------------

_MID_CLAUSE_TAIL_RE = re.compile(
    r"\b(?:and|or|but|so|because|if|when|while|that|which|to|for|with|about|from|into|at|on|in|the|a|an|my|your)\s*$",
    re.IGNORECASE,
)


def compute_adaptive_silence_s(
    base_silence_ms: int,
    speech_ms: int,
    partial_text: str = "",
) -> float:
    """Compute an adaptive trailing silence window in seconds:
    - Shorter (~0.35s) for crisp short commands
    - Longer (~0.95s-1.2s) when speech is longer or ends mid-clause.
    """
    base_s = max(0.30, min(1.50, (base_silence_ms or 520) / 1000.0))
    if partial_text and _MID_CLAUSE_TAIL_RE.search(partial_text.strip()):
        return min(1.35, max(base_s + 0.40, 0.95))
    if speech_ms < 1400:
        return max(0.32, min(base_s, 0.40))
    if speech_ms > 4500:
        return min(1.15, base_s + 0.25)
    return base_s


# ---------------------------------------------------------------------------
# 5. Rolling p50 / p95 Per-Stage Latency Metrics
# ---------------------------------------------------------------------------

TRACKED_LATENCY_STAGES: Tuple[str, ...] = (
    "endpointing_ms",
    "stt_ms",
    "router_ms",
    "ai_ttft_ms",
    "tool_ms",
    "tts_first_audio_ms",
    "time_to_first_audio_ms",
)


class RollingLatencyTracker:
    """Tracks rolling p50/p95 latency percentiles over the last N voice turns per stage."""

    def __init__(self, maxlen: int = 50) -> None:
        self._samples: Dict[str, Deque[float]] = {
            stage: collections.deque(maxlen=maxlen) for stage in TRACKED_LATENCY_STAGES
        }

    def record(self, stage: str, value_ms: Optional[float]) -> None:
        if value_ms is None or value_ms < 0:
            return
        if stage not in self._samples:
            self._samples[stage] = collections.deque(maxlen=50)
        self._samples[stage].append(float(value_ms))

    def summary(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for stage, dq in self._samples.items():
            if not dq:
                out[stage] = {"p50": None, "p95": None, "count": 0}
                continue
            arr = np.asarray(list(dq), dtype=np.float64)
            out[stage] = {
                "p50": round(float(np.percentile(arr, 50)), 1),
                "p95": round(float(np.percentile(arr, 95)), 1),
                "count": len(dq),
            }
        return out
