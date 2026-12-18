"""Phase 07 Tests: Real-Time Local Neural TTS (Kokoro 82M, Piper Fallback, PCM16 WS & Benchmark)."""
import asyncio
import io
import json
import struct
import wave

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from backend.api.main import app
from backend.db.database import SessionLocal, init_db
from backend.services.tts.normalizer import PhraseStreamBuffer, normalize_for_speech
from backend.services.tts.pipeline import tts_service


def test_speech_normalization_and_phrase_buffer():
    raw = (
        "I checked `C:\\Baymax\\backend\\run_server.py`. "
        "TPS is 19.8, JVM is -Xmx4G, and API spend is $8.50 at 24kHz on 127.0.0.1."
    )
    spoken = normalize_for_speech(raw)
    assert "T P S" in spoken
    assert "J V M" in spoken
    assert "X M X 4 gigabytes" in spoken
    assert "A P I" in spoken
    assert "8 dollars and 50 cents" in spoken
    assert "24 kilohertz" in spoken
    assert "local host" in spoken
    assert "C drive" in spoken

    buf = PhraseStreamBuffer()
    tokens = [
        "I checked ",
        "the Minecraft ",
        "server. TPS ",
        "is 19.",
        "8 and RAM ",
        "is fine.",
    ]
    emitted = []
    for tok in tokens:
        emitted.extend(buf.append(tok))
    emitted.extend(buf.flush())

    # First sentence should flush before the trailing sentence is finished, without splitting 19.8
    assert len(emitted) == 2
    assert emitted[0].display_text == "I checked the Minecraft server."
    assert "19.8" in emitted[1].display_text
    assert emitted[0].display_start == 0
    assert emitted[1].display_start >= emitted[0].display_end


@pytest.mark.asyncio
async def test_real_kokoro_and_piper_pcm16_synthesis_and_auto_fallback():
    init_db()
    with SessionLocal() as db:
        tts_service.reset_fallback()
        warm = await tts_service.warmup(db)
        assert warm["loaded_engine"] == "kokoro"

        kokoro_cfg = tts_service.read_config(db)
        kokoro_cfg["engine"] = "kokoro"
        res_k = await tts_service.synthesize_one_shot(
            "I checked the Minecraft server. Everything appears stable.",
            kokoro_cfg,
        )
        assert res_k.engine_name == "kokoro"
        assert res_k.sample_rate == 24000
        assert res_k.channels == 1
        assert len(res_k.pcm16_bytes) > 10000 and len(res_k.pcm16_bytes) % 2 == 0
        # Ensure full waveform has strong spoken amplitude
        total_samples = len(res_k.pcm16_bytes) // 2
        samples = struct.unpack(f"<{total_samples}h", res_k.pcm16_bytes)
        assert max(abs(s) for s in samples) > 1000

        # Test Piper fallback explicitly (resampled cleanly to 24 kHz mono PCM16)
        piper_cfg = dict(kokoro_cfg)
        piper_cfg["engine"] = "piper"
        res_p = await tts_service.synthesize_one_shot(
            "Fallback engine active on local C P U.",
            piper_cfg,
        )
        assert res_p.engine_name == "piper"
        assert res_p.sample_rate == 24000
        assert len(res_p.pcm16_bytes) > 8000 and len(res_p.pcm16_bytes) % 2 == 0

        # Test automatic RTF fallback trigger when threshold is set ultra-strictly (0.01)
        auto_cfg = dict(kokoro_cfg)
        auto_cfg["engine"] = "auto"
        auto_cfg["fallback_rtf_threshold"] = 0.01
        await tts_service.synthesize_one_shot("First slow phrase above strict budget.", auto_cfg)
        await tts_service.synthesize_one_shot("Second slow phrase triggers automatic fallback.", auto_cfg)
        assert tts_service.get_status(db)["fallback_active"] is True
        after = await tts_service.synthesize_one_shot("Third phrase runs on Piper automatically.", auto_cfg)
        assert after.engine_name == "piper"

        tts_service.reset_fallback()


@pytest.mark.asyncio
async def test_streaming_tts_session_lookahead_and_instant_cancellation():
    init_db()
    with SessionLocal() as db:
        cfg = tts_service.read_config(db)
        cfg["engine"] = "kokoro"
        sess = tts_service.create_session("utt_cancel_test", cfg)
        sess.start()

        await sess.append_token("First sentence ready now. ")
        await sess.append_token("Second sentence should be cancelled cleanly before playback. ")
        await sess.append_token("Third sentence should definitely never synthesize.")

        collected = []
        async for ev in sess.events():
            collected.append(ev)
            if ev["type"] == "audio_chunk" and ev["seq"] == 0:
                # Simulate user saying "Baymax, stop" right after hearing phrase 0!
                sess.cancel("Baymax, stop")

        assert any(e["type"] == "audio_chunk" and e["seq"] == 0 for e in collected)
        assert any(e["type"] == "audio_cancelled" for e in collected)
        assert not any(e.get("seq") == 2 for e in collected if e["type"] == "audio_chunk")


@pytest.mark.asyncio
async def test_tts_rest_endpoints_benchmark_and_binary_websocket():
    init_db()
    from backend.security.credentials import get_or_create_api_token
    auth_headers = {"Authorization": f"Bearer {get_or_create_api_token()}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers=auth_headers) as client:
        st = await client.get("/api/tts/status")
        assert st.status_code == 200
        assert st.json()["kokoro_available"] is True
        assert st.json()["piper_available"] is True

        wav_res = await client.post("/api/tts/speak", json={"text": "Hello from Baymax.", "format": "wav"})
        assert wav_res.status_code == 200
        assert wav_res.headers["content-type"].startswith("audio/wav")
        with wave.open(io.BytesIO(wav_res.content), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 24000
            assert wf.getnframes() > 5000

        bench_res = await client.post("/api/tts/benchmark")
        assert bench_res.status_code == 200
        b = bench_res.json()
        assert "kokoro" in b and "piper" in b
        assert b["kokoro"]["first_audio_latency_ms"] > 0
        assert b["kokoro"]["avg_rtf"] > 0

    # Verify duplex binary PCM16 WebSocket streaming end-to-end
    ws_headers = {**auth_headers, "Host": "127.0.0.1:8420", "Origin": "http://127.0.0.1:8420"}
    with TestClient(app, base_url="http://127.0.0.1:8420", headers=auth_headers) as ws_client:
        with ws_client.websocket_connect("/ws/tts", headers=ws_headers) as ws:
            ws.send_text(json.dumps({"action": "start", "utterance_id": "ws_test_1"}))
            start_frame = json.loads(ws.receive_text())
            assert start_frame["type"] == "audio_start"
            assert start_frame["sample_rate"] == 24000

            ws.send_text(json.dumps({"action": "append_token", "utterance_id": "ws_test_1", "delta": "Checking Minecraft T P S now. "}))
            ws.send_text(json.dumps({"action": "flush", "utterance_id": "ws_test_1"}))

            meta = json.loads(ws.receive_text())
            assert meta["type"] == "phrase_meta"
            assert meta["sample_format"] == "pcm_s16le"
            pcm_bytes = ws.receive_bytes()
            assert len(pcm_bytes) == meta["byte_length"] and len(pcm_bytes) > 4000

            end_frame = json.loads(ws.receive_text())
            assert end_frame["type"] == "audio_end"
            assert end_frame["first_audio_latency_ms"] >= 0
