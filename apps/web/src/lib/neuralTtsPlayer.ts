/**
 * Real-Time Neural TTS Gapless PCM16 Player & Caption Synchronizer.
 * Streams raw 16-bit mono 24 kHz PCM over /ws/tts and schedules playback via Web Audio API.
 */

export interface PhraseMeta {
  type: 'phrase_meta';
  utterance_id: string;
  seq: number;
  display_text: string;
  display_start: number;
  display_end: number;
  duration_s: number;
  synth_ms: number;
  rtf: number;
  engine: string;
  voice: string;
  sample_rate: number;
  byte_length: number;
}

export interface NeuralTtsCallbacks {
  onSpeakingChange?: (speaking: boolean, rmsLevel: number) => void;
  onCaptionProgress?: (charIndex: number, activePhraseText?: string) => void;
  onEngineEvent?: (meta: {
    engine?: string;
    voice?: string;
    rtf?: number;
    synth_ms?: number;
    firstAudioLatencyMs?: number;
    error?: string;
  }) => void;
}

interface TimelineEntry {
  startTime: number;
  endTime: number;
  displayStart: number;
  displayEnd: number;
  displayText: string;
}

export class NeuralTtsPlayer {
  private ws: WebSocket | null = null;
  private wsConnectPromise: Promise<void> | null = null;
  private audioCtx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private gainNode: GainNode | null = null;
  private volume = 1.0;
  private analyserData: Uint8Array | null = null;
  private activeSources: Set<AudioBufferSourceNode> = new Set();
  private timeline: TimelineEntry[] = [];
  private nextPlayTime = 0;
  private pendingMeta: PhraseMeta | null = null;
  private currentUtteranceId: string | null = null;
  private streamFinished = false;
  private isPlaying = false;
  private rafId: number | null = null;
  private callbacks: NeuralTtsCallbacks;

  constructor(callbacks: NeuralTtsCallbacks = {}) {
    this.callbacks = callbacks;
  }

  public setCallbacks(callbacks: NeuralTtsCallbacks): void {
    this.callbacks = callbacks;
  }

  public setVolume(vol: number): void {
    const clean = Math.max(0.0, Math.min(1.5, Number(vol)));
    this.volume = Number.isFinite(clean) ? clean : 1.0;
    if (this.gainNode && this.audioCtx) {
      this.gainNode.gain.setValueAtTime(this.volume, this.audioCtx.currentTime);
    }
  }

  public setDucked(ducked: boolean): void {
    if (!this.gainNode || !this.audioCtx) return;
    const target = ducked ? Math.max(0.05, this.volume * 0.16) : this.volume;
    this.gainNode.gain.setTargetAtTime(target, this.audioCtx.currentTime, 0.025);
  }

  public async preconnect(): Promise<void> {
    try {
      await this.ensureSocket();
    } catch {
      // ignore offline preconnect
    }
  }

  private ensureAudioContext(): AudioContext | null {
    if (typeof window === 'undefined') return null;
    const Ctx = window.AudioContext || (window as any).webkitAudioContext;
    if (!Ctx) return null;

    if (!this.audioCtx) {
      try {
        this.audioCtx = new Ctx({ sampleRate: 24000 });
      } catch {
        this.audioCtx = new Ctx();
      }
      this.analyser = this.audioCtx.createAnalyser();
      this.analyser.fftSize = 256;
      this.analyserData = new Uint8Array(this.analyser.frequencyBinCount);
      this.gainNode = this.audioCtx.createGain();
      this.gainNode.gain.value = this.volume;
      this.analyser.connect(this.gainNode);
      this.gainNode.connect(this.audioCtx.destination);
    }
    if (this.audioCtx.state === 'suspended') {
      this.audioCtx.resume().catch(() => {});
    }
    return this.audioCtx;
  }

  private async ensureSocket(): Promise<void> {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      return;
    }
    if (this.wsConnectPromise) {
      return this.wsConnectPromise;
    }

