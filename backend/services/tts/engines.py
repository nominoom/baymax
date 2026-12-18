"""Pluggable Local Neural TTS Engines (Kokoro 82M ONNX & Piper Lightweight Fallback)."""
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import numpy as np
import psutil

from backend.core.config import DATA_DIR, logger
from backend.services.stt import _register_windows_runtime_dlls
from backend.services.system_monitor import _probe_gpu_telemetry

TTS_MODEL_DIR = DATA_DIR / "models" / "tts"
TTS_MODEL_DIR.mkdir(parents=True, exist_ok=True)
PIPER_MODEL_DIR = TTS_MODEL_DIR / "piper"
PIPER_MODEL_DIR.mkdir(parents=True, exist_ok=True)

TARGET_SAMPLE_RATE = 24000

KOKORO_ASSETS = {
    "kokoro-v1.0.int8.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}


@dataclass
class SynthesisResult:
    pcm16_bytes: bytes
    sample_rate: int
    channels: int
    duration_s: float
    synth_ms: float
    rtf: float
    engine_name: str
    voice: str
    cpu_percent: float
    ram_mb: float
    gpu_percent: Optional[float]


def _float32_to_pcm16(audio: np.ndarray, fade_ms: float = 4.0, sr: int = TARGET_SAMPLE_RATE) -> bytes:
    """Convert mono float32 waveform [-1, 1] to signed 16-bit PCM with tiny edge micro-fade."""
    if audio.size == 0:
        return b""
    samples = np.asarray(audio, dtype=np.float32).reshape(-1).copy()
    peak = float(np.max(np.abs(samples)))
    if peak > 0.99:
        samples *= 0.97 / peak

    fade_samples = min(int((fade_ms / 1000.0) * sr), samples.size // 4)
    if fade_samples > 4:
        ramp = np.linspace(0.0, 1.0, fade_samples, dtype=np.float32)
        samples[:fade_samples] *= ramp
        samples[-fade_samples:] *= ramp[::-1]

    pcm16 = np.clip(samples * 32767.0, -32768.0, 32767.0).astype("<i2")
    return pcm16.tobytes()


def _resample_int16_mono(pcm16_bytes: bytes, src_rate: int, dst_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Linearly resample signed 16-bit mono PCM bytes to match target 24 kHz playback rate."""
    if not pcm16_bytes or src_rate == dst_rate:
        return pcm16_bytes
    arr = np.frombuffer(pcm16_bytes, dtype="<i2").astype(np.float32)
    if arr.size < 2:
        return pcm16_bytes
    new_len = max(1, int(round(arr.size * (dst_rate / float(src_rate)))))
    old_x = np.linspace(0.0, 1.0, arr.size, dtype=np.float32)
    new_x = np.linspace(0.0, 1.0, new_len, dtype=np.float32)
    resampled = np.interp(new_x, old_x, arr)
    return np.clip(resampled, -32768.0, 32767.0).astype("<i2").tobytes()


class BaseTTSEngine(ABC):
    name: str
    default_voice: str

    @abstractmethod
    def is_available(self) -> bool:
        ...

    @abstractmethod
    def is_loaded(self) -> bool:
        ...

    @abstractmethod
    def list_voices(self) -> List[str]:
        ...

    @abstractmethod
    def ensure_loaded(self, cpu_threads: int = 4) -> None:
        ...

    @abstractmethod
    def synthesize_phrase(
        self,
        text: str,
        voice: str,
        speed: float = 1.0,
        expressiveness: float = 0.62,
        prosody_hint: str = "statement",
        cpu_threads: int = 4,
        pitch: float = 1.0,
    ) -> SynthesisResult:
        ...

    @abstractmethod
    def unload(self) -> None:
        ...


class KokoroTTSEngine(BaseTTSEngine):
    """Primary local neural TTS using Kokoro 82M (int8 ONNX CPU) at 24 kHz mono PCM16."""

    name = "kokoro"
    default_voice = "af_nova"

    def __init__(self) -> None:
        self._model = None
        self._loaded_threads: Optional[int] = None
        self._warmed = False
        self._last_error: Optional[str] = None
        self._model_path = TTS_MODEL_DIR / "kokoro-v1.0.int8.onnx"
        self._voices_path = TTS_MODEL_DIR / "voices-v1.0.bin"

    def is_available(self) -> bool:
        try:
            _register_windows_runtime_dlls()
            import kokoro_onnx  # noqa: F401
            return True
        except Exception as exc:
            self._last_error = str(exc)
            return False

    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def is_warmed(self) -> bool:
        return self._warmed

    @property
    def models_cached(self) -> bool:
        return self._model_path.exists() and self._voices_path.exists()

    def _download_models_sync(self) -> None:
        TTS_MODEL_DIR.mkdir(parents=True, exist_ok=True)
        with httpx.Client(follow_redirects=True, timeout=240.0) as client:
            for fname, url in KOKORO_ASSETS.items():
                dest = TTS_MODEL_DIR / fname
                if dest.exists() and dest.stat().st_size > 1_000_000:
                    continue
                tmp = dest.with_suffix(".part")
                logger.info(f"Downloading Kokoro asset {fname}...")
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in resp.iter_bytes(65536):
                            f.write(chunk)
                tmp.replace(dest)

    def ensure_loaded(self, cpu_threads: int = 4) -> None:
        _register_windows_runtime_dlls()
        if self._model is not None and self._loaded_threads == cpu_threads:
            return

        if not self.models_cached:
            self._download_models_sync()

        import onnxruntime as rt
        from kokoro_onnx import Kokoro

        opts = rt.SessionOptions()
        # Keep thread pool capped to preserve headroom for Minecraft server
        threads = max(1, min(int(cpu_threads), os.cpu_count() or 4))
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = rt.GraphOptimizationLevel.ORT_ENABLE_ALL

        t0 = time.perf_counter()
        sess = rt.InferenceSession(
            str(self._model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._model = Kokoro.from_session(sess, str(self._voices_path))
        self._loaded_threads = threads

        # Warm up espeak phonemizer + ONNX execution plan once so first spoken phrase is crisp
        if not self._warmed:
            warm_voice = self.default_voice if self.default_voice in self._model.voices else self.list_voices()[0]
            try:
                self._model.create("Ready.", voice=warm_voice, speed=1.0, lang="en-us")
                self._warmed = True
            except Exception as warm_exc:
                logger.warning(f"Kokoro warmup note: {warm_exc}")
        logger.info(f"Kokoro 82M ONNX ready on CPU ({threads} threads) in {round((time.perf_counter() - t0) * 1000, 1)} ms")

    def list_voices(self) -> List[str]:
        if self._model is not None:
            return self._model.get_voices()
        if self._voices_path.exists():
            try:
                data = np.load(self._voices_path)
                return sorted(list(data.files))
            except Exception:
                pass
        return [
            "af_nova",
            "af_bella",
            "af_heart",
            "af_sarah",
            "af_sky",
            "af_alloy",
            "af_nicole",
            "bf_emma",
            "am_michael",
            "am_echo",
            "bm_george",
        ]

    def _resolve_voice_vector(self, voice: str, expressiveness: float, pitch: float = 1.0) -> Any:
        voices = self._model.voices
        chosen = voice if voice in voices else (self.default_voice if self.default_voice in voices else self.list_voices()[0])
        vec = voices[chosen].copy()

        # Zero-distortion timbre brightness/warmth shaping via native style-vector interpolation
        pitch_clamped = max(0.88, min(1.15, float(pitch)))
        if pitch_clamped > 1.01 and "af_sky" in voices and chosen != "af_sky":
            blend = min(0.32, ((pitch_clamped - 1.0) / 0.15) * 0.32)
            partner = voices["af_sky"]
            n = min(len(vec), len(partner))
            vec[:n] = vec[:n] * (1.0 - blend) + partner[:n] * blend
        elif pitch_clamped < 0.99 and "af_heart" in voices and chosen != "af_heart":
            blend = min(0.32, ((1.0 - pitch_clamped) / 0.12) * 0.32)
            partner = voices["af_heart"]
            n = min(len(vec), len(partner))
            vec[:n] = vec[:n] * (1.0 - blend) + partner[:n] * blend

        if expressiveness > 0.65 and "af_heart" in voices and chosen != "af_heart":
            blend = 0.08 * min(1.0, (expressiveness - 0.65) / 0.35)
            partner = voices["af_heart"]
            n = min(len(vec), len(partner))
            vec[:n] = vec[:n] * (1.0 - blend) + partner[:n] * blend
        return vec

    def synthesize_phrase(
        self,
        text: str,
        voice: str = "af_nova",
        speed: float = 1.04,
        expressiveness: float = 0.62,
        prosody_hint: str = "statement",
        cpu_threads: int = 4,
        pitch: float = 1.0,
    ) -> SynthesisResult:
        self.ensure_loaded(cpu_threads=cpu_threads)
        assert self._model is not None

        clean_speed = max(0.65, min(1.6, float(speed)))
        exp = max(0.0, min(1.0, float(expressiveness)))

        # Subtle natural pacing shifts instead of robotic uniform delivery
        if prosody_hint == "question":
            phrase_speed = min(1.6, clean_speed * (1.0 + 0.02 * exp))
            s_pause = 0.12 + 0.06 * exp
            c_pause = 0.06 + 0.03 * exp
        elif prosody_hint == "clause":
            phrase_speed = clean_speed
            s_pause = 0.04
            c_pause = 0.05 + 0.03 * exp
        elif prosody_hint == "exclamation":
            phrase_speed = min(1.6, clean_speed * (1.0 + 0.03 * exp))
            s_pause = 0.14
            c_pause = 0.07
        else:
            phrase_speed = clean_speed
            s_pause = 0.13 + 0.06 * exp
            c_pause = 0.06 + 0.03 * exp

        voice_vec = self._resolve_voice_vector(voice, exp, pitch=pitch)
        proc = psutil.Process(os.getpid())
        proc.cpu_percent(interval=None)
        t0 = time.perf_counter()

        audio, sr = self._model.create(
            text,
            voice=voice_vec,
            speed=phrase_speed,
            lang="en-us",
            trim=True,
            sentence_pause=s_pause,
            clause_pause=c_pause,
        )
        synth_ms = (time.perf_counter() - t0) * 1000.0
        cpu_pct = round(proc.cpu_percent(interval=None), 1)
        ram_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
        gpu_info = _probe_gpu_telemetry()

        dur_s = max(0.01, float(len(audio)) / float(sr))
        rtf = round((synth_ms / 1000.0) / dur_s, 3)

        # Append minimal breathing room (Kokoro already inserts clause_pause/sentence_pause)
        tail_ms = 12 if prosody_hint == "clause" else 50
        silence = np.zeros(int((tail_ms / 1000.0) * sr), dtype=np.float32)
        pcm_bytes = _float32_to_pcm16(np.concatenate([audio, silence]), fade_ms=4.0, sr=sr)

        if sr != TARGET_SAMPLE_RATE:
            pcm_bytes = _resample_int16_mono(pcm_bytes, sr, TARGET_SAMPLE_RATE)
            sr = TARGET_SAMPLE_RATE

        return SynthesisResult(
            pcm16_bytes=pcm_bytes,
            sample_rate=sr,
            channels=1,
            duration_s=round((len(pcm_bytes) / 2.0) / sr, 3),
            synth_ms=round(synth_ms, 1),
            rtf=rtf,
            engine_name=self.name,
            voice=voice if voice in self._model.voices else self.default_voice,
            cpu_percent=cpu_pct,
            ram_mb=ram_mb,
            gpu_percent=gpu_info.get("utilization_percent") if gpu_info.get("available") else None,
        )

    def unload(self) -> None:
        self._model = None
        self._loaded_threads = None
        self._warmed = False


class PiperTTSEngine(BaseTTSEngine):
    """Lightweight CPU fallback engine using Piper ONNX resampled cleanly to 24 kHz mono PCM16."""

    name = "piper"
    default_voice = "en_US-lessac-medium"

    def __init__(self) -> None:
        self._voice_obj = None
        self._loaded_voice: Optional[str] = None
        self._last_error: Optional[str] = None

    def is_available(self) -> bool:
        try:
            _register_windows_runtime_dlls()
            import piper.voice  # noqa: F401
            return True
        except Exception as exc:
            self._last_error = str(exc)
            return False

    def is_loaded(self) -> bool:
        return self._voice_obj is not None

    @property
    def models_cached(self) -> bool:
        return (PIPER_MODEL_DIR / f"{self.default_voice}.onnx").exists()

    def ensure_loaded(self, cpu_threads: int = 4, voice_name: Optional[str] = None) -> None:
        _register_windows_runtime_dlls()
        target = voice_name or self.default_voice
        if self._voice_obj is not None and self._loaded_voice == target:
            return

        onnx_path = PIPER_MODEL_DIR / f"{target}.onnx"
        if not onnx_path.exists():
            from piper.download_voices import download_voice
            logger.info(f"Downloading Piper fallback voice {target}...")
            download_voice(target, PIPER_MODEL_DIR)

        from piper.voice import PiperVoice
        t0 = time.perf_counter()
        self._voice_obj = PiperVoice.load(str(onnx_path))
        self._loaded_voice = target
        logger.info(f"Piper fallback ({target}) loaded in {round((time.perf_counter() - t0) * 1000, 1)} ms")

    def list_voices(self) -> List[str]:
        installed = [p.stem for p in PIPER_MODEL_DIR.glob("*.onnx")]
        return sorted(list(set([self.default_voice, *installed])))

    def synthesize_phrase(
        self,
        text: str,
        voice: str = "en_US-lessac-medium",
        speed: float = 1.04,
        expressiveness: float = 0.62,
        prosody_hint: str = "statement",
        cpu_threads: int = 4,
        pitch: float = 1.0,
    ) -> SynthesisResult:
        target = voice if voice in self.list_voices() else self.default_voice
        self.ensure_loaded(cpu_threads=cpu_threads, voice_name=target)
        assert self._voice_obj is not None

        from piper.voice import SynthesisConfig

        clean_speed = max(0.65, min(1.6, float(speed)))
        syn_cfg = SynthesisConfig(
            length_scale=round(1.0 / clean_speed, 3),
            noise_scale=round(0.45 + 0.30 * max(0.0, min(1.0, expressiveness)), 3),
        )

        proc = psutil.Process(os.getpid())
        proc.cpu_percent(interval=None)
        t0 = time.perf_counter()

        chunks = list(self._voice_obj.synthesize(text, syn_config=syn_cfg))
        synth_ms = (time.perf_counter() - t0) * 1000.0
        cpu_pct = round(proc.cpu_percent(interval=None), 1)
        ram_mb = round(proc.memory_info().rss / (1024 * 1024), 1)
        gpu_info = _probe_gpu_telemetry()

        if not chunks:
            return SynthesisResult(
                pcm16_bytes=b"",
                sample_rate=TARGET_SAMPLE_RATE,
                channels=1,
                duration_s=0.0,
                synth_ms=round(synth_ms, 1),
                rtf=0.0,
                engine_name=self.name,
                voice=target,
                cpu_percent=cpu_pct,
                ram_mb=ram_mb,
                gpu_percent=gpu_info.get("utilization_percent") if gpu_info.get("available") else None,
            )

        native_sr = chunks[0].sample_rate
        raw_pcm = b"".join(c.audio_int16_bytes for c in chunks)
        pcm_24k = _resample_int16_mono(raw_pcm, native_sr, TARGET_SAMPLE_RATE)

        # Natural micro-pause tail
        tail_ms = 55 if prosody_hint == "clause" else 135
        silence = np.zeros(int((tail_ms / 1000.0) * TARGET_SAMPLE_RATE), dtype="<i2").tobytes()
        pcm_out = pcm_24k + silence

        dur_s = max(0.01, (len(pcm_out) / 2.0) / float(TARGET_SAMPLE_RATE))
        rtf = round((synth_ms / 1000.0) / dur_s, 3)

        return SynthesisResult(
            pcm16_bytes=pcm_out,
            sample_rate=TARGET_SAMPLE_RATE,
            channels=1,
            duration_s=round(dur_s, 3),
            synth_ms=round(synth_ms, 1),
            rtf=rtf,
            engine_name=self.name,
            voice=target,
            cpu_percent=cpu_pct,
            ram_mb=ram_mb,
            gpu_percent=gpu_info.get("utilization_percent") if gpu_info.get("available") else None,
        )

    def unload(self) -> None:
        self._voice_obj = None
        self._loaded_voice = None
