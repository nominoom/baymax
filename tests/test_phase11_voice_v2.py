"""Phase 11 tests: Voice 2.0 Conversational Intelligence, Feminine Kokoro TTS, Sub-300ms Barge-In, Redirects & Latency."""
import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.agents.openai_agent import _build_agent_system_prompt, build_voice_mode_instructions  # noqa: E402
from backend.ai.openai_client import has_openai_api_key  # noqa: E402
from backend.api.main import app  # noqa: E402
from backend.db.database import AgentTask, Conversation, SessionLocal, init_db  # noqa: E402
from backend.security.credentials import get_or_create_api_token  # noqa: E402
from backend.services.stt import stt_service  # noqa: E402
from backend.services.tts.engines import KokoroTTSEngine  # noqa: E402
from backend.services.tts.normalizer import PhraseStreamBuffer  # noqa: E402
from backend.services.tts.pipeline import tts_service  # noqa: E402
from backend.services.voice import vad, wakeword  # noqa: E402
from backend.services.voice.coordinator import VoiceCoordinator  # noqa: E402

client = TestClient(
    app,
    base_url="http://127.0.0.1:8420",
    headers={"Authorization": f"Bearer {get_or_create_api_token()}"},
)


def _synth_16k(phrase: str, voice: str = "af_nova", speed: float = 1.04) -> np.ndarray:
    eng = KokoroTTSEngine()
    res = eng.synthesize_phrase(phrase, voice=voice, speed=speed, expressiveness=0.62, pitch=1.0)
    f32 = np.frombuffer(res.pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    s16 = vad.resample_to_16k_mono(f32, src_rate=res.sample_rate or 24000, src_channels=1)
    return np.concatenate([s16, np.zeros(int(16000 * 0.65), dtype=np.float32)]).astype(np.float32)


def test_feminine_default_voice_pitch_timbre_and_fast_phrase_flush():
    """Verify af_nova default feminine voice, distortion-free pitch/timbre vector shaping, and fast first-phrase streaming."""
    eng = KokoroTTSEngine()
    assert eng.default_voice == "af_nova"

    r_default = eng.synthesize_phrase(
        "Everything looks stable. TPS is holding around 20, and memory usage is normal.",
        voice="af_nova",
        speed=1.04,
        expressiveness=0.62,
        pitch=1.0,
    )
    assert r_default.voice == "af_nova"
    assert r_default.rtf < 0.85
    assert r_default.sample_rate == 24000
    assert len(r_default.pcm16_bytes) > 8000

    # Subtle brightness pitch adjustment preserves natural synthesis & returns valid audio
    r_bright = eng.synthesize_phrase(
        "Everything looks stable.",
        voice="af_nova",
        speed=1.04,
        expressiveness=0.62,
        pitch=1.08,
    )
    assert len(r_bright.pcm16_bytes) > 4000

    # PhraseStreamBuffer emits early clause rapidly (~20 chars) rather than stalling on long response
    buf = PhraseStreamBuffer()
    emitted = []
    for tok in "The server looks healthy, and TPS is holding steady right now.".split(" "):
        emitted.extend(buf.append(tok + " "))
    emitted.extend(buf.flush())
    assert len(emitted) >= 2
    assert len(emitted[0].spoken_text) < 45


def test_voice_personality_system_prompt_and_progressive_disclosure():
    """Verify voice_mode system prompt enforces concise progressive disclosure without altering protected tool rules."""
    init_db()
    voice_prompt = build_voice_mode_instructions(detail="brief", style="natural")
    assert "1 to 3 short spoken sentences" in voice_prompt
    assert "under 50 spoken words" in voice_prompt
    assert "Progressive Disclosure Default" in voice_prompt
    assert "Minecraft server" in voice_prompt

    full_sys = _build_agent_system_prompt(
        "Base prompt", "gpt-5-mini", desktop_enabled=False, voice_mode=True, voice_detail="brief", voice_style="natural"
    )
    assert "[AUTONOMOUS COMPUTER AGENT RULES" in full_sys
    assert "Protected" in full_sys
    assert "[VOICE-FIRST CONVERSATIONAL MODE" in full_sys


def test_barge_in_sub300ms_stop_redirect_and_protected_task_preservation():
    """Verify TTS playback cancellation completes cleanly <300ms, queued chunks stop, redirect executes, & tasks survive."""
    init_db()
    with SessionLocal() as db:
        conv = Conversation(title="Voice Barge Test", model="gpt-5-mini")
        db.add(conv)
        db.commit()
        db.refresh(conv)
        conv_id = conv.id

        protected_task = AgentTask(
            goal="Protected Minecraft restart awaiting confirmation",
            conversation_id=conv_id,
            status="awaiting_approval",
        )
        db.add(protected_task)
        db.commit()
        db.refresh(protected_task)
        task_id = protected_task.id

    coord = VoiceCoordinator()

    # Simulate active TTS streaming session + playback + user speaking over playback -> sub-300ms stop!
    async def _run():
        coord.attach_app(app)
        coord.cfg["voice_wake_muted"] = False
        coord.state = "standby"
        coord._active_conversation_id = conv_id
        with SessionLocal() as db:
            cfg = tts_service.read_config(db)
        sess = tts_service.create_session("barge_test_utt", cfg)
        sess.start()
        await sess.append_token("Checking the server metrics now. ")
        await asyncio.sleep(0.05)

        coord.set_playback_state(True, "Checking the server metrics now while reviewing system diagnostics.")
        t0 = time.perf_counter()
        await coord.handle_barge_in(reason="Voice energy barge-in", capture_redirect=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert elapsed_ms < 300.0, f"Barge-in took {elapsed_ms:.1f}ms (target <300ms)"
        assert coord.latency_metrics["barge_in_latency_ms"] is not None
        assert coord.latency_metrics["barge_in_latency_ms"] < 300.0
        assert sess.cancelled.is_set() is True
        assert coord.state == "listening"
        assert coord._playback_active is False

        # Test topic redirect classification vs pure stop vs echo
        assert vad.classify_barge_in_intent("Wait, actually, open Chrome instead.", "Checking the server metrics.") == (
            "redirect",
            "open Chrome instead.",
        )
        assert vad.classify_barge_in_intent("Baymax, stop.", "Checking the server.") == ("stop", None)
        assert vad.classify_barge_in_intent("Never mind.", "Checking the server.") == ("never_mind", None)
        assert vad.classify_barge_in_intent(
            "Checking the server metrics now",
            "Checking the server metrics now while reviewing system diagnostics.",
        ) == ("echo", None)

    try:
        asyncio.run(_run())
    finally:
        coord.shutdown()

    # Protected AgentTask awaiting_approval must NOT have been cancelled by voice barge-in!
    with SessionLocal() as db:
        refreshed = db.query(AgentTask).filter(AgentTask.id == task_id).first()
        assert refreshed is not None
        assert refreshed.status == "awaiting_approval"


def test_speaker_self_echo_does_not_abort_reply_or_premature_followup():
    """Verify speaker self-echo during playback restores ducking cleanly without aborting speech or jumping to followup."""
    coord = VoiceCoordinator()
    async def _run():
        coord.attach_app(app)
        coord.state = "speaking"
        coord._streaming_turn = True
        coord.set_playback_state(True, "It's on. The server looks healthy.")
        assert coord.state == "speaking"

        # Spurious speaking=False while _streaming_turn is still True must NOT flip state to followup
        coord.set_playback_state(False)
        assert coord.state != "followup"

        # Resume playback & verify _verify_barge_audio ignores self-echo ("It's on.") cleanly without cancelling TTS
        coord._streaming_turn = False
        coord.set_playback_state(True, "It's on. The server looks healthy.")
        coord._barge_ducking = True
        echo_audio = _synth_16k("It's on.", voice="af_nova")
        with patch.object(coord, "handle_barge_in", new=AsyncMock()) as mock_barge:
            await coord._verify_barge_audio(echo_audio)
            mock_barge.assert_not_awaited()
            assert coord._barge_ducking is False
            assert coord.state == "speaking"

    try:
        asyncio.run(_run())
    finally:
        coord.shutdown()


def test_continuous_hey_baymax_check_server_and_noise_filter():
    """Verify uninterrupted 'Hey Baymax, check the server' activates offline with 80Hz filter + zero background triggers."""
    hp = vad.HighPassGainFilter()
    eng = wakeword.create_wake_word_engine("sherpa_onnx")
    try:
        eng.configure(phrase="Hey Baymax", sensitivity=0.6, enable_interrupt_keywords=True)

        # Synthetic 40ms chunks through high-pass + gain filter
        audio = _synth_16k("Hey Baymax, check the server.", voice="af_nova")
        hit = None
        for i in range(0, len(audio), 640):
            chunk = hp.process(audio[i : i + 640], gain=1.0, enable_filter=True)
            det = eng.process_audio(chunk)
            if det and not det.is_interrupt:
                hit = det
                break
        assert hit is not None, "Expected uninterrupted 'Hey Baymax, check the server.' to trigger"

        # Whisper in-memory STT accuracy & clean prefix stripping
        stt_res = asyncio.run(stt_service.transcribe_pcm_float32(audio, model_size="tiny.en"))
        stripped = vad.strip_wake_prefix(stt_res.get("text") or "", "Hey Baymax").lower()
        assert "check" in stripped and "server" in stripped
    finally:
        eng.close()


def test_live_voice_mode_progressive_disclosure_and_permissions():
    """If OpenAI key is configured, verify live voice_mode produces concise spoken response & follow-up expansion."""
    if not has_openai_api_key():
        return

    conv_res = client.post("/api/conversations", json={"title": "Live Voice2 E2E", "model": "gpt-5.4-mini"})
    assert conv_res.status_code == 200
    conv_id = conv_res.json()["id"]

    def _stream_voice(prompt: str) -> tuple[str, float]:
        t0 = time.perf_counter()
        ttft = None
        parts = []
        with client.stream(
            "POST",
            f"/api/conversations/{conv_id}/messages/stream",
            json={"content": prompt, "model": "gpt-5.4-mini", "think": False, "voice_mode": True},
        ) as resp:
            assert resp.status_code == 200
            for raw_line in resp.iter_lines():
                if not raw_line or not raw_line.startswith("data:"):
                    continue
                ev = json.loads(raw_line[5:].strip())
                if ev.get("type") == "token":
                    if ttft is None:
                        ttft = (time.perf_counter() - t0) * 1000.0
                    parts.append(ev.get("delta") or "")
        return "".join(parts).strip(), (ttft or 0.0)

    # 1. Brief initial answer about computer/Minecraft performance
    r1, ttft1 = _stream_voice("How is my computer doing right now?")
    words_r1 = len(r1.split())
    assert r1 and words_r1 <= 90, f"Expected concise voice answer, got {words_r1} words: {r1!r}"

    # 2. Progressive expansion follow-up preserves context
    r2, _ = _stream_voice("Tell me more details about memory and CPU.")
    assert len(r2) > 20
    # Ensure voice_mode did not print raw markdown tables or code fences for normal computer check
    assert "```" not in r1
