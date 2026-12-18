"""Modular Local Neural TTS Package (Kokoro 82M primary, Piper fallback, PCM16 streaming)."""
from backend.services.tts.normalizer import PhraseChunk, PhraseStreamBuffer, normalize_for_speech
from backend.services.tts.pipeline import BaymaxTTSManager, tts_service

__all__ = [
    "BaymaxTTSManager",
    "PhraseChunk",
    "PhraseStreamBuffer",
    "normalize_for_speech",
    "tts_service",
]
