"""Local Silero VAD, audio resampling, and echo/interruption/follow-up text classifiers."""
from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from typing import Optional

import numpy as np

from backend.core.config import DATA_DIR, logger

VAD_MODEL_PATH = DATA_DIR / "models" / "wakeword" / "silero_vad.onnx"
SILERO_VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"


def resample_to_16k_mono(audio: np.ndarray, src_rate: int, src_channels: int = 1) -> np.ndarray:
    """Convert raw multi-channel float32 audio at arbitrary hardware sample rate to 16 kHz mono float32."""
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 2 and arr.shape[1] > 1:
        arr = np.mean(arr, axis=1)
    else:
        arr = arr.reshape(-1)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)

    src_rate = int(src_rate or 16000)
    if src_rate == 16000:
        return arr.astype(np.float32)

    if src_rate == 48000:
        # Crisp boxcar anti-alias decimation by 3x for standard 48kHz WASAPI digital mics
        usable = (len(arr) // 3) * 3
        if usable == 0:
            return np.zeros(0, dtype=np.float32)
        return arr[:usable].reshape(-1, 3).mean(axis=1).astype(np.float32)

    n_out = max(1, int(round(len(arr) * 16000.0 / src_rate)))
    x_old = np.arange(len(arr), dtype=np.float64)
    x_new = np.linspace(0, max(0, len(arr) - 1), n_out, dtype=np.float64)
    return np.interp(x_new, x_old, arr).astype(np.float32)


class LocalVoiceActivityDetector:
    """Lightweight CPU Silero VAD via sherpa-onnx with RMS fallback."""

    def __init__(self, threshold: float = 0.45) -> None:
        self._vad = None
        self._threshold = threshold
        self._buf = np.zeros(0, dtype=np.float32)
        self._init_vad()

    def _init_vad(self) -> None:
        try:
            import sherpa_onnx

            VAD_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
            if not VAD_MODEL_PATH.exists():
                logger.info("Downloading silero_vad.onnx for local VAD...")
                VAD_MODEL_PATH.write_bytes(urllib.request.urlopen(SILERO_VAD_URL, timeout=60).read())

            silero_cfg = sherpa_onnx.SileroVadModelConfig(
                model=str(VAD_MODEL_PATH),
                threshold=self._threshold,
                min_silence_duration=0.25,
                min_speech_duration=0.12,
                window_size=512,
            )
            cfg = sherpa_onnx.VadModelConfig(
                silero_vad=silero_cfg,
                sample_rate=16000,
                num_threads=1,
                provider="cpu",
            )
            self._vad = sherpa_onnx.VadModel.create(cfg)
        except Exception as exc:
            logger.debug(f"Silero VAD unavailable, using RMS VAD fallback: {exc}")
            self._vad = None

    def detect_speech(self, samples_16k: np.ndarray, rms_floor: float = 0.012) -> tuple[bool, float]:
        """Return (is_speech_now, rms_level) for 16kHz float32 audio chunk."""
        arr = np.asarray(samples_16k, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return False, 0.0

        rms = float(np.sqrt(np.mean(arr * arr)))
        if self._vad is None:
            return rms >= rms_floor, rms

        self._buf = np.concatenate([self._buf, arr])
        speech_hit = False
        win = 512
        while len(self._buf) >= win:
            frame = self._buf[:win]
            self._buf = self._buf[win:]
            if self._vad.is_speech(frame):
                speech_hit = True
        return speech_hit or (rms >= max(rms_floor * 2.5, 0.04)), rms

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
        if self._vad is not None:
            try:
                self._vad.reset()
            except Exception:
                pass


def strip_wake_prefix(transcript: str, wake_phrase: str = "Hey Baymax") -> str:
    """Remove leading wake phrase (e.g. 'Hey Baymax, check Minecraft' -> 'check Minecraft')."""
    text = (transcript or "").strip()
    if not text:
        return ""

    phrase_clean = re.sub(r"[^a-z0-9\s]", "", (wake_phrase or "Hey Baymax").lower()).strip()
    patterns = [
        r"^(?:hey|hi|ok(?:ay)?|yo)?[\s,.:;-]*bay\s*max[\s,.:;-]*",
    ]
    if phrase_clean and "baymax" not in phrase_clean:
        escaped = r"\s+".join(re.escape(w) for w in phrase_clean.split())
        patterns.insert(0, rf"^{escaped}[\s,.:;-]*")

    for pat in patterns:
        updated = re.sub(pat, "", text, flags=re.IGNORECASE).strip()
        if updated != text:
            return updated
    return text


def classify_interruption(transcript: str) -> Optional[str]:
    """Identify valid user barge-in phrases while Baymax is speaking."""
    norm = re.sub(r"[^a-z0-9\s]", " ", (transcript or "").lower()).strip()
    norm = " ".join(norm.split())
    if not norm:
        return None

    stop_exact = {
        "stop",
        "baymax stop",
        "hey baymax stop",
        "quiet",
        "be quiet",
        "cancel",
        "baymax cancel",
        "shut up",
        "hush",
    }
    if norm in stop_exact or re.match(r"^(?:hey\s+)?baymax\s+stop\b", norm):
        return "stop"
    if norm in {"never mind", "nevermind", "baymax never mind", "forget it"}:
        return "never_mind"
    return None


def classify_barge_in_intent(
    transcript: str,
    active_tts_text: str = "",
    wake_phrase: str = "Hey Baymax",
) -> tuple[str, Optional[str]]:
    """Classify an interruption utterance cleanly: ('echo'|'stop'|'never_mind'|'redirect', cleaned_prompt)."""
    raw = (transcript or "").strip()
    if not raw:
        return ("echo", None)
    if active_tts_text and is_playback_self_echo(raw, active_tts_text):
        return ("echo", None)

    simple = classify_interruption(raw)
    if simple == "stop":
        return ("stop", None)
    if simple == "never_mind":
        return ("never_mind", None)

    cleaned = strip_wake_prefix(raw, wake_phrase=wake_phrase)
    # Strip natural barge-in conversational bridges ('wait, actually...', 'hold on...')
    cleaned = re.sub(
        r"^(?:wait(?:,\s*|\s+)actually|actually|wait|hold\s+on|sorry)[\s,.:;-]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    if not cleaned:
        return ("stop", None)
    return ("redirect", cleaned)


def is_sleep_or_end_phrase(transcript: str) -> bool:
    """Identify follow-up ending commands ('Thanks, Baymax', 'That's all', 'Go to sleep', 'Stop listening')."""
    norm = re.sub(r"[^a-z0-9'\s]", " ", (transcript or "").lower()).strip()
    norm = " ".join(norm.split())
    if not norm:
        return False

    end_phrases = (
        "thanks baymax",
        "thank you baymax",
        "thanks, baymax",
        "that s all",
        "thats all",
        "that's all",
        "that is all",
        "go to sleep",
        "baymax go to sleep",
        "stop listening",
        "baymax stop listening",
        "you can go to sleep",
        "all done",
        "we re done",
        "we're done",
        "goodbye baymax",
        "bye baymax",
    )
    if norm in end_phrases:
        return True
    for p in ("thanks baymax", "thank you baymax", "that s all", "thats all", "go to sleep", "stop listening"):
        if norm.startswith(p) and len(norm) <= len(p) + 12:
            return True
    return False


class HighPassGainFilter:
    """Fast ~80Hz DC/fan-rumble blocker and configurable software input gain for 16kHz audio."""

    def __init__(self, alpha: float = 0.968) -> None:
        self._alpha = float(alpha)
        self._prev_x: float = 0.0
        self._prev_y: float = 0.0

    def process(self, samples_16k: np.ndarray, gain: float = 1.0, enable_filter: bool = True) -> np.ndarray:
        arr = np.asarray(samples_16k, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return arr

        if enable_filter:
            # Continuous 1st-order 80Hz IIR high-pass filter across blocks (zero chunk-boundary DC steps)
            out = np.empty_like(arr)
            prev_x = self._prev_x
            prev_y = self._prev_y
            a = self._alpha
            diffs = np.empty_like(arr)
            diffs[0] = float(arr[0]) - prev_x
            diffs[1:] = arr[1:] - arr[:-1]
            for idx in range(diffs.size):
                prev_y = a * prev_y + float(diffs[idx])
                out[idx] = prev_y
            self._prev_x = float(arr[-1])
            self._prev_y = prev_y
            arr = out

        clean_gain = max(0.3, min(3.0, float(gain)))
        if abs(clean_gain - 1.0) > 1e-3:
            arr = np.tanh(arr * clean_gain).astype(np.float32)
        else:
            arr = np.clip(arr, -1.0, 1.0).astype(np.float32)
        return arr


def is_playback_self_echo(transcript: str, active_tts_text: str) -> bool:
    """Detect when transcribed speaker leakage merely mirrors Baymax's own active TTS output."""
    t_words = [w for w in re.sub(r"[^a-z0-9\s]", " ", (transcript or "").lower()).split() if w]
    tts_words = [w for w in re.sub(r"[^a-z0-9\s]", " ", (active_tts_text or "").lower()).split() if w]
    if len(t_words) < 2 or not tts_words:
        return False

    # Never suppress explicit short interruption commands unless the exact phrase was actually just spoken verbatim
    if classify_interruption(transcript) is not None:
        return " ".join(t_words) in " ".join(tts_words)

    tts_set = set(tts_words)
    overlap = sum(1 for w in t_words if w in tts_set)
    ratio = overlap / max(1, len(t_words))
    return ratio >= 0.65
