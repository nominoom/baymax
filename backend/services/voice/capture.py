"""Single-owner hardware microphone capture with Session-0 guard, Mutex, and disconnect recovery."""
from __future__ import annotations

import ctypes
import os
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from backend.core.config import logger
from backend.services.voice.vad import HighPassGainFilter, resample_to_16k_mono

VOICE_CAPTURE_MUTEX_NAME = "Local\\BaymaxVoiceCaptureMutex"


def is_interactive_windows_session() -> bool:
    """Return False when running inside Windows Session 0 (pre-login boot service)."""
    if os.name != "nt":
        return True
    try:
        sid = ctypes.c_uint32(0)
        pid = ctypes.windll.kernel32.GetCurrentProcessId()
        ok = ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid))
        if ok and sid.value == 0:
            return False
    except Exception:
        pass
    return True


def acquire_voice_capture_mutex(mutex_name: str = VOICE_CAPTURE_MUTEX_NAME) -> object | None | bool:
    """Acquire a single-instance named Windows Mutex for microphone capture ownership."""
    if os.name != "nt":
        return None
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
    err = ctypes.windll.kernel32.GetLastError()
    if err == 183:  # ERROR_ALREADY_EXISTS
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
        return False
    return handle


def release_voice_capture_mutex(handle: object | None | bool) -> None:
    if os.name != "nt" or not handle or handle is True:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def list_input_devices(refresh: bool = False) -> List[Dict[str, Any]]:
    """Enumerate available microphone input devices via PortAudio / sounddevice."""
    try:
        import sounddevice as sd

        if refresh:
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass

        default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        hostapis = {i: h.get("name", "") for i, h in enumerate(sd.query_hostapis())}
        out: List[Dict[str, Any]] = []
        for idx, dev in enumerate(sd.query_devices()):
            if int(dev.get("max_input_channels", 0)) <= 0:
                continue
            api_name = hostapis.get(dev.get("hostapi", -1), "")
            # Filter noisy WDM-KS raw endpoints only if user prefers MME/WASAPI/DirectSound, but keep all selectable
            name = str(dev.get("name", f"Device {idx}")).strip()
            out.append(
                {
                    "id": str(idx),
                    "index": idx,
                    "name": name,
                    "hostapi": api_name,
                    "label": f"{name} ({api_name})" if api_name else name,
                    "channels": int(dev.get("max_input_channels", 1)),
                    "default_samplerate": int(float(dev.get("default_samplerate", 16000))),
                    "is_default": idx == default_in,
                }
            )
        return out
    except Exception as exc:
        logger.debug(f"Could not enumerate audio input devices: {exc}")
        return []


def _is_virtual_mapper(name: str) -> bool:
    low = (name or "").lower()
    return (
        "microsoft sound mapper" in low
        or "primary sound capture" in low
        or "stereo mix" in low
    )


def resolve_input_device(device_pref: str, refresh: bool = False) -> Optional[Dict[str, Any]]:
    """Resolve user setting ('default', device index, or substring name) preferring live hardware mics over virtual mappers."""
    devices = list_input_devices(refresh=refresh)
    if not devices:
        return None
    pref = (device_pref or "default").strip()
    if pref and pref.lower() != "default":
        for d in devices:
            if d["id"] == pref or d["label"].lower() == pref.lower() or d["name"].lower() == pref.lower():
                return d
        for d in devices:
            if pref.lower() in d["label"].lower():
                return d

    # 1. Prefer system default if it is a real hardware endpoint
    for d in devices:
        if d["is_default"] and not _is_virtual_mapper(d["name"]):
            return d

    # 2. If default points to a virtual mapper or unset after device hotplug, prefer non-virtual MME/WASAPI/DirectSound mic
    hw = [
        d for d in devices
        if not _is_virtual_mapper(d["name"])
        and "wdm-ks" not in (d.get("hostapi") or "").lower()
        and ("mic" in d["name"].lower() or "headset" in d["name"].lower() or "input" in d["name"].lower())
    ]
    if hw:
        for preferred_api in ("MME", "Windows WASAPI", "Windows DirectSound"):
            for d in hw:
                if d.get("hostapi") == preferred_api:
                    return d
        return hw[0]

    for d in devices:
        if d["is_default"]:
            return d
    return devices[0]


