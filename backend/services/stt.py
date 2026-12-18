"""Lazy-loaded local Whisper speech-to-text service optimized for CPU execution."""
import asyncio
import os
import tempfile
import time
import weakref
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np

from backend.core.config import DATA_DIR, logger

WHISPER_CACHE_DIR = DATA_DIR / "models" / "whisper"
WHISPER_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _register_windows_runtime_dlls() -> None:
    """Ensure Windows C++ runtime DLL directories (e.g., msvcp140.dll) are discoverable by ctranslate2."""
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return

    candidate_dirs = [
        Path(r"C:\Users\stnoo\AppData\Local\Programs\Eclipse Adoptium\jdk-25.0.5.8-hotspot\bin"),
        Path(r"C:\Users\stnoo\AppData\Local\Programs\Ollama\lib\ollama\vulkan"),
    ]
    for path_entry in os.environ.get("PATH", "").split(os.pathsep):
        if path_entry:
            candidate_dirs.append(Path(path_entry))

    for directory in candidate_dirs:
        try:
            if directory.is_dir() and (directory / "msvcp140.dll").exists():
                os.add_dll_directory(str(directory))
        except Exception:
            continue


_register_windows_runtime_dlls()


DEFAULT_STT_MODEL = "distil-small.en"
DEFAULT_STT_PROMPT = (
    "Baymax, Hey Baymax, Minecraft server, TPS, MSPT, RCON, JVM, Canvas, Chrome, PowerShell."
)
_DYNAMIC_PROMPT_TTL_S = 3600.0


def build_dynamic_stt_prompt(db: Any = None, max_chars: int = 420) -> str:
    """Build a dynamic Whisper initial_prompt from Canvas courses, cached calendar titles,
    contacts, and project memories so domain names transcribe accurately."""
    terms: list[str] = [
        "Baymax",
        "Hey Baymax",
        "Minecraft",
        "TPS",
        "MSPT",
        "RCON",
        "Canvas",
        "PowerShell",
    ]
    seen = {t.lower() for t in terms}

    def _add(term: str) -> None:
        clean = " ".join(str(term or "").split()).strip(" ,.;:")
        if not clean or len(clean) < 2 or len(clean) > 48:
            return
        if clean.lower() not in seen:
            seen.add(clean.lower())
            terms.append(clean)

    # 1. Cached Google Calendar event titles (no network call)
    try:
        from backend.agents.context import _CALENDAR_CTX_CACHE

        for ev in (_CALENDAR_CTX_CACHE.get("events") or [])[:8]:
            if isinstance(ev, dict):
                _add(ev.get("summary") or "")
                for att in (ev.get("attendees") or [])[:3]:
                    if isinstance(att, str) and "@" in att:
                        _add(att.split("@", 1)[0].replace(".", " "))
    except Exception:
        pass

    # 2. Canvas course names + project/academic memories from SQLite
    own_session = False
    try:
        if db is None:
            from backend.db.database import SessionLocal

            db = SessionLocal()
            own_session = True
        import json as _json
        from backend.db.database import IntegrationSnapshot, MemoryRecord

        snap = (
            db.query(IntegrationSnapshot)
            .filter(IntegrationSnapshot.id == "canvas_lms:academic_overview")
            .first()
        )
        if snap and snap.payload_json:
            payload = _json.loads(snap.payload_json)
            raw_courses = payload.get("courses") or []
            courses = list(raw_courses.values()) if isinstance(raw_courses, dict) else list(raw_courses)
            for c in courses[:8]:
                if isinstance(c, dict):
                    _add(c.get("course_code") or "")
                    _add(c.get("name") or "")

        mems = (
            db.query(MemoryRecord)
            .filter(
                MemoryRecord.approved == True,
                MemoryRecord.superseded_by.is_(None),
                MemoryRecord.category.in_(["projects", "academic", "technical"]),
            )
            .order_by(MemoryRecord.importance.desc())
            .limit(8)
            .all()
        )
        for m in mems:
            snippet = (m.content or "").split(".")[0][:42]
            _add(snippet)
    except Exception:
        pass
    finally:
        if own_session and db is not None:
            try:
                db.close()
            except Exception:
                pass

    prompt = ", ".join(terms)
    return prompt[:max_chars].rstrip(", ") + "."


def _normalize_quiet_pcm(audio_np: np.ndarray) -> np.ndarray:
    """Gently lift quiet microphone recordings before Whisper without distorting normal speech or amplifying pure silence."""
    arr = np.asarray(audio_np, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    peak = float(np.max(np.abs(arr)))
    if 0.001 <= peak < 0.25:
        gain = min(12.0, 0.35 / peak)
        return np.clip(arr * gain, -1.0, 1.0).astype(np.float32)
    return arr


def _decode_audio_to_16k_mono_float32(file_path: str) -> tuple[np.ndarray, float]:
    """Decode any browser audio container (webm/opus, ogg, wav, mp3) to 16kHz mono float32 via PyAV."""
    import av

    resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
    chunks: list[np.ndarray] = []

    with av.open(file_path) as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise ValueError("No audio stream found in recording.")
        stream = audio_streams[0]

        for frame in container.decode(stream):
            resampled_frames = resampler.resample(frame)
            if not isinstance(resampled_frames, list):
                resampled_frames = [resampled_frames]
            for rf in resampled_frames:
                arr = rf.to_ndarray()
                chunks.append(arr.reshape(-1))

        # Flush resampler buffer
        flushed = resampler.resample(None)
        if flushed:
            if not isinstance(flushed, list):
                flushed = [flushed]
            for rf in flushed:
                arr = rf.to_ndarray()
                chunks.append(arr.reshape(-1))

    if not chunks:
        return np.zeros(0, dtype=np.float32), 0.0

    audio = np.concatenate(chunks).astype(np.float32)
    duration_s = len(audio) / 16000.0
    return audio, duration_s


class LocalWhisperSTT:
    """CPU-optimized local speech recognition using faster-whisper (lazy-loaded on demand)."""

    def __init__(self) -> None:
        self._model = None
        self._loaded_model_size: Optional[str] = None
        self._locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
        self._last_error: Optional[str] = None
        self._dynamic_prompt: str = DEFAULT_STT_PROMPT
        self._dynamic_prompt_ts: float = 0.0

    def get_initial_prompt(self, db: Any = None, force_refresh: bool = False) -> str:
        """Return hourly-refreshed dynamic Whisper initial_prompt."""
        now = time.monotonic()
        if force_refresh or self._dynamic_prompt_ts <= 0.0 or (now - self._dynamic_prompt_ts) >= _DYNAMIC_PROMPT_TTL_S:
            try:
                self._dynamic_prompt = build_dynamic_stt_prompt(db=db)
                self._dynamic_prompt_ts = now
            except Exception:
                self._dynamic_prompt = DEFAULT_STT_PROMPT
        return self._dynamic_prompt

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lk = self._locks.get(loop)
        if lk is None:
            lk = asyncio.Lock()
            self._locks[loop] = lk
        return lk

    def get_status(self, configured_enabled: bool, configured_model: str) -> Dict[str, Any]:
        available = False
        try:
            _register_windows_runtime_dlls()
            import faster_whisper  # noqa: F401
            available = True
        except Exception as exc:
            available = False
            if not self._last_error:
                self._last_error = str(exc)

        return {
            "enabled": configured_enabled,
            "available": available,
            "engine": "faster-whisper (int8 CPU)",
            "configured_model": configured_model,
            "loaded": self._model is not None,
            "loaded_model": self._loaded_model_size,
            "last_error": self._last_error,
        }

    def _load_model_sync(self, model_size: str):
        _register_windows_runtime_dlls()
        from faster_whisper import WhisperModel

        if self._model is not None and self._loaded_model_size == model_size:
            return self._model

        logger.info(f"Loading local Whisper STT model '{model_size}' (int8 CPU, 4 threads)...")
        self._model = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            cpu_threads=4,
            download_root=str(WHISPER_CACHE_DIR),
        )
        self._loaded_model_size = model_size
        self._last_error = None
        logger.info(f"Whisper STT model '{model_size}' ready.")
        return self._model

    def _can_use_vad(self) -> bool:
        try:
            import onnxruntime  # noqa: F401
            return True
        except Exception:
            return False

    def _transcribe_file_sync(self, file_path: str, model_size: str) -> Dict[str, Any]:
        start = time.perf_counter()
        audio_np, decoded_duration_s = _decode_audio_to_16k_mono_float32(file_path)
        if audio_np.size == 0:
            return {
                "text": "",
                "language": "en",
                "language_probability": 0.0,
                "audio_duration_s": 0.0,
                "transcription_duration_ms": int((time.perf_counter() - start) * 1000),
                "model": model_size,
                "engine": "faster-whisper",
            }

        model = self._load_model_sync(model_size)
        return self._transcribe_np_sync(audio_np, decoded_duration_s, model, model_size, start)

    def _transcribe_np_sync(
        self,
        audio_np: np.ndarray,
        duration_s: float,
        model: Any,
        model_size: str,
        start_perf: float,
        use_vad: bool = True,
        fast: bool = False,
    ) -> Dict[str, Any]:
        if audio_np.size == 0:
            return {
                "text": "",
                "language": "en",
                "language_probability": 0.0,
                "audio_duration_s": round(duration_s, 2),
                "transcription_duration_ms": int((time.perf_counter() - start_perf) * 1000),
                "model": model_size,
                "engine": "faster-whisper",
            }
        prepared = _normalize_quiet_pcm(audio_np)
        kwargs: Dict[str, Any] = {
            "beam_size": 1 if fast else 2,
            "language": "en",
            "condition_on_previous_text": False,
            "no_speech_threshold": 0.55,
            "compression_ratio_threshold": 2.2,
            "initial_prompt": self.get_initial_prompt(),
        }
        if use_vad and self._can_use_vad():
            kwargs["vad_filter"] = True
            kwargs["vad_parameters"] = {"min_silence_duration_ms": 280}

        segments, info = model.transcribe(prepared, **kwargs)
        text_parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        transcript = " ".join(text_parts).strip()
        duration_ms = int((time.perf_counter() - start_perf) * 1000)
        return {
            "text": transcript,
            "language": getattr(info, "language", "en"),
            "language_probability": round(getattr(info, "language_probability", 0.0), 3),
            "audio_duration_s": round(duration_s, 2),
            "transcription_duration_ms": duration_ms,
            "model": model_size,
            "engine": "faster-whisper",
        }

    async def transcribe_pcm_float32(
        self,
        audio_16k: np.ndarray,
        model_size: str = DEFAULT_STT_MODEL,
        use_vad: bool = False,
        fast: bool = False,
    ) -> Dict[str, Any]:
        """Transcribe an in-memory 16kHz mono float32 array without writing any audio to disk."""
        if audio_16k is None or audio_16k.size == 0:
            return {
                "text": "",
                "language": "en",
                "language_probability": 0.0,
                "audio_duration_s": 0.0,
                "transcription_duration_ms": 0,
                "model": model_size,
                "engine": "faster-whisper",
            }
        arr = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
        duration_s = float(len(arr)) / 16000.0
        async with self._get_lock():
            start = time.perf_counter()
            model = self._load_model_sync(model_size)
            result = await asyncio.to_thread(
                self._transcribe_np_sync,
                arr,
                duration_s,
                model,
                model_size,
                start,
                use_vad,
                fast,
            )
            self._last_error = None
            return result

    async def transcribe_bytes(
        self,
        audio_bytes: bytes,
        filename: str = "recording.webm",
        model_size: str = DEFAULT_STT_MODEL,
    ) -> Dict[str, Any]:
        """Transcribe ephemeral audio bytes in memory/temp file and immediately delete the temp file."""
        if not audio_bytes:
            raise ValueError("Audio payload is empty.")

        suffix = Path(filename).suffix or ".webm"
        tmp_path: Optional[str] = None
        async with self._get_lock():
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(audio_bytes)
                    tmp_path = tmp.name

                result = await asyncio.to_thread(self._transcribe_file_sync, tmp_path, model_size)
                self._last_error = None
                return result
            except Exception as exc:
                self._last_error = str(exc)
                logger.error(f"Speech-to-text transcription error: {exc}")
                raise
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except Exception:
                        pass


stt_service = LocalWhisperSTT()
