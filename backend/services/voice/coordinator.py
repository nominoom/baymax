"""Conversational Voice Orchestrator: Wake Word -> Zero-Clip Command Capture -> Agent -> TTS -> Follow-Up -> Barge-In."""
from __future__ import annotations

import asyncio
import collections
import difflib
import json
import os
import re
import time
import uuid
from datetime import timedelta, timezone
from typing import Any, Deque, Dict, List, Optional, Set

import httpx
import numpy as np
from fastapi import WebSocket
from sqlalchemy.orm import Session

from backend.core.config import logger, settings
from backend.db.database import AppSetting, Conversation, SessionLocal, utc_now
from backend.services.stt import stt_service
from backend.services.system_monitor import log_activity
from backend.services.tts.engines import TARGET_SAMPLE_RATE
from backend.services.tts.pipeline import tts_service
from backend.services.voice.capture import (
    MicrophoneCaptureLoop,
    is_interactive_windows_session,
    list_input_devices,
)
from backend.services.voice.fast_voice import (
    AckBank,
    HeadlessTTSStreamer,
    RollingLatencyTracker,
    compute_adaptive_silence_s,
    is_destructive_approval,
    parse_voice_approval_decision,
    summarize_approval_for_voice,
)
from backend.services.voice.vad import (
    LocalVoiceActivityDetector,
    classify_barge_in_intent,
    classify_interruption,
    is_playback_self_echo,
    is_sleep_or_end_phrase,
    strip_wake_prefix,
)
from backend.services.voice.wakeword import (
    BaseWakeWordEngine,
    WakeDetection,
    create_wake_word_engine,
    get_engine_catalog,
)


def _get_app_setting(db: Session, key: str, default: Any) -> Any:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if not row:
        return default
    try:
        return json.loads(row.value_json)
    except Exception:
        return default


class VoiceCoordinator:
    """Central low-latency state machine connecting local audio capture, wake word, STT, GPT agent, and UI WebSockets."""

    # Conversational states:
    # disabled | muted | standby | wake_detected | listening | processing | speaking | followup | error
    def __init__(self) -> None:
        self._app = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._capture = MicrophoneCaptureLoop(
            on_frame_16k=self._on_audio_frame_threadsafe,
            on_device_status=self._on_device_status_threadsafe,
        )
        self._vad = LocalVoiceActivityDetector(threshold=0.45)
        self._wake_engine: Optional[BaseWakeWordEngine] = None
        self._engine_error: Optional[str] = None
        self._device_status: str = "idle"  # idle | connected | disconnected | session0_skipped | delegated
        self._device_message: Optional[str] = None

        # Config cache
        self.cfg: Dict[str, Any] = {
            "voice_enabled": True,
            "voice_wake_word_enabled": True,
            "voice_wake_engine": "sherpa_onnx",
            "voice_wake_phrase": "Hey Baymax",
            "voice_wake_sensitivity": 0.6,
            "voice_microphone_device": "default",
            "voice_mic_gain": 1.0,
            "voice_noise_filter_enabled": True,
            "voice_end_silence_ms": 520,
            "voice_continuous_mode": True,
            "voice_followup_seconds": 15,
            "voice_interruption_enabled": True,
            "voice_interruption_sensitivity": 0.65,
            "voice_echo_suppression": True,
            "voice_wake_muted": False,
            "voice_wake_model_path": "",
            "voice_response_detail": "brief",
            "voice_speech_style": "natural",
            "voice_allow_destructive_approvals": False,
            "stt_enabled": True,
            "stt_model_size": "distil-small.en",
        }

        # State machine & ephemeral rolling audio buffers (RAM only; never saved continuously to disk)
        self.state: str = "disabled"
        self.last_error: Optional[str] = None
        self.live_rms: float = 0.0
        self.vad_active: bool = False
        self.stt_active: bool = False
        self.last_wake_at: Optional[str] = None
        self.last_transcript: str = ""
        self.followup_remaining_s: int = 0

        # Developer diagnostics: latency & wake calibration telemetry
        self.latency_metrics: Dict[str, Optional[float]] = {
            "wake_detect_ms": None,
            "endpointing_ms": 520.0,
            "vad_end_ms": 520.0,
            "stt_ms": None,
            "router_ms": None,
            "ai_ttft_ms": None,
            "tool_ms": None,
            "tts_first_audio_ms": None,
            "time_to_first_audio_ms": None,
            "audio_buffer_ms": 20.0,
            "barge_in_latency_ms": None,
            "last_e2e_ms": None,
        }
        self._latency_tracker = RollingLatencyTracker(maxlen=50)
        self._ack_bank = AckBank()
        self._headless_streamer: Optional[HeadlessTTSStreamer] = None
        self._pending_voice_approval: Optional[Dict[str, Any]] = None
        self._active_reminder: Optional[Dict[str, Any]] = None
        self._turn_first_audio_recorded: bool = False
        self._ambient_noise_rms: float = 0.005
        self._peak_speech_rms: float = 0.0
        self._playback_noise_floor: float = 0.015
        self._recent_detections: Deque[Dict[str, Any]] = collections.deque(maxlen=12)

        # In-memory rolling 2.5s ring buffer (~64 frames of 40ms = 2.56s)
        self._pre_roll: Deque[np.ndarray] = collections.deque(maxlen=64)
        self._utterance_chunks: List[np.ndarray] = []
        self._utterance_speech_seen: bool = False
        self._utterance_speech_ms: int = 0
        self._last_speech_ts: float = 0.0
        self._state_entered_ts: float = time.monotonic()
        self._last_wake_ts: float = 0.0
        self._followup_deadline_ts: float = 0.0
        self._echo_cooldown_until_ts: float = 0.0
        self._speech_end_perf: Optional[float] = None
        self._capture_after_barge: bool = False
        self._listening_peak_rms: float = 0.0

        # Barge-in speech accumulator during active playback
        self._barge_chunks: List[np.ndarray] = []
        self._barge_speech_ms: int = 0
        self._barge_last_speech_ts: float = 0.0
        self._barge_checking: bool = False

        # Playback & turn tracking
        self._playback_active: bool = False
        self._playback_text: str = ""
        self._ui_playback_confirmed: bool = False
        self._ui_playback_finished: bool = False
        self._streaming_turn: bool = False
        self._barge_ducking: bool = False
        self._active_turn_task: Optional[asyncio.Task[None]] = None
        self._active_conversation_id: Optional[str] = None
        self._preferred_conversation_id: Optional[str] = None
        self._preferred_model: Optional[str] = None
        self._local_speaker_playing: bool = False

        # Connected UI WebSockets & optional external user-session worker
        self._ui_clients: Dict[WebSocket, Dict[str, Any]] = {}
        self._worker_ws: Optional[WebSocket] = None
        self._worker_info: Dict[str, Any] = {}
        self._followup_ticker_task: Optional[asyncio.Task[None]] = None
        self._process_lock: Optional[asyncio.Lock] = None

    def attach_app(self, app: Any) -> None:
        self._app = app
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        if self._process_lock is None:
            self._process_lock = asyncio.Lock()
        self.reload_from_db()
        if self._loop and self._loop.is_running():
            asyncio.create_task(self._warm_ack_bank())

    async def _warm_ack_bank(self) -> None:
        try:
            with SessionLocal() as db:
                cfg = tts_service.read_config(db)
            await self._ack_bank.warm_cache(cfg)
        except Exception as exc:
            logger.debug(f"Ack bank warmup skipped: {exc}")

    def reload_from_db(self) -> None:
        with SessionLocal() as db:
            for k, default in list(self.cfg.items()):
                self.cfg[k] = _get_app_setting(db, k, default)
        self.apply_runtime_config()

    def apply_runtime_config(self) -> None:
        enabled = bool(self.cfg.get("voice_enabled", True)) and bool(self.cfg.get("voice_wake_word_enabled", True))
        muted = bool(self.cfg.get("voice_wake_muted", False))

        if not enabled:
            self._capture.stop()
            if self._wake_engine:
                self._wake_engine.close()
                self._wake_engine = None
            self.state = "disabled"
            self.vad_active = False
            self._schedule_broadcast_status()
            return

        if muted:
            self._capture.stop()
            self.state = "muted"
            self.vad_active = False
            self._schedule_broadcast_status()
            return

        # If external user-session worker daemon owns capture, delegate cleanly to it
        if self._worker_ws is not None:
            self._capture.stop()
            if self.state in ("disabled", "muted", "error"):
                self.state = "standby"
            self._push_worker_config()
            self._schedule_broadcast_status()
            return

        # Configure local wake-word engine
        try:
            desired_engine = str(self.cfg.get("voice_wake_engine") or "sherpa_onnx").lower()
            if self._wake_engine is None or self._wake_engine.engine_id != desired_engine:
                if self._wake_engine is not None:
                    self._wake_engine.close()
                self._wake_engine = create_wake_word_engine(desired_engine)

            self._wake_engine.configure(
                phrase=str(self.cfg.get("voice_wake_phrase") or "Hey Baymax"),
                sensitivity=float(self.cfg.get("voice_wake_sensitivity") or 0.6),
                model_path=(str(self.cfg.get("voice_wake_model_path") or "").strip() or None),
                enable_interrupt_keywords=bool(self.cfg.get("voice_interruption_enabled", True)),
            )
            self._engine_error = None
            self.last_error = None
        except Exception as exc:
            self._engine_error = str(exc)
            self.last_error = self._engine_error
            self.state = "error"
            logger.warning(f"Wake-word engine initialization failed: {exc}")
            self._schedule_broadcast_status()
            return

        # Configure hardware mic gain & high-pass rumble filter
        self._capture.mic_gain = float(self.cfg.get("voice_mic_gain") or 1.0)
        self._capture.noise_filter_enabled = bool(self.cfg.get("voice_noise_filter_enabled", True))
        self.latency_metrics["vad_end_ms"] = float(self.cfg.get("voice_end_silence_ms") or 520)

        # Start hardware microphone capture ONLY if interactive Windows user session (Session > 0)
        if not is_interactive_windows_session():
            self._device_status = "session0_skipped"
            self._device_message = "Running before user login (Session 0); awaiting user-session voice daemon."
            self.state = "standby"
            self._schedule_broadcast_status()
            return

        started = self._capture.start(device_pref=str(self.cfg.get("voice_microphone_device") or "default"))
        if started:
            if self.state in ("disabled", "muted", "error"):
                self.state = "standby"
        self._schedule_broadcast_status()

    def shutdown(self) -> None:
        """Stop hardware capture & timers cleanly on server exit."""
        self._capture.stop()
        if self._followup_ticker_task and not self._followup_ticker_task.done():
            self._followup_ticker_task.cancel()
        if self._active_turn_task and not self._active_turn_task.done():
            self._active_turn_task.cancel()
        if self._wake_engine is not None:
            self._wake_engine.close()
            self._wake_engine = None

    # ---------- Status & Diagnostics ----------

    def get_status(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "voice_enabled": bool(self.cfg.get("voice_enabled", True)),
            "wake_word_enabled": bool(self.cfg.get("voice_wake_word_enabled", True)),
            "muted": bool(self.cfg.get("voice_wake_muted", False)),
            "engine": str(self.cfg.get("voice_wake_engine") or "sherpa_onnx"),
            "wake_phrase": str(self.cfg.get("voice_wake_phrase") or "Hey Baymax"),
            "sensitivity": float(self.cfg.get("voice_wake_sensitivity") or 0.6),
            "microphone_device": str(self.cfg.get("voice_microphone_device") or "default"),
            "active_device_name": self._worker_info.get("device_name") or self._capture.current_device_name,
            "device_status": self._worker_info.get("device_status") or self._device_status,
            "device_message": self._worker_info.get("device_message") or self._device_message,
            "capture_owner": (
                "user_session_worker"
                if self._worker_ws is not None
                else ("in_process" if self._capture.is_running else "none")
            ),
            "interactive_session": is_interactive_windows_session(),
            "continuous_mode": bool(self.cfg.get("voice_continuous_mode", True)),
            "followup_seconds": int(self.cfg.get("voice_followup_seconds") or 15),
            "followup_remaining_s": self.followup_remaining_s,
            "interruption_enabled": bool(self.cfg.get("voice_interruption_enabled", True)),
            "interruption_sensitivity": float(self.cfg.get("voice_interruption_sensitivity") or 0.65),
            "echo_suppression": bool(self.cfg.get("voice_echo_suppression", True)),
            "mic_gain": float(self.cfg.get("voice_mic_gain") or 1.0),
            "noise_filter_enabled": bool(self.cfg.get("voice_noise_filter_enabled", True)),
            "end_silence_ms": int(self.cfg.get("voice_end_silence_ms") or 520),
            "response_detail": str(self.cfg.get("voice_response_detail") or "brief"),
            "speech_style": str(self.cfg.get("voice_speech_style") or "natural"),
            "stt_active": self.stt_active,
            "playback_active": self._playback_active,
            "live_rms": round(self.live_rms, 4),
            "vad_active": self.vad_active,
            "last_wake_at": self.last_wake_at,
            "last_transcript": self.last_transcript,
            "last_error": self.last_error or self._engine_error,
            "model_path": str(self.cfg.get("voice_wake_model_path") or ""),
            "engines_catalog": get_engine_catalog(),
            "connected_ui_clients": len(self._ui_clients),
            "worker_connected": self._worker_ws is not None,
            "latency_metrics": dict(self.latency_metrics),
            "latency_percentiles": self._latency_tracker.summary(),
            "pending_voice_approval": self._pending_voice_approval,
            "calibration": {
                "ambient_noise_rms": round(self._ambient_noise_rms, 4),
                "peak_speech_rms": round(self._peak_speech_rms, 4),
                "playback_noise_floor": round(self._playback_noise_floor, 4),
                "recent_detections": list(self._recent_detections),
            },
        }

    # ---------- Threadsafe Callbacks from Audio Thread ----------

    def _on_device_status_threadsafe(self, status: str, message: Optional[str]) -> None:
        self._device_status = status
        self._device_message = message
        if status in ("disconnected", "silent") and self.state not in ("disabled", "muted"):
            self.last_error = message
        elif status == "connected":
            self.last_error = None
            if self.state == "error":
                self.state = "standby"
        self._schedule_broadcast_status()

    def _on_audio_frame_threadsafe(self, frame_16k: np.ndarray) -> None:
        if frame_16k.size == 0 or self.state in ("disabled", "muted"):
            return

        # Keep rolling 2.5s ring buffer in RAM only (overwrites automatically, never saved to disk)
        self._pre_roll.append(frame_16k)
        is_speech, rms = self._vad.detect_speech(frame_16k)
        self.live_rms = rms
        self.vad_active = is_speech
        if is_speech:
            self._peak_speech_rms = max(self._peak_speech_rms * 0.96, rms)
        elif self.state == "standby":
            self._ambient_noise_rms = self._ambient_noise_rms * 0.97 + rms * 0.03

        now = time.monotonic()

        # Case 1: Baymax is actively speaking (TTS playback) -> adaptive echo protection + duck-then-verify barge-in
        if not self._playback_active and self.state != "speaking" and now < self._echo_cooldown_until_ts:
            return
        if self._playback_active or self.state == "speaking":
            # Track actual acoustic playback floor across ALL playback frames (not only silence!)
            if self._playback_active:
                self._playback_noise_floor = max(
                    0.02, self._playback_noise_floor * 0.90 + rms * 0.10
                )
            if not bool(self.cfg.get("voice_interruption_enabled", True)):
                return

            barge_sens = max(0.1, min(0.95, float(self.cfg.get("voice_interruption_sensitivity") or 0.65)))
            barge_rms_thresh = max(0.032, self._playback_noise_floor * (2.35 - 0.85 * barge_sens))

            # Fast KWS interrupt ('BAYMAX_STOP') when signal clearly clears speaker floor
            if self._wake_engine is not None and rms >= max(0.025, self._playback_noise_floor * 1.25):
                det = self._wake_engine.process_audio(frame_16k)
                if det and det.is_interrupt and (now - self._last_wake_ts) > 1.2:
                    self._last_wake_ts = now
                    self._schedule_coro(
                        self.handle_barge_in(
                            reason=f"Wake interrupt ({det.phrase})",
                            capture_redirect=False,
                        )
                    )
                    return

            # Duck speaker volume cleanly when sustained close speech clears speaker floor, then verify BEFORE killing turn!
            if is_speech and rms >= barge_rms_thresh:
                self._barge_chunks.append(frame_16k)
                self._barge_speech_ms += int(len(frame_16k) * 1000 / 16000)
                self._barge_last_speech_ts = now
                if self._barge_speech_ms >= 160 and not self._barge_ducking:
                    self._barge_ducking = True
                    self._schedule_broadcast({"type": "tts_duck", "ducked": True})
                if sum(len(c) for c in self._barge_chunks) >= int(16000 * 1.6):
                    self._flush_barge_check()
            elif self._barge_chunks and (now - self._barge_last_speech_ts) >= 0.36:
                self._flush_barge_check()
            elif not is_speech and self._barge_ducking and not self._barge_chunks and not self._barge_checking:
                self._barge_ducking = False
                self._schedule_broadcast({"type": "tts_duck", "ducked": False})
            return

        self._barge_chunks.clear()
        self._barge_speech_ms = 0
        if self._barge_ducking:
            self._barge_ducking = False
            self._schedule_broadcast({"type": "tts_duck", "ducked": False})

        # Case 2: Standby -> local offline wake-word spotter with adaptive ambient noise gate
        if self.state == "standby":
            if self._wake_engine is None:
                return
            t_kws = time.perf_counter()
            det = self._wake_engine.process_audio(frame_16k)
            kws_ms = round((time.perf_counter() - t_kws) * 1000.0, 2)
            if det and not det.is_interrupt and rms >= max(0.0015, self._ambient_noise_rms * 1.6) and (now - self._last_wake_ts) >= 1.4:
                self._last_wake_ts = now
                self.latency_metrics["wake_detect_ms"] = kws_ms
                self._enter_listening_from_wake(det)
            return

        # Case 3: Listening / Followup -> capture continuous speech cleanly until crisp VAD trailing silence
        if self.state in ("wake_detected", "listening", "followup"):
            self._listening_peak_rms = max(self._listening_peak_rms, rms)
            min_followup_rms = max(0.0025, self._ambient_noise_rms * 1.8)
            speech_here = is_speech and (self.state != "followup" or rms >= min_followup_rms)
            if self.state == "followup" and not self._utterance_speech_seen and not speech_here:
                # Avoid filling follow-up buffer with ambient noise before user actually starts speaking
                return

            self._utterance_chunks.append(frame_16k)
            if speech_here:
                self._utterance_speech_seen = True
                self._utterance_speech_ms += int(len(frame_16k) * 1000 / 16000)
                self._last_speech_ts = now
                if self.state in ("wake_detected", "followup"):
                    self.state = "listening"
                    self._schedule_broadcast_status()

            elapsed = now - self._state_entered_ts
            total_samples = sum(len(c) for c in self._utterance_chunks)
            end_silence_s = compute_adaptive_silence_s(
                int(self.cfg.get("voice_end_silence_ms") or 520),
                self._utterance_speech_ms,
            )
            self.latency_metrics["endpointing_ms"] = round(end_silence_s * 1000.0, 1)
            min_speech_ms = 220 if self.state == "followup" else 140

            # Max single utterance safeguard (18s)
            if total_samples >= 16000 * 18:
                self._dispatch_captured_utterance(source="max_length")
                return

            # Crisp trailing silence endpointing once user has spoken sustained speech
            if self._utterance_speech_seen and self._utterance_speech_ms >= min_speech_ms:
                if (now - self._last_speech_ts) >= end_silence_s:
                    self._dispatch_captured_utterance(source="vad_end")
                    return
            elif self.state in ("wake_detected", "listening") and elapsed >= 5.5 and not self._utterance_speech_seen:
                # User said "Hey Baymax" or pressed mic with no audible speech -> surface zero-signal hint if mic was dead
                dev_label = self._capture.current_device_name or "microphone"
                msg = (
                    f"No audio detected on '{dev_label}' (check mic mute or Settings)."
                    if self._listening_peak_rms < 0.0002
                    else "No command detected; returning to standby."
                )
                self._utterance_chunks.clear()
                self._capture_after_barge = False
                self.state = "standby"
                self._schedule_broadcast({"type": "voice_timeout", "message": msg, "silent_mic": self._listening_peak_rms < 0.0002})
                self._schedule_broadcast_status()

    def _enter_listening_from_wake(self, det: WakeDetection) -> None:
        # Preserve small 0.35s tail of pre-roll so continuous 'Hey Baymax, check...' never clips the start of the command
        pre_frames = list(self._pre_roll)[-9:]
        self._utterance_chunks = list(pre_frames)
        self._utterance_speech_seen = False
        self._utterance_speech_ms = 0
        self._listening_peak_rms = 0.0
        self._last_speech_ts = time.monotonic()
        self._state_entered_ts = time.monotonic()
        self._capture_after_barge = False
        self.last_wake_at = utc_now().isoformat()
        self.state = "wake_detected"
        self.followup_remaining_s = 0
        self._recent_detections.appendleft(
            {
                "timestamp": self.last_wake_at,
                "phrase": det.phrase,
                "engine": det.engine_id,
                "confidence": det.confidence,
                "rms": round(self.live_rms, 4),
                "ambient_rms": round(self._ambient_noise_rms, 4),
            }
        )
        logger.info(f"Wake phrase detected locally via {det.engine_id}: '{det.phrase}' (conf={det.confidence})")
        self._schedule_broadcast(
            {
                "type": "wake_detected",
                "phrase": det.phrase,
                "engine": det.engine_id,
                "confidence": det.confidence,
                "timestamp": self.last_wake_at,
            }
        )
        self._schedule_broadcast_status()
        # Transition wake_detected -> listening shortly after eye animation pulse if user stays listening
        self._schedule_coro(self._pulse_wake_to_listening())

    async def _pulse_wake_to_listening(self) -> None:
        await asyncio.sleep(0.32)
        if self.state == "wake_detected":
            self.state = "listening"
            await self.broadcast_status()

    def _flush_barge_check(self) -> None:
        if self._barge_checking or not self._barge_chunks:
            self._barge_chunks.clear()
            self._barge_speech_ms = 0
            return
        audio = np.concatenate(self._barge_chunks).astype(np.float32)
        self._barge_chunks.clear()
        self._barge_speech_ms = 0
        if len(audio) < 3200:  # < 0.2s
            if self._barge_ducking:
                self._barge_ducking = False
                self._schedule_broadcast({"type": "tts_duck", "ducked": False})
            return
        self._barge_checking = True
        self._schedule_coro(self._verify_barge_audio(audio))

    async def _verify_barge_audio(self, audio_16k: np.ndarray) -> None:
        try:
            model_size = str(self.cfg.get("stt_model_size") or "distil-small.en")
            res = await stt_service.transcribe_pcm_float32(audio_16k, model_size=model_size, use_vad=False, fast=True)
            text = (res.get("text") or "").strip()
            if not text:
                return
            intent, redirect_prompt = classify_barge_in_intent(
                text,
                active_tts_text=self._playback_text if bool(self.cfg.get("voice_echo_suppression", True)) else "",
                wake_phrase=str(self.cfg.get("voice_wake_phrase") or "Hey Baymax"),
            )
            if intent == "echo":
                logger.debug(f"Ignored speaker self-echo during playback: {text!r}")
                return
            if intent in ("stop", "never_mind"):
                logger.info(f"Voice barge-in confirmed during playback: {text!r} ({intent})")
                await self.handle_barge_in(reason=f"User interrupted ({text})", capture_redirect=False)
                return
            if intent == "redirect" and redirect_prompt and len(redirect_prompt.split()) >= 2:
                logger.info(f"Voice barge-in topic redirect: {redirect_prompt!r}")
                await self.handle_barge_in(reason=f"User redirected ({redirect_prompt})", capture_redirect=False)
                await self.execute_voice_turn(redirect_prompt, source="barge_in_redirect")
        except Exception as exc:
            logger.debug(f"Barge-in verification error: {exc}")
        finally:
            self._barge_checking = False
            if self._barge_ducking:
                self._barge_ducking = False
                await self.broadcast({"type": "tts_duck", "ducked": False})

    def _dispatch_captured_utterance(self, source: str) -> None:
        if not self._utterance_chunks:
            self.state = "standby"
            self._schedule_broadcast_status()
            return
        self._speech_end_perf = time.perf_counter()
        audio_16k = np.concatenate(self._utterance_chunks).astype(np.float32)
        self._utterance_chunks.clear()
        self._utterance_speech_seen = False
        self._utterance_speech_ms = 0
        self._listening_peak_rms = 0.0
        was_followup = self.state == "followup"
        was_barge = self._capture_after_barge
        self._capture_after_barge = False
        self.state = "processing"
        self.stt_active = True
        self._schedule_broadcast_status()
        self._schedule_coro(
            self._process_utterance_audio(
                audio_16k,
                is_followup=was_followup,
                trigger_source=("barge_in" if was_barge else source),
            )
        )

    async def _process_utterance_audio(
        self,
        audio_16k: np.ndarray,
        is_followup: bool = False,
        trigger_source: str = "wake",
    ) -> None:
        lock = self._process_lock or asyncio.Lock()
        async with lock:
            try:
                model_size = str(self.cfg.get("stt_model_size") or "distil-small.en")
                t_stt0 = time.perf_counter()
                res = await stt_service.transcribe_pcm_float32(audio_16k, model_size=model_size, use_vad=False)
                stt_ms = round((time.perf_counter() - t_stt0) * 1000.0, 1)
                self.latency_metrics["stt_ms"] = stt_ms
                self._latency_tracker.record("stt_ms", stt_ms)
                self._latency_tracker.record("endpointing_ms", self.latency_metrics.get("endpointing_ms"))
                raw_text = (res.get("text") or "").strip()
                self.stt_active = False

                if not raw_text:
                    if not is_followup and trigger_source not in ("timeout", "barge_in"):
                        self.state = "listening"
                        self._utterance_chunks.clear()
                        self._utterance_speech_seen = False
                        self._state_entered_ts = time.monotonic()
                        await self.broadcast_status()
                        return
                    self._enter_standby_or_resume_followup(is_followup)
                    return

                # Special fast-path if utterance came right after interrupting Baymax's own TTS playback
                if trigger_source == "barge_in":
                    barge_kind, redirect_prompt = classify_barge_in_intent(
                        raw_text,
                        active_tts_text=self._playback_text if bool(self.cfg.get("voice_echo_suppression", True)) else "",
                        wake_phrase=str(self.cfg.get("voice_wake_phrase") or "Hey Baymax"),
                    )
                    if barge_kind in ("echo", "stop", "never_mind"):
                        logger.info(f"Barge-in classified as {barge_kind}: {raw_text!r}")
                        self.state = "standby"
                        await self.broadcast_status()
                        return
                    if barge_kind == "redirect" and redirect_prompt:
                        await self.execute_voice_turn(redirect_prompt, source="barge_in_redirect")
                        return

                # Self-echo safety guard even right after playback tail
                if bool(self.cfg.get("voice_echo_suppression", True)) and (
                    time.monotonic() < self._echo_cooldown_until_ts + 0.8
                ) and is_playback_self_echo(raw_text, self._playback_text):
                    logger.debug(f"Discarded trailing speaker echo: {raw_text!r}")
                    self._enter_standby_or_resume_followup(is_followup)
                    return

                # Check end/sleep commands in follow-up mode ('Thanks, Baymax', 'That's all', 'Go to sleep', 'Stop listening')
                if is_sleep_or_end_phrase(raw_text):
                    logger.info(f"Conversational end phrase received: {raw_text!r}")
                    self.last_transcript = raw_text
                    await self.broadcast({"type": "voice_transcript", "text": raw_text, "is_final": True, "source": "end_phrase"})
                    self.followup_remaining_s = 0
                    self.state = "standby"
                    await self.broadcast({"type": "voice_session_ended", "message": "Returning to standby."})
                    await self.broadcast_status()
                    return

                # Strip leading wake phrase cleanly ("Hey Baymax, check Minecraft" -> "check Minecraft")
                cleaned = raw_text if is_followup else strip_wake_prefix(
                    raw_text, wake_phrase=str(self.cfg.get("voice_wake_phrase") or "Hey Baymax")
                )

                if not cleaned:
                    # User only spoke "Hey Baymax" cleanly -> keep listening for actual command
                    self.state = "listening"
                    self._utterance_chunks.clear()
                    self._utterance_speech_seen = False
                    self._state_entered_ts = time.monotonic()
                    await self.broadcast({"type": "voice_transcript", "text": "Listening...", "is_final": False, "source": "wake_only"})
                    await self.broadcast_status()
                    return

                # Explicit verbal stop/cancel while not speaking
                if classify_interruption(cleaned) in ("stop", "never_mind") and len(cleaned.split()) <= 3:
                    self.state = "standby"
                    await self.broadcast_status()
                    return

                # Voice confirmation for pending non-sensitive memory candidates ("yes, remember that")
                if re.match(
                    r"^(?:yes|yeah|yep|sure|okay|ok)[,\s]+(?:please\s+)?(?:remember\s+that|save\s+that(?:\s+memory)?|confirm\s+memory)[\s!.,?]*$",
                    cleaned,
                    re.IGNORECASE,
                ):
                    from backend.db.database import MemoryRecord
                    from backend.memory.manager import SENSITIVE_PATTERN, approve_memory_record

                    confirmed_text = None
                    with SessionLocal() as mem_db:
                        q = mem_db.query(MemoryRecord).filter(
                            MemoryRecord.approved == False,
                            MemoryRecord.superseded_by.is_(None),
                        )
                        cand = None
                        if self._active_conversation_id:
                            cand = (
                                q.filter(MemoryRecord.source_conversation_id == self._active_conversation_id)
                                .order_by(MemoryRecord.created_at.desc())
                                .first()
                            )
                        if cand is None:
                            cand = q.order_by(MemoryRecord.created_at.desc()).first()
                        if cand is not None:
                            if cand.sensitivity == "sensitive" or SENSITIVE_PATTERN.search(cand.content or ""):
                                confirmed_text = "That memory contains sensitive information, so please review and approve it in the Memory Inbox."
                            else:
                                approve_memory_record(mem_db, cand)
                                confirmed_text = f"Okay, I've saved that to your memory: {cand.content[:120]}"
                    if confirmed_text:
                        self.last_transcript = cleaned
                        await self.broadcast(
                            {"type": "voice_transcript", "text": cleaned, "is_final": True, "source": "memory_confirm"}
                        )
                        await self.broadcast(
                            {
                                "type": "voice_response_done",
                                "conversation_id": self._active_conversation_id,
                                "text": confirmed_text,
                            }
                        )
                        self.state = "standby"
                        await self.broadcast_status()
                        return

                # Hands-free voice approval response when a Protected action is awaiting confirmation
                if self._pending_voice_approval is not None:
                    appr = self._pending_voice_approval
                    self._pending_voice_approval = None
                    decision = parse_voice_approval_decision(cleaned)
                    approve_flag = decision == "approve"
                    reply_msg = "Okay, cancelled."
                    if self._app is not None:
                        try:
                            from backend.security.credentials import get_or_create_api_token

                            transport = httpx.ASGITransport(app=self._app)
                            async with httpx.AsyncClient(
                                transport=transport,
                                base_url="http://127.0.0.1:8420",
                                headers={"Authorization": f"Bearer {get_or_create_api_token()}"},
                                timeout=30.0,
                            ) as client:
                                resp = await client.post(
                                    f"/api/tools/approvals/{appr['id']}/decide",
                                    json={"approve": approve_flag},
                                )
                                if resp.status_code == 200:
                                    data = resp.json()
                                    if approve_flag:
                                        reply_msg = (
                                            (data.get("agent_resume") or {}).get("response")
                                            or f"Approved and completed {appr.get('tool_name', 'action')}."
                                        )
                                else:
                                    reply_msg = "That approval could not be completed. Please check the screen."
                        except Exception as exc:
                            logger.debug(f"Voice approval decide error: {exc}")
                            reply_msg = "I could not process that approval. Please check the screen."
                    await self.broadcast(
                        {
                            "type": "voice_response_done",
                            "conversation_id": self._active_conversation_id,
                            "text": reply_msg,
                        }
                    )
                    if not any(meta.get("playback_capable") for meta in self._ui_clients.values()):
                        await self._play_local_tts_headless(reply_msg)
                    await self._after_response_enter_followup()
                    return

                # Active reminder follow-up: "snooze [N minutes]" or "done" / "got it"
                if self._active_reminder is not None:
                    rem_reply = await self._handle_active_reminder_voice_reply(cleaned)
                    if rem_reply is not None:
                        await self.broadcast(
                            {
                                "type": "voice_response_done",
                                "conversation_id": self._active_conversation_id,
                                "text": rem_reply,
                            }
                        )
                        if not any(meta.get("playback_capable") for meta in self._ui_clients.values()):
                            await self._play_local_tts_headless(rem_reply)
                        await self._after_response_enter_followup()
                        return

                # Voice feedback commands: "that was wrong" / "good answer"
                if re.match(
                    r"^(?:that\s+was\s+wrong|wrong\s+answer|bad\s+answer|good\s+answer|nice\s+answer|great\s+answer)[\s!.,?]*$",
                    cleaned,
                    re.IGNORECASE,
                ):
                    is_good = bool(re.match(r"^(?:good|nice|great)", cleaned, re.IGNORECASE))
                    from backend.db.database import FeedbackEntry, Message

                    with SessionLocal() as db:
                        last_msg = (
                            db.query(Message)
                            .filter(
                                Message.conversation_id == self._active_conversation_id,
                                Message.role == "assistant",
                            )
                            .order_by(Message.created_at.desc())
                            .first()
                            if self._active_conversation_id
                            else None
                        )
                        db.add(
                            FeedbackEntry(
                                message_id=last_msg.id if last_msg else None,
                                conversation_id=self._active_conversation_id,
                                rating="up" if is_good else "down",
                                tags_json=json.dumps(["voice_feedback"]),
                                response_text=last_msg.content if last_msg else self._playback_text,
                                trace_json=getattr(last_msg, "trace_json", None) if last_msg else None,
                            )
                        )
                        db.commit()
                    fb_reply = "Thanks for the feedback." if is_good else "Got it — I logged that response for review."
                    await self.broadcast(
                        {
                            "type": "voice_response_done",
                            "conversation_id": self._active_conversation_id,
                            "text": fb_reply,
                        }
                    )
                    if not any(meta.get("playback_capable") for meta in self._ui_clients.values()):
                        await self._play_local_tts_headless(fb_reply)
                    await self._after_response_enter_followup()
                    return

                # Proactive summary voice command: "what did I miss?"
                if re.search(
                    r"\b(what\s+did\s+i\s+miss|catch\s+me\s+up|any\s+missed\s+notifications|unread\s+notifications)\b",
                    cleaned,
                    re.IGNORECASE,
                ):
                    from backend.services.proactive_speech import build_what_did_i_miss_summary

                    with SessionLocal() as db:
                        missed_summary = build_what_did_i_miss_summary(db)
                    await self.broadcast(
                        {
                            "type": "voice_response_done",
                            "conversation_id": self._active_conversation_id,
                            "text": missed_summary,
                        }
                    )
                    if not any(meta.get("playback_capable") for meta in self._ui_clients.values()):
                        await self._play_local_tts_headless(missed_summary)
                    await self._after_response_enter_followup()
                    return

                await self.execute_voice_turn(cleaned, source=("followup" if is_followup else trigger_source))
            except Exception as exc:
                self.stt_active = False
                self.last_error = str(exc)
                self.state = "error"
                logger.error(f"Voice utterance processing error: {exc}")
                await self.broadcast({"type": "voice_error", "error": self.last_error})
                await self.broadcast_status()

    def set_active_reminder(self, title: str, message: str) -> None:
        self._active_reminder = {
            "title": title,
            "message": message,
            "set_at": time.monotonic(),
        }

    async def _handle_active_reminder_voice_reply(self, transcript: str) -> Optional[str]:
        rem = self._active_reminder
        if rem is None:
            return None
        # Expire active reminder context after 5 minutes
        if (time.monotonic() - float(rem.get("set_at", 0))) > 300.0:
            self._active_reminder = None
            return None

        low = " ".join((transcript or "").strip().lower().split())
        if re.match(r"^(?:done|got it|okay done|dismiss|thank you|thanks|all set)[\s!.,?]*$", low):
            self._active_reminder = None
            return f"Marked '{rem['title']}' as done."

        m_snooze = re.search(r"\bsnooze(?:\s+(?:for\s+)?(\d+)\s*(?:minutes?|mins?))?\b", low)
        if m_snooze:
            mins = max(1, min(180, int(m_snooze.group(1) or 10)))
            self._active_reminder = None
            try:
                from backend.automations.scheduler import baymax_scheduler
                from backend.db.database import ScheduledTask

                run_dt = utc_now() + timedelta(minutes=mins)
                with SessionLocal() as db:
                    task = ScheduledTask(
                        name=f"Snoozed: {rem['title'][:60]}",
                        description=f"Snoozed reminder: {rem['message']}",
                        task_type="routine",
                        routine_key="spoken_reminder",
                        schedule_type="once",
                        run_at=run_dt,
                        cron_expression="0 9 * * *",
                        timezone=settings.timezone,
                        prompt_or_config=json.dumps({"message": rem["message"]}),
                        approval_status="approved",
                        enabled=True,
                    )
                    db.add(task)
                    db.commit()
                baymax_scheduler.reload_jobs_from_db()
            except Exception as exc:
                logger.debug(f"Snooze scheduling failed: {exc}")
            return f"Snoozed '{rem['title']}' for {mins} minutes."
        return None

    def _enter_standby_or_resume_followup(self, was_followup: bool) -> None:
        if was_followup and bool(self.cfg.get("voice_continuous_mode", True)) and time.monotonic() < self._followup_deadline_ts:
            self.state = "followup"
            self._state_entered_ts = time.monotonic()
        else:
            self.state = "standby"
            self.followup_remaining_s = 0
        self._schedule_broadcast_status()

    # ---------- Shared Conversation + Agent + TTS Execution ----------

    async def execute_voice_turn(self, prompt_text: str, source: str = "wake") -> None:
        """Run transcribed voice command through Baymax's existing chat/agent/tool/TTS pipeline."""
        clean = prompt_text.strip()
        if not clean:
            self.state = "standby"
            await self.broadcast_status()
            return

        self.last_transcript = clean
        self.state = "processing"
        self.followup_remaining_s = 0
        await self.broadcast(
            {"type": "voice_transcript", "text": clean, "is_final": True, "source": source}
        )
        await self.broadcast_status()

        # Cancel any prior leftover turn
        if self._active_turn_task and not self._active_turn_task.done():
            self._active_turn_task.cancel()

        self._streaming_turn = True
        self._playback_text = ""
        self._ui_playback_confirmed = False
        self._ui_playback_finished = False

        async def _run_turn() -> None:
            conv_id = self._preferred_conversation_id or self._active_conversation_id
            model = self._preferred_model
            try:
                with SessionLocal() as db:
                    if not model:
                        model = str(_get_app_setting(db, "selected_model", settings.default_model))

                    # Auto-rotate idle voice conversations after N hours, carrying a summary forward
                    if conv_id and not self._preferred_conversation_id:
                        existing_conv = db.query(Conversation).filter(Conversation.id == conv_id).first()
                        if existing_conv and existing_conv.updated_at:
                            rotate_hours = float(_get_app_setting(db, "voice_conversation_rotate_hours", 4) or 4)
                            if rotate_hours > 0:
                                last_dt = existing_conv.updated_at
                                if last_dt.tzinfo is None:
                                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                                if (utc_now() - last_dt) >= timedelta(hours=rotate_hours):
                                    from backend.agents.conversation_memory import (
                                        maybe_update_conversation_summary,
                                        sync_conversation_fts,
                                    )
                                    await maybe_update_conversation_summary(db, existing_conv, force=True)
                                    db.refresh(existing_conv)
                                    carried = (existing_conv.summary or "").strip()
                                    new_conv = Conversation(
                                        title=clean[:56] + ("..." if len(clean) > 56 else ""),
                                        model=model,
                                        summary=(
                                            f"Carried over from previous voice session ({existing_conv.title}):\n{carried}"
                                            if carried
                                            else None
                                        ),
                                        summary_updated_at=utc_now() if carried else None,
                                    )
                                    db.add(new_conv)
                                    db.commit()
                                    db.refresh(new_conv)
                                    if carried:
                                        sync_conversation_fts(db, new_conv)
                                        db.commit()
                                    conv_id = new_conv.id
                        elif existing_conv is None:
                            conv_id = None

                    if not conv_id:
                        conv = Conversation(title=clean[:56] + ("..." if len(clean) > 56 else ""), model=model)
                        db.add(conv)
                        db.commit()
                        db.refresh(conv)
                        conv_id = conv.id
                    self._active_conversation_id = conv_id

                await self.broadcast(
                    {"type": "voice_turn_start", "conversation_id": conv_id, "prompt": clean, "model": model}
                )

                full_response = ""
                if self._app is None:
                    logger.warning("VoiceCoordinator has no FastAPI app attached; skipping turn execution.")
                    self.state = "standby"
                    await self.broadcast_status()
                    return

                turn_t0 = time.perf_counter()
                first_tok_logged = False
                self._turn_first_audio_recorded = False
                ack_played = False
                tool_started_t: Optional[float] = None
                total_tool_ms = 0.0
                voice_approval_pending: Optional[Dict[str, Any]] = None

                with SessionLocal() as cfg_db:
                    tts_cfg = tts_service.read_config(cfg_db)
                has_ui_playback = any(meta.get("playback_capable") for meta in self._ui_clients.values())
                should_speak = bool(tts_cfg.get("enabled", True)) and bool(tts_cfg.get("auto_speak", True))
                headless_stream: Optional[HeadlessTTSStreamer] = None

                def _record_first_audio_now() -> None:
                    if not self._turn_first_audio_recorded:
                        self._turn_first_audio_recorded = True
                        if self._speech_end_perf is not None:
                            ttfa = round((time.perf_counter() - self._speech_end_perf) * 1000.0, 1)
                            self.latency_metrics["time_to_first_audio_ms"] = ttfa
                            self._latency_tracker.record("time_to_first_audio_ms", ttfa)

                async def _emit_ack(tool_id: Optional[str] = None) -> None:
                    nonlocal ack_played
                    if ack_played or first_tok_logged or not should_speak:
                        return
                    ack_played = True
                    phrase = self._ack_bank.choose_phrase(tool_id=tool_id)
                    if has_ui_playback:
                        await self.broadcast({"type": "voice_ack", "text": phrase})
                        return
                    pcm_entry = await self._ack_bank.get_pcm(phrase, tts_cfg)
                    if pcm_entry and not first_tok_logged:
                        arr, sr = pcm_entry
                        self._local_speaker_playing = True
                        self._playback_active = True
                        try:
                            from backend.services.voice.fast_voice import _default_play_chunk_sync

                            await asyncio.to_thread(
                                _default_play_chunk_sync,
                                arr,
                                sr,
                                lambda: (not self._playback_active) or first_tok_logged,
                            )
                        except Exception:
                            pass

                async def _ack_watchdog() -> None:
                    try:
                        await asyncio.sleep(0.70)
                        if not first_tok_logged and not ack_played:
                            await _emit_ack(None)
                    except asyncio.CancelledError:
                        pass

                ack_task = asyncio.create_task(_ack_watchdog())

                transport = httpx.ASGITransport(app=self._app)
                from backend.security.credentials import get_or_create_api_token
                auth_headers = {"Authorization": f"Bearer {get_or_create_api_token()}"}
                router_ms = round((time.perf_counter() - turn_t0) * 1000.0, 1)
                self.latency_metrics["router_ms"] = router_ms
                self._latency_tracker.record("router_ms", router_ms)

                try:
                    async with httpx.AsyncClient(
                        transport=transport,
                        base_url="http://127.0.0.1:8420",
                        headers=auth_headers,
                        timeout=120.0,
                    ) as client:
                        async with client.stream(
                            "POST",
                            f"/api/conversations/{conv_id}/messages/stream",
                            json={"content": clean, "model": model, "think": False, "voice_mode": True},
                        ) as resp:
                            if resp.status_code >= 400:
                                body = await resp.aread()
                                raise RuntimeError(f"Chat turn error ({resp.status_code}): {body.decode('utf-8', 'ignore')[:200]}")

                            async for line in resp.aiter_lines():
                                if not line or not line.startswith("data:"):
                                    continue
                                raw_ev = line[5:].strip()
                                try:
                                    ev = json.loads(raw_ev)
                                except Exception:
                                    continue
                                etype = ev.get("type")
                                if etype == "token":
                                    if not first_tok_logged:
                                        first_tok_logged = True
                                        if not ack_task.done():
                                            ack_task.cancel()
                                        ttft = round((time.perf_counter() - turn_t0) * 1000.0, 1)
                                        self.latency_metrics["ai_ttft_ms"] = ttft
                                        self._latency_tracker.record("ai_ttft_ms", ttft)
                                        if self._speech_end_perf is not None:
                                            self.latency_metrics["last_e2e_ms"] = round((time.perf_counter() - self._speech_end_perf) * 1000.0, 1)
                                        if not has_ui_playback and should_speak:
                                            self.state = "speaking"
                                            self._playback_active = True
                                            self._local_speaker_playing = True
                                            headless_stream = HeadlessTTSStreamer(
                                                cfg=tts_cfg,
                                                utterance_id=f"headless_{int(time.time() * 1000)}",
                                                on_first_audio=_record_first_audio_now,
                                            )
                                            self._headless_streamer = headless_stream
                                            headless_stream.start()
                                    delta = str(ev.get("delta") or "")
                                    full_response += delta
                                    self._playback_text = full_response
                                    if headless_stream is not None:
                                        await headless_stream.append_token(delta)
                                    await self.broadcast({"type": "voice_response_delta", "conversation_id": conv_id, "delta": delta})
                                elif etype == "tool_event":
                                    ev_obj = ev.get("event") or {}
                                    if ev_obj.get("status") == "running" and tool_started_t is None:
                                        tool_started_t = time.perf_counter()
                                        if not first_tok_logged and not ack_played:
                                            asyncio.create_task(_emit_ack(ev_obj.get("tool_id")))
                                    elif tool_started_t is not None:
                                        total_tool_ms += (time.perf_counter() - tool_started_t) * 1000.0
                                        tool_started_t = None
                                        self.latency_metrics["tool_ms"] = round(total_tool_ms, 1)
                                        self._latency_tracker.record("tool_ms", round(total_tool_ms, 1))
                                    await self.broadcast({"type": "voice_tool_event", "event": ev_obj})
                                elif etype == "tool_approval_required":
                                    voice_approval_pending = ev.get("approval")
                                    await self.broadcast({"type": "voice_tool_approval", "approval": voice_approval_pending})
                                elif etype == "done" and isinstance(ev.get("message"), dict):
                                    full_response = str(ev["message"].get("content") or full_response)
                                    self._playback_text = full_response
                                    await self.broadcast(
                                        {
                                            "type": "voice_response_done",
                                            "conversation_id": conv_id,
                                            "text": full_response,
                                        }
                                    )
                                elif etype == "error":
                                    raise RuntimeError(str(ev.get("error") or "Assistant inference error"))
                                elif etype == "cancelled":
                                    self.state = "standby"
                                    await self.broadcast_status()
                                    return
                finally:
                    if not ack_task.done():
                        ack_task.cancel()

                self._playback_text = full_response
                self._streaming_turn = False
                with SessionLocal() as db:
                    log_activity(
                        "system",
                        f"Voice command executed ({source})",
                        details=clean[:160],
                        severity="info",
                        source_event="voice_activation",
                        related_conversation_id=conv_id,
                        db=db,
                    )

                # Handle hands-free voice approval prompt if a Protected action paused this turn
                if voice_approval_pending:
                    allow_destructive = bool(self.cfg.get("voice_allow_destructive_approvals", False))
                    if is_destructive_approval(voice_approval_pending) and not allow_destructive:
                        spoken_prompt = "That action is destructive and requires manual confirmation on screen."
                        self._pending_voice_approval = None
                    else:
                        spoken_prompt = summarize_approval_for_voice(voice_approval_pending)
                        self._pending_voice_approval = voice_approval_pending
                    if headless_stream is not None:
                        await headless_stream.finish()
                        self._headless_streamer = None
                        self._local_speaker_playing = False
                    if should_speak and not has_ui_playback:
                        await self._play_local_tts_headless(spoken_prompt)
                    else:
                        await self.broadcast({"type": "voice_approval_prompt", "text": spoken_prompt, "approval": voice_approval_pending})
                    await self._after_response_enter_followup()
                    return

                # Finish headless streaming TTS or synchronize UI playback
                if headless_stream is not None:
                    try:
                        await headless_stream.finish()
                    finally:
                        self._headless_streamer = None
                        self._local_speaker_playing = False
                        self._playback_active = False
                        self._echo_cooldown_until_ts = time.monotonic() + 0.45
                elif full_response.strip() and should_speak:
                    if has_ui_playback:
                        if not self._ui_playback_finished:
                            self.state = "speaking"
                            self._playback_active = True
                            self._playback_noise_floor = max(self._playback_noise_floor, 0.04)
                            await self.broadcast_status()
                            wait_start = time.monotonic()
                            while self._playback_active and (time.monotonic() - wait_start) < 90.0:
                                if not self._ui_playback_confirmed and (time.monotonic() - wait_start) >= 5.0:
                                    logger.debug("UI did not start TTS audio within 5s; releasing speaking lock.")
                                    self._playback_active = False
                                    break
                                await asyncio.sleep(0.15)
                    else:
                        await self._play_local_tts_headless(full_response)

                if self.state in ("speaking", "processing"):
                    await self._after_response_enter_followup()

            except asyncio.CancelledError:
                logger.info("Active voice turn cancelled due to interruption.")
                raise
            except Exception as exc:
                self.last_error = str(exc)
                self.state = "error"
                await self.broadcast({"type": "voice_error", "error": self.last_error})
                await self.broadcast_status()
            finally:
                self._streaming_turn = False

        self._active_turn_task = asyncio.create_task(_run_turn())

    async def _play_local_tts_headless(self, text: str) -> None:
        """Speak response on host speakers using the shared PhraseStreamBuffer streaming TTS pipeline."""
        try:
            with SessionLocal() as db:
                cfg = tts_service.read_config(db)
            if not cfg.get("enabled", True) or not cfg.get("auto_speak", True):
                return
            self.state = "speaking"
            self._playback_active = True
            self._local_speaker_playing = True
            self._playback_text = text
            await self.broadcast_status()

            def _on_first() -> None:
                if not self._turn_first_audio_recorded and self._speech_end_perf is not None:
                    self._turn_first_audio_recorded = True
                    ttfa = round((time.perf_counter() - self._speech_end_perf) * 1000.0, 1)
                    self.latency_metrics["time_to_first_audio_ms"] = ttfa
                    self._latency_tracker.record("time_to_first_audio_ms", ttfa)

            streamer = HeadlessTTSStreamer(
                cfg=cfg,
                utterance_id=f"headless_once_{int(time.time() * 1000)}",
                on_first_audio=_on_first,
            )
            self._headless_streamer = streamer
            streamer.start()
            await streamer.append_token(text)
            await streamer.finish()
        except Exception as exc:
            logger.debug(f"Headless TTS playback skipped/error: {exc}")
        finally:
            self._headless_streamer = None
            self._local_speaker_playing = False
            self._playback_active = False
            self._echo_cooldown_until_ts = time.monotonic() + 0.45

    async def _after_response_enter_followup(self) -> None:
        if self.state in ("disabled", "muted"):
            await self.broadcast_status()
            return
        if not bool(self.cfg.get("voice_continuous_mode", True)):
            self.state = "standby"
            self.followup_remaining_s = 0
            await self.broadcast_status()
            return

        dur_s = max(5, min(60, int(self.cfg.get("voice_followup_seconds") or 15)))
        self._echo_cooldown_until_ts = max(self._echo_cooldown_until_ts, time.monotonic() + 0.75)
        self._followup_deadline_ts = time.monotonic() + dur_s
        self._state_entered_ts = time.monotonic()
        self._utterance_chunks.clear()
        self._utterance_speech_seen = False
        self._utterance_speech_ms = 0
        self._listening_peak_rms = 0.0
        self.followup_remaining_s = dur_s
        self.state = "followup"
        await self.broadcast({"type": "followup_started", "seconds": dur_s})
        await self.broadcast_status()

        if self._followup_ticker_task and not self._followup_ticker_task.done():
            self._followup_ticker_task.cancel()
        self._followup_ticker_task = asyncio.create_task(self._followup_countdown_loop())

    async def _followup_countdown_loop(self) -> None:
        try:
            while self.state == "followup":
                rem = int(max(0, round(self._followup_deadline_ts - time.monotonic())))
                self.followup_remaining_s = rem
                await self.broadcast_status()
                if rem <= 0:
                    if not self._utterance_speech_seen:
                        self.state = "standby"
                        self._utterance_chunks.clear()
                        await self.broadcast({"type": "followup_expired", "message": "Returned to standby."})
                        await self.broadcast_status()
                    break
                await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pass

    async def handle_barge_in(
        self,
        reason: str = "User interrupted speech",
        return_to: str = "standby",
        capture_redirect: bool = False,
    ) -> None:
        """Stop TTS & clear audio queues immediately (< 50ms IPC) while preserving protected computer tasks."""
        t0 = time.perf_counter()
        self._playback_active = False
        self._echo_cooldown_until_ts = time.monotonic() + (0.15 if capture_redirect else 0.45)
        self._barge_chunks.clear()
        self._barge_speech_ms = 0
        if self._headless_streamer is not None:
            self._headless_streamer.cancel(reason=reason)
            self._headless_streamer = None
        if self._local_speaker_playing:
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
            self._local_speaker_playing = False

        tts_service.cancel_session(reason=reason)
        if self._active_turn_task and not self._active_turn_task.done():
            self._active_turn_task.cancel()

        # Broadcast voice_interrupted FIRST so frontend Web Audio clears buffered chunks in < 30ms!
        next_state = "listening" if capture_redirect else return_to
        if self.state not in ("disabled", "muted"):
            self.state = next_state
        self.followup_remaining_s = 0
        await self.broadcast({"type": "voice_interrupted", "reason": reason, "state": self.state})
        self.latency_metrics["barge_in_latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)

        if self._active_conversation_id and self._app is not None:
            try:
                transport = httpx.ASGITransport(app=self._app)
                from backend.security.credentials import get_or_create_api_token
                auth_headers = {"Authorization": f"Bearer {get_or_create_api_token()}"}
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://127.0.0.1:8420",
                    headers=auth_headers,
                    timeout=5.0,
                ) as client:
                    # Uses /stop-speech so pending/protected computer AgentTasks remain intact
                    await client.post(f"/api/conversations/{self._active_conversation_id}/stop-speech")
            except Exception:
                pass

        await self.broadcast_status()

    async def calibrate_microphone(self, sample_seconds: float = 1.2) -> Dict[str, Any]:
        """Measure live ambient RMS noise floor vs speech threshold & recommend calibration parameters."""
        samples: List[float] = []
        end_t = time.monotonic() + max(0.5, min(3.0, float(sample_seconds)))
        while time.monotonic() < end_t:
            samples.append(self.live_rms)
            await asyncio.sleep(0.05)

        ambient = float(np.percentile(samples, 50)) if samples else self._ambient_noise_rms
        peak = max(samples) if samples else self._peak_speech_rms
        self._ambient_noise_rms = ambient
        recommended_gain = 1.0
        if ambient < 0.002 and peak < 0.02:
            recommended_gain = 1.4
        elif ambient > 0.03:
            recommended_gain = 0.8
        return {
            "ambient_noise_rms": round(ambient, 4),
            "peak_rms": round(peak, 4),
            "recommended_mic_gain": recommended_gain,
            "current_sensitivity": float(self.cfg.get("voice_wake_sensitivity") or 0.6),
            "device": self._capture.current_device_name or "Unknown",
        }

    # ---------- Manual Actions & Settings Test ----------

    async def trigger_manual_listen(self) -> Dict[str, Any]:
        """Allow single-click Mic UI button to reuse the same capture service without duplicate streams."""
        if self._playback_active:
            await self.handle_barge_in(reason="Manual mic trigger")
        if self.state in ("disabled", "muted"):
            raise RuntimeError("Wake/voice capture is muted or disabled.")
        if self._worker_ws is not None:
            await self._worker_ws.send_json({"type": "worker_trigger_listen"})
        else:
            pre_frames = list(self._pre_roll)[-4:]
            self._utterance_chunks = list(pre_frames)
            self._utterance_speech_seen = False
            self._utterance_speech_ms = 0
            self._listening_peak_rms = 0.0
            self._state_entered_ts = time.monotonic()
            self._last_speech_ts = time.monotonic()
            self.state = "listening"
            await self.broadcast_status()
        return {"status": "listening", "owner": self.get_status()["capture_owner"]}

    async def set_muted(self, muted: bool, db: Session) -> Dict[str, Any]:
        row = db.query(AppSetting).filter(AppSetting.key == "voice_wake_muted").first()
        if row:
            row.value_json = json.dumps(bool(muted))
            row.updated_at = utc_now()
        else:
            db.add(AppSetting(key="voice_wake_muted", value_json=json.dumps(bool(muted)), category="voice"))
        db.commit()
        self.cfg["voice_wake_muted"] = bool(muted)
        self.apply_runtime_config()
        return self.get_status()

    def set_playback_state(self, speaking: bool, text: str = "") -> None:
        self._playback_active = bool(speaking)
        if speaking:
            self._ui_playback_confirmed = True
            self._ui_playback_finished = False
            if not self._turn_first_audio_recorded and self._speech_end_perf is not None:
                self._turn_first_audio_recorded = True
                ttfa = round((time.perf_counter() - self._speech_end_perf) * 1000.0, 1)
                self.latency_metrics["time_to_first_audio_ms"] = ttfa
                self._latency_tracker.record("time_to_first_audio_ms", ttfa)
            if self.latency_metrics.get("tts_first_audio_ms") is not None:
                self._latency_tracker.record("tts_first_audio_ms", self.latency_metrics["tts_first_audio_ms"])
        else:
            self._ui_playback_finished = True
        if text:
            if not self._playback_text:
                self._playback_text = text
            elif text not in self._playback_text:
                self._playback_text = f"{self._playback_text} {text}"[-700:].strip()
        if speaking:
            self._playback_noise_floor = max(self._playback_noise_floor, 0.04)
            if self.state not in ("disabled", "muted"):
                self.state = "speaking"
            self._schedule_broadcast_status()
        else:
            self._echo_cooldown_until_ts = time.monotonic() + 0.75
            if self.state == "speaking" and not self._streaming_turn:
                self._schedule_coro(self._after_response_enter_followup())

    async def run_wake_self_test(self, phrase_override: Optional[str] = None) -> Dict[str, Any]:
        """Run an end-to-end offline wake-word self-test using configured engine + local audio buffer."""
        phrase = (phrase_override or str(self.cfg.get("voice_wake_phrase") or "Hey Baymax")).strip()
        engine_id = str(self.cfg.get("voice_wake_engine") or "sherpa_onnx").lower()
        sensitivity = float(self.cfg.get("voice_wake_sensitivity") or 0.6)
        model_path = str(self.cfg.get("voice_wake_model_path") or "").strip() or None

        eng = create_wake_word_engine(engine_id)
        t0 = time.perf_counter()
        try:
            eng.configure(phrase=phrase, sensitivity=sensitivity, model_path=model_path)
            # If capture already heard recent audio in pre-roll or synthesize a clean spoken probe locally
            from backend.services.tts.pipeline import tts_service

            with SessionLocal() as db:
                tts_cfg = tts_service.read_config(db)
            synth = await tts_service.synthesize_one_shot(phrase, {**tts_cfg, "tts_engine": "auto"})
            from backend.services.voice.vad import resample_to_16k_mono

            pcm_f32 = np.frombuffer(synth.pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            samples_16k = resample_to_16k_mono(pcm_f32, src_rate=synth.sample_rate or 24000, src_channels=1)
            samples_16k = np.concatenate([samples_16k, np.zeros(int(16000 * 0.55), dtype=np.float32)])

            detected = None
            for i in range(0, len(samples_16k), 1280):
                hit = eng.process_audio(samples_16k[i : i + 1280])
                if hit:
                    detected = hit
                    break

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": detected is not None,
                "engine": engine_id,
                "tested_phrase": phrase,
                "detected_keyword": detected.keyword if detected else None,
                "confidence": detected.confidence if detected else 0.0,
                "latency_ms": elapsed_ms,
                "live_rms": round(self.live_rms, 4),
                "message": (
                    f"Detected '{phrase}' cleanly offline via {engine_id} ({elapsed_ms} ms)."
                    if detected
                    else f"Engine initialized, but phrase '{phrase}' did not cross sensitivity {sensitivity}."
                ),
            }
        finally:
            eng.close()

    # ---------- WebSocket Hub (UI Clients + User-Session Worker) ----------

    async def register_ui_client(self, ws: WebSocket) -> None:
        self._ui_clients[ws] = {"playback_capable": True}
        await ws.send_json({"type": "voice_status", "data": self.get_status()})

    def unregister_ui_client(self, ws: WebSocket) -> None:
        self._ui_clients.pop(ws, None)

    async def handle_ui_message(self, ws: WebSocket, msg: Dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "ui_context":
            if msg.get("conversation_id"):
                self._preferred_conversation_id = str(msg["conversation_id"])
            if msg.get("model"):
                self._preferred_model = str(msg["model"])
            if "playback_capable" in msg:
                self._ui_clients[ws]["playback_capable"] = bool(msg["playback_capable"])
        elif mtype == "tts_playback":
            self.set_playback_state(
                speaking=bool(msg.get("speaking")),
                text=str(msg.get("text") or ""),
            )
        elif mtype == "interrupt":
            await self.handle_barge_in(reason="UI interrupt signal")

    async def register_worker(self, ws: WebSocket, info: Dict[str, Any]) -> None:
        self._worker_ws = ws
        self._worker_info = info
        self._capture.stop()
        if self.state in ("disabled", "muted", "error") and not self.cfg.get("voice_wake_muted"):
            self.state = "standby"
        self._push_worker_config()
        await self.broadcast_status()

    async def unregister_worker(self, ws: WebSocket) -> None:
        if self._worker_ws is ws:
            self._worker_ws = None
            self._worker_info = {}
            self.apply_runtime_config()
            await self.broadcast_status()

    async def handle_worker_event(self, payload: Dict[str, Any]) -> None:
        etype = payload.get("type")
        if etype == "worker_telemetry":
            self.live_rms = float(payload.get("live_rms", self.live_rms))
            self.vad_active = bool(payload.get("vad_active", self.vad_active))
            self._worker_info.update(
                {
                    "device_name": payload.get("device_name"),
                    "device_status": payload.get("device_status"),
                    "device_message": payload.get("device_message"),
                }
            )
            if payload.get("state"):
                self.state = str(payload["state"])
            await self.broadcast_status()
        elif etype == "worker_wake_detected":
            self.last_wake_at = utc_now().isoformat()
            self.state = "wake_detected"
            await self.broadcast({"type": "wake_detected", **payload})
            await self.broadcast_status()
        elif etype == "worker_utterance":
            pcm_bytes = bytes.fromhex(payload.get("pcm16_hex") or "")
            if pcm_bytes:
                arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                await self._process_utterance_audio(
                    arr,
                    is_followup=bool(payload.get("is_followup")),
                    trigger_source=str(payload.get("source") or "worker"),
                )
        elif etype == "worker_barge_in":
            await self.handle_barge_in(reason=str(payload.get("reason") or "Worker barge-in"))

    def _push_worker_config(self) -> None:
        if self._worker_ws is None:
            return
        self._schedule_coro(
            self._worker_ws.send_json(
                {
                    "type": "worker_config",
                    "config": self.cfg,
                    "playback_active": self._playback_active,
                }
            )
        )

    def _schedule_coro(self, coro: Any) -> None:
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self._loop)
        elif hasattr(coro, "close"):
            coro.close()

    def _schedule_broadcast(self, payload: Dict[str, Any]) -> None:
        self._schedule_coro(self.broadcast(payload))

    def _schedule_broadcast_status(self) -> None:
        self._schedule_coro(self.broadcast_status())

    async def broadcast_status(self) -> None:
        if self._worker_ws is not None:
            try:
                await self._worker_ws.send_json(
                    {
                        "type": "worker_state",
                        "state": self.state,
                        "playback_active": self._playback_active,
                        "interruption_enabled": bool(self.cfg.get("voice_interruption_enabled", True)),
                    }
                )
            except Exception:
                pass
        await self.broadcast({"type": "voice_status", "data": self.get_status()})

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        dead: List[WebSocket] = []
        for client_ws in list(self._ui_clients.keys()):
            try:
                await client_ws.send_json(payload)
            except Exception:
                dead.append(client_ws)
        for d in dead:
            self._ui_clients.pop(d, None)


voice_coordinator = VoiceCoordinator()
