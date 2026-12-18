"""Phase 02 test suite: live telemetry, TTFT/token-speed metrics, and local Whisper STT."""
import io
import json
import subprocess
import tempfile
import wave
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api.main import app
from backend.db.database import init_db
from backend.security.credentials import get_or_create_api_token


def _synthesize_test_wav(phrase: str, out_path: Path) -> bool:
    """Use Windows built-in SAPI speech synthesizer to create a real spoken WAV clip for STT verification."""
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{str(out_path)}'); "
        f"$s.Speak('{phrase}'); "
        "$s.Dispose()"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=20,
    )
    return proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 1000


@pytest.mark.asyncio
async def test_telemetry_endpoint_structure_and_real_metrics():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        res = await client.get("/api/telemetry")
        assert res.status_code == 200
        data = res.json()

        assert data["status"] == "ok"
        sys_m = data["system"]
        assert sys_m["ram_total_gb"] > 0
        assert sys_m["ram_available_gb"] > 0
        assert sys_m["backend_memory_mb"] > 0
        assert sys_m["uptime_seconds"] >= 0

        ai = data["ai_engine"]
        assert "connected" in ai
        assert "last_inference" in ai
        assert "running_count" in data["automations"]
        assert "stt" in data
        assert "home_greeting" in data["ui"]


@pytest.mark.asyncio
async def test_live_inference_ttft_and_token_speed_telemetry():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        conv_res = await client.post("/api/conversations", json={"title": "Phase 02 Telemetry Check", "model": "qwen3:4b"})
        assert conv_res.status_code == 200
        conv_id = conv_res.json()["id"]

        done_msg = None
        async with client.stream(
            "POST",
            f"/api/conversations/{conv_id}/messages/stream",
            json={"content": "Reply with exactly three words: Baymax is ready.", "model": "qwen3:4b", "think": False},
            timeout=90.0,
        ) as stream_resp:
            assert stream_resp.status_code == 200
            async for line in stream_resp.aiter_lines():
                if line.startswith("data:"):
                    ev = json.loads(line.replace("data:", "", 1).strip())
                    if ev.get("type") == "done":
                        done_msg = ev.get("message")

        assert done_msg is not None
        assert done_msg["status"] == "completed"
        assert done_msg["ttft_ms"] is not None and done_msg["ttft_ms"] > 0
        assert done_msg["duration_ms"] is not None and done_msg["duration_ms"] >= done_msg["ttft_ms"]
        assert done_msg["tokens_per_second"] is not None and done_msg["tokens_per_second"] > 0

        # Confirm /api/telemetry reflects the actual measured last_inference
        tel_res = await client.get("/api/telemetry")
        assert tel_res.status_code == 200
        last_inf = tel_res.json()["ai_engine"]["last_inference"]
        assert last_inf["ttft_ms"] == done_msg["ttft_ms"]
        assert last_inf["tokens_per_second"] == done_msg["tokens_per_second"]

        await client.delete(f"/api/conversations/{conv_id}")


@pytest.mark.asyncio
async def test_stt_status_disabled_guard_and_live_whisper_transcription():
    init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8420", headers={"Authorization": f"Bearer {get_or_create_api_token()}"}) as client:
        status_res = await client.get("/api/stt/status")
        assert status_res.status_code == 200
        assert status_res.json()["available"] is True

        # Ensure disabling STT blocks transcription
        await client.put("/api/settings", json={"updates": {"stt_enabled": False}})
        disabled_res = await client.post(
            "/api/stt/transcribe",
            files={"file": ("test.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        )
        assert disabled_res.status_code == 403

        # Re-enable STT with tiny.en
        await client.put("/api/settings", json={"updates": {"stt_enabled": True, "stt_model_size": "tiny.en"}})

        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / "hello_baymax.wav"
            synthesized = _synthesize_test_wav("Hello Baymax, check system status.", wav_path)
            if not synthesized:
                # Fallback silent 1s WAV if SAPI unavailable
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(b"\x00\x00" * 16000)
                wav_bytes = buf.getvalue()
            else:
                wav_bytes = wav_path.read_bytes()

            stt_res = await client.post(
                "/api/stt/transcribe",
                files={"file": ("hello_baymax.wav", wav_bytes, "audio/wav")},
                timeout=120.0,
            )
            assert stt_res.status_code == 200, stt_res.text
            payload = stt_res.json()
            assert payload["engine"] == "faster-whisper"
            assert payload["model"] == "tiny.en"
            if synthesized:
                assert "baymax" in payload["text"].lower() or "system" in payload["text"].lower()
