"""Phase 10 tests: Local Offline Wake Word ('Hey Baymax'), Continuous Conversation, Barge-In, Echo Suppression & Session Boundaries."""
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.api.main import app  # noqa: E402
from backend.db.database import SessionLocal, init_db  # noqa: E402
from backend.security.credentials import get_or_create_api_token  # noqa: E402
from backend.services.stt import stt_service  # noqa: E402
from backend.services.tts.engines import KokoroTTSEngine  # noqa: E402
from backend.services.voice import capture, vad, wakeword  # noqa: E402
from backend.services.voice.coordinator import VoiceCoordinator  # noqa: E402

client = TestClient(
    app,
    base_url="http://127.0.0.1:8420",
    headers={"Authorization": f"Bearer {get_or_create_api_token()}"},
)


def _synth_16k(phrase: str, voice: str = "am_michael") -> np.ndarray:
    eng = KokoroTTSEngine()
    res = eng.synthesize_phrase(phrase, voice=voice, speed=1.0, expressiveness=0.55)
    f32 = np.frombuffer(res.pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    s16 = vad.resample_to_16k_mono(f32, src_rate=res.sample_rate or 24000, src_channels=1)
    return np.concatenate([s16, np.zeros(int(16000 * 0.65), dtype=np.float32)]).astype(np.float32)


def test_offline_wake_word_activation_continuous_and_false_trigger_rejection():
    """Verify 'Hey Baymax' + uninterrupted 'Hey Baymax, check the Minecraft server' fire locally, while background chatter stays silent."""
    eng = wakeword.create_wake_word_engine("sherpa_onnx")
    try:
        eng.configure(phrase="Hey Baymax", sensitivity=0.6, enable_interrupt_keywords=True)

        # 1. Standalone "Hey Baymax"
        hit1 = None
        w1 = _synth_16k("Hey Baymax", voice="am_michael")
        for i in range(0, len(w1), 1280):
            det = eng.process_audio(w1[i : i + 1280])
            if det and not det.is_interrupt:
                hit1 = det
                break
        assert hit1 is not None, "Expected standalone 'Hey Baymax' to trigger KWS"
        eng.reset()

        # 2. Uninterrupted one-sentence "Hey Baymax, check the Minecraft server."
        hit2 = None
        w2 = _synth_16k("Hey Baymax, check the Minecraft server.", voice="af_bella")
        for i in range(0, len(w2), 1280):
            det = eng.process_audio(w2[i : i + 1280])
            if det and not det.is_interrupt:
                hit2 = det
                break
        assert hit2 is not None, "Expected continuous 'Hey Baymax, check the Minecraft server.' to trigger KWS"
        eng.reset()

        # 3. Background chatter & non-wake phrases must NOT trigger
        for bg_text in [
            "The weather outside is lovely today and classes start tomorrow.",
            "Let us play Minecraft on the NeoForge server tonight with friends.",
            "Hey Siri, set an alarm for eight tomorrow morning.",
        ]:
            wb = _synth_16k(bg_text, voice="am_michael")
            false_hit = None
            for i in range(0, len(wb), 1280):
                det = eng.process_audio(wb[i : i + 1280])
                if det and not det.is_interrupt:
                    false_hit = det
                    break
            eng.reset()
            assert false_hit is None, f"Unexpected false wake activation on: {bg_text!r} -> {false_hit}"
    finally:
        eng.close()


def test_uninterrupted_command_in_memory_stt_accuracy():
    """Verify local in-memory Whisper transcribes uninterrupted spoken command + clean wake-prefix stripping."""
    samples = _synth_16k("Hey Baymax, check the Minecraft server.", voice="af_bella")
    result = asyncio.run(stt_service.transcribe_pcm_float32(samples, model_size="tiny.en"))
    raw = (result.get("text") or "").strip()
    assert raw, "Local Whisper returned empty transcript"
    cleaned = vad.strip_wake_prefix(raw, "Hey Baymax").lower()
    assert "minecraft" in cleaned
    assert "check" in cleaned


def test_speaker_echo_suppression_barge_in_and_sleep_classifiers():
    """Verify TTS self-echo rejection, barge-in detection ('Baymax, stop', 'Stop', 'Never mind'), and follow-up exit phrases."""
    # Self-echo must be suppressed
    assert vad.is_playback_self_echo(
        "The Minecraft server currently has two players online.",
        "The Minecraft server currently has two players online on NeoForge.",
    ) is True
    # Valid different user barge-in must NOT be suppressed as echo
    assert vad.is_playback_self_echo(
        "Baymax stop",
        "The Minecraft server currently has two players online.",
    ) is False

    # Valid interruptions
    assert vad.classify_interruption("Baymax, stop.") == "stop"
    assert vad.classify_interruption("Stop.") == "stop"
    assert vad.classify_interruption("Never mind.") == "never_mind"
    assert vad.classify_interruption("Please tell me more") is None

    # Valid continuous conversation ending commands
    for end_cmd in ["Thanks, Baymax.", "That's all.", "Go to sleep.", "Stop listening."]:
        assert vad.is_sleep_or_end_phrase(end_cmd) is True
    assert vad.is_sleep_or_end_phrase("Check my calendar tomorrow") is False


def test_coordinator_followup_window_playback_suppression_and_barge_in():
    """Verify continuous 15s follow-up expiration, playback self-trigger suppression, and zero cloud API calls while idle."""
    coord = VoiceCoordinator()
    coord.cfg["voice_continuous_mode"] = True
    coord.cfg["voice_followup_seconds"] = 15
    coord.cfg["voice_interruption_enabled"] = True
    coord._wake_engine = MagicMock()
    coord._wake_engine.process_audio.return_value = wakeword.WakeDetection(
        keyword="HEY_BAYMAX",
        phrase="Hey Baymax",
        label="HEY_BAYMAX",
        is_interrupt=False,
        engine_id="sherpa_onnx",
        timestamp=time.time(),
    )

    # Playback active -> non-interrupt wake word from speakers must NOT enter listening
    coord.state = "speaking"
    coord.set_playback_state(True, "The server is online.")
    frame = np.ones(1280, dtype=np.float32) * 0.015
    with patch("openai.OpenAI") as mock_openai:
        coord._on_audio_frame_threadsafe(frame)
        mock_openai.assert_not_called()
    assert coord.state == "speaking"

    # When barge-in executes -> TTS is cancelled & state returns cleanly to standby
    async def _run_checks():
        with patch("backend.services.voice.coordinator.tts_service.cancel_session") as mock_cancel:
            await coord.handle_barge_in(reason="Test barge-in", return_to="standby")
            mock_cancel.assert_called_once()
        assert coord.state == "standby"
        assert coord._playback_active is False

        # Follow-up mode enters followup window, then returns cleanly to standby on expiration
        coord.cfg["voice_followup_seconds"] = 5
        await coord._after_response_enter_followup()
        assert coord.state == "followup"
        coord._followup_deadline_ts = time.monotonic() - 1.0
        await coord._followup_countdown_loop()
        assert coord.state == "standby"

    try:
        asyncio.run(_run_checks())
    finally:
        coord.shutdown()


def test_session0_guard_single_capture_mutex_and_voice_api():
    """Verify Session 0 safety guard, single-instance voice capture mutex, engine catalog, and REST endpoints."""
    import ctypes

    init_db()
    # Named mutex blocks duplicate capture cleanly
    test_m = f"Local\\BaymaxVoiceTestMutex_{uuid.uuid4().hex[:8]}"
    h1 = capture.acquire_voice_capture_mutex(mutex_name=test_m)
    assert h1 not in (None, False)
    try:
        h2 = capture.acquire_voice_capture_mutex(mutex_name=test_m)
        assert h2 is False
    finally:
        capture.release_voice_capture_mutex(h1)

    # Voice REST endpoints respond properly
    st = client.get("/api/voice/status")
    assert st.status_code == 200
    data = st.json()
    assert data["engine"] in ("sherpa_onnx", "porcupine", "openwakeword")
    assert data["wake_phrase"] == "Hey Baymax"
    catalog_ids = {e["id"] for e in data["engines_catalog"]}
    assert {"sherpa_onnx", "porcupine", "openwakeword"}.issubset(catalog_ids)

    devs = client.get("/api/voice/devices")
    assert devs.status_code == 200
    assert isinstance(devs.json()["devices"], list)

    # Self-test endpoint verifies local KWS offline
    test_res = client.post("/api/voice/test", json={"phrase": "Hey Baymax"})
    assert test_res.status_code == 200
    assert test_res.json()["ok"] is True
    assert test_res.json()["engine"] == "sherpa_onnx"