    this.wsConnectPromise = new Promise<void>((resolve, reject) => {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = new WebSocket(`${proto}//${window.location.host}/ws/tts`);
      socket.binaryType = 'arraybuffer';

      const timer = window.setTimeout(() => {
        try {
          socket.close();
        } catch {
          // ignore
        }
        this.wsConnectPromise = null;
        reject(new Error('TTS WebSocket connection timed out'));
      }, 6000);

      socket.onopen = () => {
        window.clearTimeout(timer);
        this.ws = socket;
        this.wsConnectPromise = null;
        resolve();
      };

      socket.onerror = () => {
        window.clearTimeout(timer);
        this.wsConnectPromise = null;
        reject(new Error('TTS WebSocket connection error'));
      };

      socket.onclose = () => {
        if (this.ws === socket) {
          this.ws = null;
        }
        this.pendingMeta = null;
      };

      socket.onmessage = (event) => {
        this.handleSocketMessage(event.data);
      };
    });

    return this.wsConnectPromise;
  }

  private handleSocketMessage(data: string | ArrayBuffer): void {
    if (typeof data === 'string') {
      try {
        const msg = JSON.parse(data);
        if (msg.type === 'phrase_meta') {
          this.pendingMeta = msg as PhraseMeta;
          this.callbacks.onEngineEvent?.({
            engine: msg.engine,
            voice: msg.voice,
            rtf: msg.rtf,
            synth_ms: msg.synth_ms,
          });
        } else if (msg.type === 'audio_end') {
          this.streamFinished = true;
          this.callbacks.onEngineEvent?.({
            firstAudioLatencyMs: msg.first_audio_latency_ms,
          });
          if (this.activeSources.size === 0) {
            this.stopMetering();
          }
        } else if (msg.type === 'audio_cancelled') {
          this.stopAllAudioNodes();
        } else if (msg.type === 'audio_error') {
          this.callbacks.onEngineEvent?.({ error: msg.error || 'Neural TTS error' });
          this.stopAllAudioNodes();
        }
      } catch {
        // ignore invalid frame
      }
      return;
    }

    if (data instanceof ArrayBuffer) {
      const meta = this.pendingMeta;
      this.pendingMeta = null;
      if (!meta || meta.utterance_id !== this.currentUtteranceId) {
        return;
      }
      this.schedulePcm16Chunk(data, meta);
    }
  }

  private schedulePcm16Chunk(buffer: ArrayBuffer, meta: PhraseMeta): void {
    const ctx = this.ensureAudioContext();
    if (!ctx || !this.analyser) return;

    const int16 = new Int16Array(buffer);
    if (int16.length === 0) return;

    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 32768.0;
    }

    const sampleRate = meta.sample_rate || 24000;
    const audioBuf = ctx.createBuffer(1, float32.length, sampleRate);
    audioBuf.copyToChannel(float32, 0, 0);

    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(this.analyser);

    const leadSafety = 0.02;
    const startAt = Math.max(ctx.currentTime + leadSafety, this.nextPlayTime);
    const endAt = startAt + audioBuf.duration;
    this.nextPlayTime = endAt;

    this.timeline.push({
      startTime: startAt,
      endTime: endAt,
      displayStart: meta.display_start,
      displayEnd: meta.display_end,
      displayText: meta.display_text || '',
    });

    this.activeSources.add(src);
    src.onended = () => {
      this.activeSources.delete(src);
      if (this.activeSources.size === 0 && this.streamFinished) {
        this.stopMetering();
      }
    };

    src.start(startAt);
    this.startMetering();
  }

  private startMetering(): void {
    if (!this.isPlaying) {
      this.isPlaying = true;
      this.callbacks.onSpeakingChange?.(true, 0.35);
    }
    if (this.rafId !== null) return;

    const tick = () => {
      if (!this.audioCtx || !this.isPlaying) {
        this.rafId = null;
        return;
      }
      const now = this.audioCtx.currentTime;

      // Advance synchronized caption character index & active phrase text from Web Audio clock
      for (let i = this.timeline.length - 1; i >= 0; i--) {
        const entry = this.timeline[i];
        if (now >= entry.startTime) {
          const span = Math.max(0.05, entry.endTime - entry.startTime);
          const frac = Math.min(1, Math.max(0, (now - entry.startTime) / span));
          const charPos = Math.round(
            entry.displayStart + frac * (entry.displayEnd - entry.displayStart)
          );
          this.callbacks.onCaptionProgress?.(charPos, entry.displayText);
          break;
        }
      }

      // Live RMS audio level from AnalyserNode drives Baymax eye pulse smoothly
      let rms = 0.25;
      if (this.analyser && this.analyserData) {
        this.analyser.getByteTimeDomainData(this.analyserData);
        let sumSq = 0;
        for (let i = 0; i < this.analyserData.length; i++) {
          const centered = (this.analyserData[i] - 128) / 128.0;
          sumSq += centered * centered;
        }
        const rawRms = Math.sqrt(sumSq / this.analyserData.length);
        rms = Math.min(1.0, Math.max(0.15, rawRms * 3.6));
      }
      this.callbacks.onSpeakingChange?.(true, rms);

      this.rafId = window.requestAnimationFrame(tick);
    };

    this.rafId = window.requestAnimationFrame(tick);
  }

  private stopMetering(): void {
    const wasPlaying = this.isPlaying;
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.isPlaying = false;
    this.timeline = [];
    this.nextPlayTime = 0;
    this.callbacks.onCaptionProgress?.(-1, undefined);
    if (wasPlaying) {
      this.callbacks.onSpeakingChange?.(false, 0);
    }
  }

  private stopAllAudioNodes(): void {
    for (const src of Array.from(this.activeSources)) {
      try {
        src.onended = null;
        src.stop();
        src.disconnect();
      } catch {
        // ignore already stopped
      }
    }
    this.activeSources.clear();
    this.pendingMeta = null;
    this.stopMetering();
  }

  public async startStreamingUtterance(
    utteranceId: string,
    overrides?: { voice?: string; speed?: number; pitch?: number; expressiveness?: number; engine?: string }
  ): Promise<void> {
    this.stopAllAudioNodes();
    this.ensureAudioContext();
    await this.ensureSocket();
    this.currentUtteranceId = utteranceId;
    this.streamFinished = false;
    this.ws?.send(
      JSON.stringify({
        action: 'start',
        utterance_id: utteranceId,
        ...overrides,
      })
    );
  }

  public appendToken(utteranceId: string, delta: string): void {
    if (!delta || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    if (this.currentUtteranceId !== utteranceId) return;
    this.ws.send(
      JSON.stringify({
        action: 'append_token',
        utterance_id: utteranceId,
        delta,
      })
    );
  }

  public flush(utteranceId: string): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    if (this.currentUtteranceId !== utteranceId) return;
    this.ws.send(
      JSON.stringify({
        action: 'flush',
        utterance_id: utteranceId,
      })
    );
  }

  public async speakText(
    text: string,
    overrides?: { voice?: string; speed?: number; pitch?: number; expressiveness?: number; engine?: string }
  ): Promise<void> {
    const clean = text.trim();
    if (!clean) return;
    const uid = `utt_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    this.stopAllAudioNodes();
    this.ensureAudioContext();
    await this.ensureSocket();
    this.currentUtteranceId = uid;
    this.streamFinished = false;
    this.ws?.send(
      JSON.stringify({
        action: 'speak',
        utterance_id: uid,
        text: clean,
        ...overrides,
      })
    );
  }

  public interrupt(): void {
    const uid = this.currentUtteranceId;
    this.currentUtteranceId = null;
    this.streamFinished = true;
    this.stopAllAudioNodes();
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      window.speechSynthesis.cancel();
    }
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify({ action: 'cancel', utterance_id: uid }));
      } catch {
        // ignore
      }
    }
  }

  public dispose(): void {
    this.interrupt();
    if (this.ws) {
      try {
        this.ws.close();
      } catch {
        // ignore
      }
      this.ws = null;
    }
    if (this.audioCtx) {
      try {
        this.audioCtx.close();
      } catch {
        // ignore
      }
      this.audioCtx = null;
    }
  }
}
