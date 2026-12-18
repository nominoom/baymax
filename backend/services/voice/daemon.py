"""User-session background Voice Activation Daemon for Baymax.

Runs in the interactive Windows user session (after login, NEVER in pre-login Session 0),
captures microphone audio locally with rolling memory buffers, detects 'Hey Baymax' offline,
and bridges state/utterances to the persistent Baymax backend over /ws/voice/worker.
"""
from __future__ import annotations

import asyncio
import collections
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

import numpy as np
import websockets

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.core.config import logger, settings  # noqa: E402
from backend.security.credentials import get_or_create_api_token  # noqa: E402
from backend.services.voice.capture import (  # noqa: E402
    MicrophoneCaptureLoop,
    is_interactive_windows_session,
)
from backend.services.voice.vad import LocalVoiceActivityDetector  # noqa: E402
from backend.services.voice.wakeword import BaseWakeWordEngine, create_wake_word_engine  # noqa: E402


class UserSessionVoiceWorker:
    def __init__(self, backend_ws_url: str = "ws://127.0.0.1:8420/ws/voice/worker") -> None:
        self.backend_ws_url = backend_ws_url
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws: Any = None
        self._stop_requested = False

        self._capture = MicrophoneCaptureLoop(
            on_frame_16k=self._on_audio_frame,
            on_device_status=self._on_device_status,
        )
        self._vad = LocalVoiceActivityDetector(threshold=0.45)
        self._wake_engine: Optional[BaseWakeWordEngine] = None

        self.cfg: Dict[str, Any] = {
            "voice_enabled": True,
            "voice_wake_word_enabled": True,
            "voice_wake_engine": "sherpa_onnx",
            "voice_wake_phrase": "Hey Baymax",
            "voice_wake_sensitivity": 0.6,
            "voice_microphone_device": "default",
            "voice_interruption_enabled": True,
            "voice_wake_muted": False,
            "voice_wake_model_path": "",
        }
        self.state = "standby"
        self.playback_active = False
        self.live_rms = 0.0
        self.vad_active = False
        self._pre_roll: Deque[np.ndarray] = collections.deque(maxlen=64)
        self._utterance_chunks: List[np.ndarray] = []
        self._utterance_speech_seen = False
        self._utterance_speech_ms = 0
        self._last_speech_ts = 0.0
        self._state_entered_ts = time.monotonic()
        self._last_wake_ts = 0.0
        self._device_status = "idle"
        self._device_message: Optional[str] = None
        self._last_telemetry_ts = 0.0

    def apply_config(self, cfg: Dict[str, Any]) -> None:
        self.cfg.update(cfg or {})
        enabled = bool(self.cfg.get("voice_enabled", True)) and bool(self.cfg.get("voice_wake_word_enabled", True))
        muted = bool(self.cfg.get("voice_wake_muted", False))
        if not enabled or muted:
            self._capture.stop()
            if self._wake_engine:
                self._wake_engine.close()
                self._wake_engine = None
            self.state = "muted" if muted else "disabled"
            return

        eid = str(self.cfg.get("voice_wake_engine") or "sherpa_onnx").lower()
        if self._wake_engine is None or self._wake_engine.engine_id != eid:
            if self._wake_engine:
                self._wake_engine.close()
            self._wake_engine = create_wake_word_engine(eid)
        self._wake_engine.configure(
            phrase=str(self.cfg.get("voice_wake_phrase") or "Hey Baymax"),
            sensitivity=float(self.cfg.get("voice_wake_sensitivity") or 0.6),
            model_path=(str(self.cfg.get("voice_wake_model_path") or "").strip() or None),
            enable_interrupt_keywords=bool(self.cfg.get("voice_interruption_enabled", True)),
        )
        self._capture.mic_gain = float(self.cfg.get("voice_mic_gain") or 1.0)
        self._capture.noise_filter_enabled = bool(self.cfg.get("voice_noise_filter_enabled", True))
        self._capture.start(device_pref=str(self.cfg.get("voice_microphone_device") or "default"))
        if self.state in ("disabled", "muted"):
            self.state = "standby"

    def _on_device_status(self, status: str, msg: Optional[str]) -> None:
        self._device_status = status
        self._device_message = msg
        self._emit_telemetry(force=True)

    def _on_audio_frame(self, frame_16k: np.ndarray) -> None:
        if self.state in ("disabled", "muted"):
            return
        self._pre_roll.append(frame_16k)
        is_speech, rms = self._vad.detect_speech(frame_16k)
        self.live_rms = rms
        self.vad_active = is_speech
        now = time.monotonic()

        if now - self._last_telemetry_ts >= 0.4:
            self._last_telemetry_ts = now
            self._emit_telemetry()

        if self.playback_active or self.state == "speaking":
            if bool(self.cfg.get("voice_interruption_enabled", True)) and self._wake_engine and rms >= 0.024:
                det = self._wake_engine.process_audio(frame_16k)
                if det and det.is_interrupt and (now - self._last_wake_ts) > 1.2:
                    self._last_wake_ts = now
                    self._send_json_threadsafe({"type": "worker_barge_in", "reason": det.phrase})
            return

        if self.state == "standby":
            if self._wake_engine:
                det = self._wake_engine.process_audio(frame_16k)
                if det and not det.is_interrupt and (now - self._last_wake_ts) >= 1.5:
                    self._last_wake_ts = now
                    self._utterance_chunks = list(self._pre_roll)[-5:]
                    self._utterance_speech_seen = False
                    self._utterance_speech_ms = 0
                    self._last_speech_ts = now
                    self._state_entered_ts = now
                    self.state = "listening"
                    self._send_json_threadsafe(
                        {
                            "type": "worker_wake_detected",
                            "phrase": det.phrase,
                            "engine": det.engine_id,
                            "confidence": det.confidence,
                        }
                    )
            return

        if self.state in ("wake_detected", "listening", "followup"):
            self._utterance_chunks.append(frame_16k)
            if is_speech:
                self._utterance_speech_seen = True
                self._utterance_speech_ms += int(len(frame_16k) * 1000 / 16000)
                self._last_speech_ts = now
                self.state = "listening"

            total = sum(len(c) for c in self._utterance_chunks)
            end_s = max(0.30, min(1.50, int(self.cfg.get("voice_end_silence_ms") or 520) / 1000.0))
            if total >= 16000 * 18 or (
                self._utterance_speech_seen and self._utterance_speech_ms >= 140 and (now - self._last_speech_ts) >= end_s
            ):
                was_followup = self.state == "followup"
                audio = np.concatenate(self._utterance_chunks).astype(np.float32)
                self._utterance_chunks.clear()
                self._utterance_speech_seen = False
                self._utterance_speech_ms = 0
                self.state = "processing"
                pcm16 = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16).tobytes()
                self._send_json_threadsafe(
                    {
                        "type": "worker_utterance",
                        "is_followup": was_followup,
                        "source": "user_session_worker",
                        "pcm16_hex": pcm16.hex(),
                    }
                )
            elif self.state in ("wake_detected", "listening") and (now - self._state_entered_ts) >= 6.0 and not self._utterance_speech_seen:
                self._utterance_chunks.clear()
                self.state = "standby"
                self._emit_telemetry(force=True)

    def _emit_telemetry(self, force: bool = False) -> None:
        if not force and not self._ws:
            return
        self._send_json_threadsafe(
            {
                "type": "worker_telemetry",
                "state": self.state,
                "live_rms": round(self.live_rms, 4),
                "vad_active": self.vad_active,
                "device_name": self._capture.current_device_name,
                "device_status": self._device_status,
                "device_message": self._device_message,
            }
        )

    def _send_json_threadsafe(self, payload: Dict[str, Any]) -> None:
        if self._loop and self._loop.is_running() and self._ws is not None:
            asyncio.run_coroutine_threadsafe(self._ws.send(json.dumps(payload)), self._loop)

    async def run_forever(self) -> None:
        if not is_interactive_windows_session():
            logger.warning("Refusing to start Baymax Voice Daemon inside pre-login Session 0.")
            return

        self._loop = asyncio.get_running_loop()
        while not self._stop_requested:
            try:
                api_token = get_or_create_api_token()
                ws_headers = {
                    "Authorization": f"Bearer {api_token}",
                    "Origin": f"http://127.0.0.1:{settings.port}",
                }
                connect_kwargs: Dict[str, Any] = {"ping_interval": 20, "ping_timeout": 20}
                try:
                    ws_ctx = websockets.connect(
                        self.backend_ws_url,
                        additional_headers=ws_headers,
                        **connect_kwargs,
                    )
                except TypeError:
                    ws_ctx = websockets.connect(
                        self.backend_ws_url,
                        extra_headers=ws_headers,
                        **connect_kwargs,
                    )
                async with ws_ctx as ws:
                    self._ws = ws
                    await ws.send(
                        json.dumps(
                            {
                                "type": "worker_hello",
                                "pid": os.getpid(),
                                "device_name": self._capture.current_device_name,
                                "device_status": self._device_status,
                            }
                        )
                    )
                    logger.info(f"Baymax Voice Daemon connected to {self.backend_ws_url}")
                    async for raw in ws:
                        msg = json.loads(raw)
                        mtype = msg.get("type")
                        if mtype == "worker_config":
                            self.playback_active = bool(msg.get("playback_active"))
                            self.apply_config(msg.get("config") or {})
                        elif mtype == "worker_state":
                            self.playback_active = bool(msg.get("playback_active"))
                            incoming_state = str(msg.get("state") or "")
                            if incoming_state in ("standby", "followup", "muted", "disabled", "speaking", "processing"):
                                self.state = incoming_state
                                if incoming_state == "followup":
                                    self._utterance_chunks.clear()
                                    self._utterance_speech_seen = False
                                    self._state_entered_ts = time.monotonic()
                        elif mtype == "worker_trigger_listen":
                            self._utterance_chunks = list(self._pre_roll)[-4:]
                            self._utterance_speech_seen = False
                            self._utterance_speech_ms = 0
                            self._state_entered_ts = time.monotonic()
                            self.state = "listening"
            except Exception as exc:
                self._ws = None
                logger.debug(f"Voice daemon awaiting Baymax backend ({exc})...")
                await asyncio.sleep(2.5)

    def stop(self) -> None:
        self._stop_requested = True
        self._capture.stop()
        if self._wake_engine:
            self._wake_engine.close()


if __name__ == "__main__":
    worker = UserSessionVoiceWorker(
        backend_ws_url=f"ws://127.0.0.1:{settings.port}/ws/voice/worker"
    )
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    try:
        asyncio.run(worker.run_forever())
    finally:
        worker.stop()
