"""Tests for Task 6: Fast & Hands-Free Voice Loop (mocked audio, acks, approvals, normalization, metrics)."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import numpy as np
import pytest

from backend.services.tts.normalizer import normalize_for_speech
from backend.services.voice.fast_voice import (
    ALL_ACK_PHRASES,
    AckBank,
    HeadlessTTSStreamer,
    RollingLatencyTracker,
    compute_adaptive_silence_s,
    is_destructive_approval,
    parse_voice_approval_decision,
    summarize_approval_for_voice,
)


# ---------------------------------------------------------------------------
# 1. Speech Normalization (numbers, dates, times, units, file paths)
# ---------------------------------------------------------------------------

def test_normalizer_dates_times_units_numbers_and_paths():
    # ISO date
    out_iso = normalize_for_speech("Your exam is on 2026-12-18.")
    assert "December" in out_iso and "18" in out_iso and "2026" in out_iso

    # US slash date
    out_us = normalize_for_speech("Due 12/25/2026.")
    assert "December" in out_us and "25" in out_us and "2026" in out_us

    # 24-hour and 12-hour times
    out_24 = normalize_for_speech("Alarm set for 14:30 and 09:05.")
    assert "2 30 PM" in out_24
    assert "9 oh 5 AM" in out_24

    out_12 = normalize_for_speech("Meeting at 3:00 PM.")
    assert "3 PM" in out_12

    # Units & numbers
    out_units = normalize_for_speech("It is 72°F with 15 mph wind and 256 KB used.")
    assert "degrees Fahrenheit" in out_units
    assert "miles per hour" in out_units
    assert "kilobytes" in out_units

    out_nums = normalize_for_speech("Version v2.4 has 1,250 items at #3.")
    assert "version 2 point 4" in out_nums
    assert "1250" in out_nums
    assert "number 3" in out_nums

    # Windows and POSIX file paths
    out_win = normalize_for_speech(r"Saved to C:\Users\stnoo\baymax\notes.txt.")
    assert "C drive" in out_win
    assert "notes dot txt." in out_win

    out_posix = normalize_for_speech("Check /var/log/baymax/server.log please.")
    assert "slash var slash baymax slash server dot log" in out_posix


# ---------------------------------------------------------------------------
# 2. Latency-Masking AckBank (tool-specific, non-repeat, cached warmup)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ack_bank_selection_non_repeat_and_warmup(monkeypatch):
    from backend.services.tts import pipeline as tts_pipeline

    synth_calls: List[str] = []

    async def fake_synth(phrase: str, cfg: Dict[str, Any]):
        synth_calls.append(phrase)
        pcm = (np.zeros(480, dtype=np.int16)).tobytes()
        return SimpleNamespace(pcm16_bytes=pcm, sample_rate=24000)

    monkeypatch.setattr(tts_pipeline.tts_service, "synthesize_one_shot", fake_synth)

    bank = AckBank()

    # Tool-specific selection + never repeats back-to-back
    p1 = bank.choose_phrase("calendar.list_events")
    p2 = bank.choose_phrase("calendar.list_events")
    assert p1 != p2
    assert "calendar" in p1.lower() or "schedule" in p1.lower()
    assert "calendar" in p2.lower() or "schedule" in p2.lower()

    # Generic selection never repeats back-to-back
    g1 = bank.choose_phrase(None)
    g2 = bank.choose_phrase(None)
    assert g1 != g2

    # Warmup pre-synthesizes all ack phrases
    warmed = await bank.warm_cache({"enabled": True, "engine": "kokoro"})
    assert warmed == len(ALL_ACK_PHRASES)
    assert len(synth_calls) == len(ALL_ACK_PHRASES)

    # Subsequent get_pcm hits memory cache without re-synthesizing
    calls_before = len(synth_calls)
    pcm_entry = await bank.get_pcm(p1, {"enabled": True, "engine": "kokoro"})
    assert pcm_entry is not None
    assert len(synth_calls) == calls_before


# ---------------------------------------------------------------------------
# 3. HeadlessTTSStreamer (streaming phrases + immediate barge-in cancel)
# ---------------------------------------------------------------------------

class _FakeTTSSession:
    def __init__(self, utterance_id: str) -> None:
        self.utterance_id = utterance_id
        self.tokens: List[str] = []
        self.cancelled = False
        self._queue: asyncio.Queue[Any] = asyncio.Queue()

    async def append_token(self, delta: str) -> None:
        self.tokens.append(delta)
        if delta.endswith(".") or delta.endswith("!"):
            pcm = (np.ones(240, dtype=np.int16) * 1000).tobytes()
            await self._queue.put(
                {
                    "type": "audio_chunk",
                    "pcm16_bytes": pcm,
                    "sample_rate": 24000,
                    "display_text": delta.strip(),
                }
            )

    async def finish_input(self) -> None:
        await self._queue.put(None)

    def cancel(self, reason: str = "") -> None:
        self.cancelled = True
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    async def events(self):
        while True:
            item = await self._queue.get()
            if item is None or self.cancelled:
                break
            yield item


@pytest.mark.asyncio
async def test_headless_streamer_streams_and_cancels_on_barge_in(monkeypatch):
    from backend.services.tts import pipeline as tts_pipeline

    sessions: Dict[str, _FakeTTSSession] = {}

    def fake_create_session(utt_id: str, cfg: Dict[str, Any]):
        s = _FakeTTSSession(utt_id)
        sessions[utt_id] = s
        return s

    monkeypatch.setattr(tts_pipeline.tts_service, "create_session", fake_create_session)
    monkeypatch.setattr(tts_pipeline.tts_service, "remove_session", lambda uid: sessions.pop(uid, None))

    # --- Normal streaming ---
    played_phrases: List[str] = []
    first_audio_count = 0

    def fast_play(arr, sr, is_cancelled):
        assert arr.size > 0
        assert sr == 24000
        assert not is_cancelled()

    streamer = HeadlessTTSStreamer(
        cfg={"enabled": True, "engine": "kokoro"},
        utterance_id="utt-stream-1",
        on_first_audio=lambda: nonlocal_inc(),
        on_phrase_played=lambda txt: played_phrases.append(txt),
        play_fn=fast_play,
        max_queue_size=2,
    )

    def nonlocal_inc():
        nonlocal first_audio_count
        first_audio_count += 1

    streamer.start()
    await streamer.append_token("Hello there.")
    await streamer.append_token("How can I help?")
    await streamer.append_token("All done!")
    await streamer.finish()

    assert first_audio_count == 1
    assert played_phrases == ["Hello there.", "All done!"]

    # --- Barge-in cancellation ---
    started_event = threading.Event()
    cancelled_seen = threading.Event()

    def blocking_play(arr, sr, is_cancelled):
        started_event.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if is_cancelled():
                cancelled_seen.set()
                return
            time.sleep(0.01)

    streamer2 = HeadlessTTSStreamer(
        cfg={"enabled": True, "engine": "kokoro"},
        utterance_id="utt-barge-2",
        play_fn=blocking_play,
        max_queue_size=2,
    )
    streamer2.start()
    await streamer2.append_token("First long sentence.")
    await asyncio.to_thread(started_event.wait, 1.0)
    assert started_event.is_set()

    streamer2.cancel("User barge-in")
    await asyncio.to_thread(cancelled_seen.wait, 1.0)
    assert cancelled_seen.is_set()
    await streamer2.finish()


# ---------------------------------------------------------------------------
# 4. Hands-Free Voice Approvals (strict affirmative + destructive guard)
# ---------------------------------------------------------------------------

def test_voice_approval_parsing_summary_and_destructive_guard():
    # Explicit affirmatives -> approve
    for phrase in ("yes", "Yeah!", "go ahead", "Send it.", "approve", "sounds good"):
        assert parse_voice_approval_decision(phrase) == "approve", f"Expected approve for {phrase!r}"

    # Explicit negatives -> reject
    for phrase in ("no", "cancel", "Nope.", "don't do it", "stop", "abort"):
        assert parse_voice_approval_decision(phrase) == "reject", f"Expected reject for {phrase!r}"

    # Ambiguous or empty -> fail-safe reject
    for phrase in ("", "maybe", "hmm what was that", "wait a second", "yes but change the subject"):
        assert parse_voice_approval_decision(phrase) == "reject", f"Expected fail-safe reject for {phrase!r}"

    # Spoken summary clarity
    summary = summarize_approval_for_voice(
        {
            "tool_id": "gmail.send_message",
            "tool_name": "Send Email",
            "parameters": {"to": "dr.lee@uni.edu", "subject": "Lab Report"},
        }
    )
    assert "Lab Report" in summary and "dr.lee@uni.edu" in summary and summary.endswith("okay?")

    # Destructive guard
    assert is_destructive_approval({"tool_id": "files.recycle", "parameters": {}}) is True
    assert is_destructive_approval({"tool_id": "windows.run_command", "parameters": {}}) is True
    assert is_destructive_approval({"tool_id": "minecraft.run_command", "parameters": {"command": "/stop"}}) is True
    assert is_destructive_approval({"tool_id": "minecraft.run_command", "parameters": {"command": "list"}}) is False
    assert is_destructive_approval({"tool_id": "gmail.send_message", "parameters": {}}) is False


# ---------------------------------------------------------------------------
# 5. Adaptive End-of-Speech & Rolling p50 / p95 Latency Metrics
# ---------------------------------------------------------------------------

def test_adaptive_endpointing_and_rolling_latency_metrics():
    short_cmd = compute_adaptive_silence_s(base_silence_ms=520, speech_ms=800, partial_text="what time is it")
    mid_clause = compute_adaptive_silence_s(base_silence_ms=520, speech_ms=1200, partial_text="remind me to")
    long_speech = compute_adaptive_silence_s(base_silence_ms=520, speech_ms=5500, partial_text="explain the architecture")

    assert short_cmd <= 0.40
    assert mid_clause >= 0.95
    assert long_speech > short_cmd

    tracker = RollingLatencyTracker(maxlen=20)
    for val in (100, 200, 300, 400, 500):
        tracker.record("time_to_first_audio_ms", val)
    tracker.record("stt_ms", 120)
    tracker.record("stt_ms", 180)

    summary = tracker.summary()
    assert summary["time_to_first_audio_ms"]["count"] == 5
    assert summary["time_to_first_audio_ms"]["p50"] == 300.0
    assert summary["time_to_first_audio_ms"]["p95"] >= 450.0
    assert summary["stt_ms"]["p50"] == 150.0
    assert summary["router_ms"]["count"] == 0
    assert summary["router_ms"]["p50"] is None


# ---------------------------------------------------------------------------
# 6. Dynamic STT Initial Prompt from DB (Canvas courses + Memories)
# ---------------------------------------------------------------------------

def test_dynamic_stt_prompt_includes_courses_and_memories():
    import json
    from backend.db.database import IntegrationSnapshot, MemoryRecord, SessionLocal
    from backend.services.stt import build_dynamic_stt_prompt

    db = SessionLocal()
    prev_snap = None
    try:
        existing = (
            db.query(IntegrationSnapshot)
            .filter(IntegrationSnapshot.id == "canvas_lms:academic_overview")
            .first()
        )
        if existing:
            prev_snap = existing.payload_json
            existing.payload_json = json.dumps(
                {
                    "courses": [
                        {"course_code": "CS-401", "name": "Algorithms and Complexity"}
                    ]
                }
            )
        else:
            db.add(
                IntegrationSnapshot(
                    id="canvas_lms:academic_overview",
                    integration_id="canvas_lms",
                    snapshot_type="academic_overview",
                    payload_json=json.dumps(
                        {
                            "courses": [
                                {"course_code": "CS-401", "name": "Algorithms and Complexity"}
                            ]
                        }
                    ),
                )
            )

        mem = MemoryRecord(
            content="Project Valkyrie robotics controller",
            category="projects",
            approved=True,
            importance=5,
        )
        db.add(mem)
        db.commit()

        prompt = build_dynamic_stt_prompt(db)
        assert "Baymax" in prompt
        assert "CS-401" in prompt or "Algorithms and Complexity" in prompt
        assert "Project Valkyrie" in prompt
    finally:
        if prev_snap is not None:
            existing = (
                db.query(IntegrationSnapshot)
                .filter(IntegrationSnapshot.id == "canvas_lms:academic_overview")
                .first()
            )
            if existing:
                existing.payload_json = prev_snap
        else:
            db.query(IntegrationSnapshot).filter(
                IntegrationSnapshot.id == "canvas_lms:academic_overview"
            ).delete()
        db.query(MemoryRecord).filter(MemoryRecord.content.like("%Project Valkyrie%")).delete()
        db.commit()
        db.close()
