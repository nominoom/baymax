"""Real-Time Streaming TTS Pipeline with Lookahead Queue, Auto-Fallback & Benchmarking."""
import asyncio
import concurrent.futures
import contextlib
import io
import json
import time
import wave
from typing import Any, AsyncGenerator, Dict, List, Optional

import psutil
from sqlalchemy.orm import Session

from backend.core.config import logger
from backend.db.database import AppSetting
from backend.services.system_monitor import _probe_gpu_telemetry
from backend.services.tts.engines import (
    TARGET_SAMPLE_RATE,
    BaseTTSEngine,
    KokoroTTSEngine,
    PiperTTSEngine,
    SynthesisResult,
)
from backend.services.tts.normalizer import PhraseChunk, PhraseStreamBuffer, normalize_for_speech


def pcm16_to_wav_bytes(pcm16_bytes: bytes, sample_rate: int = TARGET_SAMPLE_RATE, channels: int = 1) -> bytes:
    """Wrap raw PCM16 mono bytes in a standard RIFF WAV container for saved/one-shot responses."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16_bytes)
    return buf.getvalue()


class StreamingTTSSession:
    """Manages incremental token buffering, lookahead CPU synthesis, and instant cancellation."""

    def __init__(
        self,
        utterance_id: str,
        manager: "BaymaxTTSManager",
        config: Dict[str, Any],
    ) -> None:
        self.utterance_id = utterance_id
        self.manager = manager
        self.config = config
        self.buffer = PhraseStreamBuffer()
        self.cancelled = asyncio.Event()
        self._phrase_queue: asyncio.Queue[Optional[PhraseChunk]] = asyncio.Queue()
        self._out_queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue(maxsize=3)
        self._worker_task: Optional[asyncio.Task[None]] = None
        self._started_at = time.perf_counter()
        self._first_audio_ms: Optional[int] = None
        self._total_audio_s = 0.0
        self._rtfs: List[float] = []

    def start(self) -> None:
        if self._worker_task is None:
            self._worker_task = asyncio.create_task(self._synthesis_worker())

    async def append_token(self, delta: str) -> None:
        if self.cancelled.is_set() or not delta:
            return
        for phrase in self.buffer.append(delta):
            await self._phrase_queue.put(phrase)

    async def finish_input(self) -> None:
        if self.cancelled.is_set():
            await self._phrase_queue.put(None)
            return
        for phrase in self.buffer.flush():
            await self._phrase_queue.put(phrase)
        await self._phrase_queue.put(None)

    def cancel(self, reason: str = "Interrupted by user") -> None:
        if self.cancelled.is_set():
            return
        self.cancelled.set()
        # Drain queued pending phrases immediately so no extra synthesis starts
        while not self._phrase_queue.empty():
            try:
                self._phrase_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            self._phrase_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        while not self._out_queue.empty():
            try:
                self._out_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            self._out_queue.put_nowait(
                {"type": "audio_cancelled", "utterance_id": self.utterance_id, "reason": reason}
            )
            self._out_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    async def _synthesis_worker(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while not self.cancelled.is_set():
                phrase = await self._phrase_queue.get()
                if phrase is None or self.cancelled.is_set():
                    break

                result = await loop.run_in_executor(
                    self.manager._executor,
                    self.manager._synthesize_with_fallback_sync,
                    phrase.spoken_text,
                    self.config,
                    phrase.prosody_hint,
                )

                if self.cancelled.is_set():
                    break

                if self._first_audio_ms is None:
                    self._first_audio_ms = int((time.perf_counter() - self._started_at) * 1000)

                self._total_audio_s += result.duration_s
                if result.rtf > 0:
                    self._rtfs.append(result.rtf)

                await self._out_queue.put(
                    {
                        "type": "audio_chunk",
                        "utterance_id": self.utterance_id,
                        "seq": phrase.seq,
                        "display_text": phrase.display_text,
                        "spoken_text": phrase.spoken_text,
                        "display_start": phrase.display_start,
                        "display_end": phrase.display_end,
                        "prosody_hint": phrase.prosody_hint,
                        "sample_rate": result.sample_rate,
                        "channels": result.channels,
                        "sample_format": "pcm_s16le",
                        "duration_s": result.duration_s,
                        "synth_ms": result.synth_ms,
                        "rtf": result.rtf,
                        "engine": result.engine_name,
                        "voice": result.voice,
                        "pcm16_bytes": result.pcm16_bytes,
                    }
                )

            if not self.cancelled.is_set():
                avg_rtf = round(sum(self._rtfs) / len(self._rtfs), 3) if self._rtfs else 0.0
                await self._out_queue.put(
                    {
                        "type": "audio_end",
                        "utterance_id": self.utterance_id,
                        "first_audio_latency_ms": self._first_audio_ms,
                        "total_audio_s": round(self._total_audio_s, 3),
                        "avg_rtf": avg_rtf,
                    }
                )
        except Exception as exc:
            logger.warning(f"TTS streaming session error: {exc}")
            await self._out_queue.put(
                {"type": "audio_error", "utterance_id": self.utterance_id, "error": str(exc)}
            )
        finally:
            await self._out_queue.put(None)

    async def events(self) -> AsyncGenerator[Dict[str, Any], None]:
        self.start()
        try:
            while True:
                item = await self._out_queue.get()
                if item is None:
                    break
                yield item
        finally:
            if self._worker_task and not self._worker_task.done():
                self._worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._worker_task


class BaymaxTTSManager:
    """Singleton local neural TTS orchestrator supporting hot-swappable engines."""

    def __init__(self) -> None:
        self.engines: Dict[str, BaseTTSEngine] = {
            "kokoro": KokoroTTSEngine(),
            "piper": PiperTTSEngine(),
        }
        # Single worker serializes ONNX CPU synthesis cleanly alongside Minecraft
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="baymax_tts")
        self._sessions: Dict[str, StreamingTTSSession] = {}
        self._slow_kokoro_streak = 0
        self._fallback_active = False
        self._fallback_reason: Optional[str] = None
        self._last_metrics: Dict[str, Any] = {}
        self._last_benchmark: Optional[Dict[str, Any]] = None

    def read_config(self, db: Session) -> Dict[str, Any]:
        def _get(k: str, default: Any) -> Any:
            row = db.query(AppSetting).filter(AppSetting.key == k).first()
            if not row:
                return default
            try:
                return json.loads(row.value_json)
            except Exception:
                return default

        return {
            "enabled": bool(_get("tts_enabled", True)),
            "engine": str(_get("tts_engine", "auto")),
            "auto_speak": bool(_get("tts_auto_speak", True)),
            "voice": str(_get("tts_voice", "af_nova")),
            "piper_voice": str(_get("tts_piper_voice", "en_US-lessac-medium")),
            "speed": float(_get("tts_speed", 1.04)),
            "pitch": float(_get("tts_pitch", 1.0)),
            "expressiveness": float(_get("tts_expressiveness", 0.62)),
            "volume": float(_get("tts_volume", 1.0)),
            "cpu_threads": int(_get("tts_cpu_threads", 4)),
            "fallback_rtf_threshold": float(_get("tts_fallback_rtf_threshold", 1.15)),
        }

    def _synthesize_with_fallback_sync(
        self,
        spoken_text: str,
        config: Dict[str, Any],
        prosody_hint: str = "statement",
    ) -> SynthesisResult:
        requested = config.get("engine", "auto")
        cpu_threads = int(config.get("cpu_threads", 4))
        speed = float(config.get("speed", 1.04))
        pitch = float(config.get("pitch", 1.0))
        expressiveness = float(config.get("expressiveness", 0.62))
        kokoro: KokoroTTSEngine = self.engines["kokoro"]  # type: ignore[assignment]
        piper: PiperTTSEngine = self.engines["piper"]  # type: ignore[assignment]
        threshold = float(config.get("fallback_rtf_threshold", 1.15))

        use_piper = requested == "piper" or (requested == "auto" and self._fallback_active)

        if not use_piper and kokoro.is_available():
            try:
                was_warm = kokoro.is_warmed
                res = kokoro.synthesize_phrase(
                    text=spoken_text,
                    voice=str(config.get("voice", "af_nova")),
                    speed=speed,
                    expressiveness=expressiveness,
                    prosody_hint=prosody_hint,
                    cpu_threads=cpu_threads,
                    pitch=pitch,
                )
                # Only count warm RTF against threshold; warmup JIT first call can be slightly slower
                if requested == "auto" and was_warm and res.duration_s >= 1.2 and res.rtf > threshold:
                    self._slow_kokoro_streak += 1
                    if self._slow_kokoro_streak >= 2:
                        self._fallback_active = True
                        self._fallback_reason = (
                            f"Kokoro RTF {res.rtf} exceeded real-time budget ({threshold}); switched to Piper fallback."
                        )
                        logger.warning(self._fallback_reason)
                else:
                    self._slow_kokoro_streak = 0

                self._record_metrics(res)
                return res
            except Exception as exc:
                if requested == "kokoro":
                    raise
                self._fallback_active = True
                self._fallback_reason = f"Kokoro failed ({exc}); using Piper fallback."
                logger.warning(self._fallback_reason)

        res = piper.synthesize_phrase(
            text=spoken_text,
            voice=str(config.get("piper_voice", "en_US-lessac-medium")),
            speed=speed,
            expressiveness=expressiveness,
            prosody_hint=prosody_hint,
            cpu_threads=cpu_threads,
        )
        self._record_metrics(res)
        return res

    def _record_metrics(self, res: SynthesisResult) -> None:
        self._last_metrics = {
            "engine": res.engine_name,
            "voice": res.voice,
            "sample_rate": res.sample_rate,
            "duration_s": res.duration_s,
            "synth_ms": res.synth_ms,
            "rtf": res.rtf,
            "cpu_percent": res.cpu_percent,
            "ram_mb": res.ram_mb,
            "gpu_percent": res.gpu_percent,
        }

    def create_session(self, utterance_id: str, config: Dict[str, Any]) -> StreamingTTSSession:
        # Interrupt any older active session so responses never talk over each other
        for sid, sess in list(self._sessions.items()):
            if sid != utterance_id:
                sess.cancel("Superseded by new speech session")
                self._sessions.pop(sid, None)
        session = StreamingTTSSession(utterance_id=utterance_id, manager=self, config=config)
        self._sessions[utterance_id] = session
        return session

    def get_session(self, utterance_id: str) -> Optional[StreamingTTSSession]:
        return self._sessions.get(utterance_id)

    def remove_session(self, utterance_id: str) -> None:
        self._sessions.pop(utterance_id, None)

    def cancel_session(self, utterance_id: Optional[str] = None, reason: str = "Interrupted by user") -> int:
        cancelled = 0
        if utterance_id:
            sess = self._sessions.get(utterance_id)
            if sess:
                sess.cancel(reason)
                self._sessions.pop(utterance_id, None)
                cancelled += 1
            return cancelled

        for sid in list(self._sessions.keys()):
            sess = self._sessions.pop(sid)
            sess.cancel(reason)
            cancelled += 1
        return cancelled

    def reset_fallback(self) -> None:
        self._fallback_active = False
        self._fallback_reason = None
        self._slow_kokoro_streak = 0

    async def warmup(self, db: Session, force_reset_fallback: bool = True) -> Dict[str, Any]:
        cfg = self.read_config(db)
        if force_reset_fallback:
            self.reset_fallback()
        loop = asyncio.get_running_loop()

        def _warm_sync() -> Dict[str, Any]:
            t0 = time.perf_counter()
            kokoro: KokoroTTSEngine = self.engines["kokoro"]  # type: ignore[assignment]
            piper: PiperTTSEngine = self.engines["piper"]  # type: ignore[assignment]
            loaded_name = "none"
            if cfg["engine"] != "piper" and kokoro.is_available():
                kokoro.ensure_loaded(cpu_threads=cfg["cpu_threads"])
                loaded_name = "kokoro"
            elif piper.is_available():
                piper.ensure_loaded(cpu_threads=cfg["cpu_threads"], voice_name=cfg["piper_voice"])
                loaded_name = "piper"
            return {
                "loaded_engine": loaded_name,
                "warmup_ms": round((time.perf_counter() - t0) * 1000, 1),
                "voices": kokoro.list_voices() if loaded_name == "kokoro" else piper.list_voices(),
            }

        return await loop.run_in_executor(self._executor, _warm_sync)

    async def synthesize_one_shot(
        self,
        text: str,
        config: Dict[str, Any],
    ) -> SynthesisResult:
        spoken = normalize_for_speech(text)
        if not spoken:
            raise ValueError("Nothing speakable after text normalization.")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            self._synthesize_with_fallback_sync,
            spoken,
            config,
            "statement",
        )

    async def run_benchmark(self, db: Session) -> Dict[str, Any]:
        cfg = self.read_config(db)
        loop = asyncio.get_running_loop()
        self.reset_fallback()

        def _bench_sync() -> Dict[str, Any]:
            kokoro: KokoroTTSEngine = self.engines["kokoro"]  # type: ignore[assignment]
            piper: PiperTTSEngine = self.engines["piper"]  # type: ignore[assignment]
            host_cpu_before = psutil.cpu_percent(interval=0.1)

            phrases = [
                "I checked the Minecraft server.",
                "TPS is steady at 20.0, although JVM RAM usage is slightly elevated.",
            ]
            results: Dict[str, Any] = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "host_cpu_before_percent": host_cpu_before,
            }

            if kokoro.is_available():
                t_load0 = time.perf_counter()
                kokoro.ensure_loaded(cpu_threads=cfg["cpu_threads"])
                load_ms = round((time.perf_counter() - t_load0) * 1000, 1)

                t_first0 = time.perf_counter()
                r1 = kokoro.synthesize_phrase(
                    normalize_for_speech(phrases[0]),
                    voice=cfg["voice"],
                    speed=cfg["speed"],
                    expressiveness=cfg["expressiveness"],
                    cpu_threads=cfg["cpu_threads"],
                    pitch=cfg.get("pitch", 1.0),
                )
                first_latency_ms = round((time.perf_counter() - t_first0) * 1000, 1)
                r2 = kokoro.synthesize_phrase(
                    normalize_for_speech(phrases[1]),
                    voice=cfg["voice"],
                    speed=cfg["speed"],
                    expressiveness=cfg["expressiveness"],
                    cpu_threads=cfg["cpu_threads"],
                    pitch=cfg.get("pitch", 1.0),
                )
                avg_rtf = round((r1.rtf + r2.rtf) / 2.0, 3)
                results["kokoro"] = {
                    "load_ms": load_ms,
                    "first_audio_latency_ms": first_latency_ms,
                    "second_phrase_ms": r2.synth_ms,
                    "second_phrase_audio_s": r2.duration_s,
                    "avg_rtf": avg_rtf,
                    "process_cpu_percent": r2.cpu_percent,
                    "ram_mb": r2.ram_mb,
                    "gpu_percent": r2.gpu_percent,
                    "sample_rate": r2.sample_rate,
                    "voice": r2.voice,
                }

            if piper.is_available():
                t_p0 = time.perf_counter()
                piper.ensure_loaded(cpu_threads=cfg["cpu_threads"], voice_name=cfg["piper_voice"])
                pload_ms = round((time.perf_counter() - t_p0) * 1000, 1)
                rp = piper.synthesize_phrase(
                    normalize_for_speech(phrases[1]),
                    voice=cfg["piper_voice"],
                    speed=cfg["speed"],
                    expressiveness=cfg["expressiveness"],
                    cpu_threads=cfg["cpu_threads"],
                )
                results["piper"] = {
                    "load_ms": pload_ms,
                    "synth_ms": rp.synth_ms,
                    "audio_s": rp.duration_s,
                    "rtf": rp.rtf,
                    "process_cpu_percent": rp.cpu_percent,
                    "ram_mb": rp.ram_mb,
                    "sample_rate": rp.sample_rate,
                    "voice": rp.voice,
                }

            gpu = _probe_gpu_telemetry()
            results["host_cpu_after_percent"] = psutil.cpu_percent(interval=None)
            results["gpu_available"] = bool(gpu.get("available"))
            results["gpu_percent"] = gpu.get("utilization_percent") if gpu.get("available") else None
            self._last_benchmark = results
            return results

        return await loop.run_in_executor(self._executor, _bench_sync)

    def get_status(self, db: Optional[Session] = None) -> Dict[str, Any]:
        cfg = (
            self.read_config(db)
            if db is not None
            else {
                "enabled": True,
                "engine": "auto",
                "auto_speak": True,
                "voice": "af_nova",
                "piper_voice": "en_US-lessac-medium",
                "speed": 1.04,
                "pitch": 1.0,
                "expressiveness": 0.62,
                "volume": 1.0,
                "cpu_threads": 4,
                "fallback_rtf_threshold": 1.15,
            }
        )
        kokoro: KokoroTTSEngine = self.engines["kokoro"]  # type: ignore[assignment]
        piper: PiperTTSEngine = self.engines["piper"]  # type: ignore[assignment]
        loaded_engine = (
            "kokoro"
            if kokoro.is_loaded()
            else ("piper" if piper.is_loaded() else "unloaded")
        )
        return {
            "enabled": cfg["enabled"],
            "configured_engine": cfg["engine"],
            "auto_speak": cfg["auto_speak"],
            "sample_rate": TARGET_SAMPLE_RATE,
            "sample_format": "pcm_s16le",
            "channels": 1,
            "kokoro_available": kokoro.is_available(),
            "kokoro_cached": kokoro.models_cached,
            "kokoro_loaded": kokoro.is_loaded(),
            "kokoro_warmed": kokoro.is_warmed,
            "piper_available": piper.is_available(),
            "piper_cached": piper.models_cached,
            "piper_loaded": piper.is_loaded(),
            "loaded_engine": loaded_engine,
            "fallback_active": self._fallback_active,
            "fallback_reason": self._fallback_reason,
            "voice": cfg["voice"],
            "piper_voice": cfg["piper_voice"],
            "speed": cfg["speed"],
            "pitch": cfg["pitch"],
            "expressiveness": cfg["expressiveness"],
            "volume": cfg["volume"],
            "cpu_threads": cfg["cpu_threads"],
            "voices": kokoro.list_voices(),
            "piper_voices": piper.list_voices(),
            "active_sessions": len(self._sessions),
            "last_metrics": self._last_metrics,
            "benchmark": self._last_benchmark,
        }


tts_service = BaymaxTTSManager()