class MicrophoneCaptureLoop:
    """Resilient single-stream hardware mic reader with automatic disconnect/reconnect recovery."""

    def __init__(
        self,
        on_frame_16k: Callable[[np.ndarray], None],
        on_device_status: Optional[Callable[[str, Optional[str]], None]] = None,
    ) -> None:
        self._on_frame_16k = on_frame_16k
        self._on_device_status = on_device_status
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._device_pref: str = "default"
        self._mutex_handle: object | None | bool = None
        self._frame_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=96)
        self._running = False
        self._current_device_name: Optional[str] = None
        self._last_error: Optional[str] = None
        self._last_callback_ts: float = 0.0
        self._reconfigure_requested = threading.Event()
        self._filter = HighPassGainFilter()
        self.mic_gain: float = 1.0
        self.noise_filter_enabled: bool = True

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current_device_name(self) -> Optional[str]:
        return self._current_device_name

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    def start(self, device_pref: str = "default") -> bool:
        if self._thread and self._thread.is_alive():
            if device_pref != self._device_pref:
                self._device_pref = device_pref
                self._reconfigure_requested.set()
            return True

        if not is_interactive_windows_session():
            self._last_error = "Microphone capture skipped inside Windows Session 0 (pre-login)."
            logger.info(self._last_error)
            if self._on_device_status:
                self._on_device_status("session0_skipped", self._last_error)
            return False

        mutex = acquire_voice_capture_mutex()
        if mutex is False:
            self._last_error = "Another Baymax voice capture process already owns the microphone."
            logger.info(self._last_error)
            if self._on_device_status:
                self._on_device_status("delegated", self._last_error)
            return False

        self._mutex_handle = mutex
        self._device_pref = device_pref
        self._stop_event.clear()
        self._reconfigure_requested.clear()
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="BaymaxMicCapture", daemon=True)
        self._thread.start()
        return True

    def reconfigure_device(self, device_pref: str) -> None:
        self._device_pref = device_pref
        self._reconfigure_requested.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._reconfigure_requested.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        self._thread = None
        self._running = False
        release_voice_capture_mutex(self._mutex_handle)
        self._mutex_handle = None

    def _run_loop(self) -> None:
        import sounddevice as sd

        backoff_s = 1.5
        while not self._stop_event.is_set():
            self._reconfigure_requested.clear()
            # Always refresh PortAudio device list when (re)opening so hot-plugged USB mics are discovered immediately
            dev = resolve_input_device(self._device_pref, refresh=True)

            if dev is None:
                msg = "No microphone input device detected. Waiting for device connection..."
                if self._last_error != msg:
                    logger.warning(msg)
                self._last_error = msg
                self._current_device_name = None
                if self._on_device_status:
                    self._on_device_status("disconnected", msg)
                self._stop_event.wait(timeout=min(5.0, backoff_s))
                backoff_s = min(5.0, backoff_s * 1.4)
                continue

            src_rate = int(dev.get("default_samplerate", 16000) or 16000)
            src_ch = min(2, max(1, int(dev.get("channels", 1) or 1)))
            dev_idx = int(dev["index"])
            self._current_device_name = dev["label"]

            # Drain stale queue frames
            while not self._frame_queue.empty():
                try:
                    self._frame_queue.get_nowait()
                except queue.Empty:
                    break

            stream = None
            try:
                block_samples = max(256, int(round(src_rate * 0.04)))  # 40ms frames for crisp <150ms wake/barge latency

                def _callback(indata, frames, time_info, status):
                    self._last_callback_ts = time.monotonic()
                    if status:
                        logger.debug(f"Mic stream status: {status}")
                    try:
                        self._frame_queue.put_nowait(indata.copy())
                    except queue.Full:
                        pass

                stream = sd.InputStream(
                    device=dev_idx,
                    samplerate=src_rate,
                    channels=src_ch,
                    dtype="float32",
                    blocksize=block_samples,
                    callback=_callback,
                )
                stream.start()
                self._last_callback_ts = time.monotonic()
                self._last_error = None
                backoff_s = 1.5
                logger.info(
                    f"Voice microphone stream opened: '{dev['label']}' ({src_rate} Hz, {src_ch}ch -> 16kHz mono, 40ms frames)"
                )
                if self._on_device_status:
                    self._on_device_status("connected", dev["label"])

                zero_signal_since: Optional[float] = None
                silent_reported = False
                last_virtual_recheck = time.monotonic()
                while not self._stop_event.is_set() and not self._reconfigure_requested.is_set():
                    try:
                        raw = self._frame_queue.get(timeout=0.35)
                        now_loop = time.monotonic()
                        raw_peak = float(np.max(np.abs(raw))) if raw.size > 0 else 0.0
                        if raw_peak >= 1e-6:
                            zero_signal_since = None
                            if silent_reported:
                                silent_reported = False
                                if self._on_device_status:
                                    self._on_device_status("connected", dev["label"])
                        else:
                            if zero_signal_since is None:
                                zero_signal_since = now_loop
                            elif (now_loop - zero_signal_since) >= 8.0 and not silent_reported:
                                silent_reported = True
                                msg = (
                                    f"Zero audio signal on '{dev['label']}' — check microphone mute/gain "
                                    "or choose another input in Settings."
                                )
                                logger.warning(msg)
                                if self._on_device_status:
                                    self._on_device_status("silent", msg)
                                if self._device_pref.strip().lower() == "default" and _is_virtual_mapper(dev["name"]):
                                    # Try closing & refreshing PortAudio once to pick up any real hardware mic
                                    break

                        if (
                            self._device_pref.strip().lower() == "default"
                            and _is_virtual_mapper(dev["name"])
                            and (now_loop - last_virtual_recheck) >= 20.0
                        ):
                            # Check periodically without dropping active capture unless no real device was previously seen
                            last_virtual_recheck = now_loop
                            if silent_reported:
                                break

                        frame_16k = resample_to_16k_mono(raw, src_rate=src_rate, src_channels=src_ch)
                        if frame_16k.size > 0:
                            frame_16k = self._filter.process(
                                frame_16k,
                                gain=self.mic_gain,
                                enable_filter=self.noise_filter_enabled,
                            )
                            self._on_frame_16k(frame_16k)
                    except queue.Empty:
                        # Check for stalled/unplugged Windows WASAPI audio device
                        if time.monotonic() - self._last_callback_ts > 3.5:
                            raise OSError("Microphone audio stream stalled (possible unplug or device switch).")
                        continue

            except Exception as exc:
                self._last_error = str(exc)
                logger.warning(f"Microphone capture disconnected/failed ({self._last_error}); recovering...")
                if self._on_device_status:
                    self._on_device_status("disconnected", self._last_error)
                try:
                    list_input_devices(refresh=True)
                except Exception:
                    pass
                self._stop_event.wait(timeout=min(5.0, backoff_s))
                backoff_s = min(5.0, backoff_s * 1.4)
            finally:
                if stream is not None:
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass
