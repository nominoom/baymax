import React, { useEffect, useRef, useState } from 'react';
import {
  CalendarClock,
  Check,
  Mic,
  MicOff,
  Plus,
  RotateCcw,
  Send,
  Square,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react';
import {
  BaymaxFaceState,
  LiveTelemetry,
  NavSection,
  ScheduledTaskItem,
  VoiceActivationStatus,
} from '../../types';
import { api, streamChatMessage } from '../../lib/api';
import { NeuralTtsPlayer } from '../../lib/neuralTtsPlayer';
import { MONITORING_MODULES, createDefaultHomeLayout } from '../../lib/modules';
import { useTelemetry } from '../../context/TelemetryContext';
import { BaymaxFace } from '../baymax/BaymaxFace';
import { MinimalMetricModule } from '../dashboard/MinimalMetricModule';
import { SynchronizedSpeechFeed } from './SynchronizedSpeechFeed';
import { BottomWorkspace, BottomWorkspaceTab } from './BottomWorkspace';

interface HomeViewProps {
  telemetry: LiveTelemetry | null;
  backendReachable: boolean;
  telemetryError: string | null;
  faceState: BaymaxFaceState;
  speakingLevel: number;
  selectedModel: string;
  activeConversationId: string | null;
  onSelectConversation: (convId: string) => void;
  onModelChange: (model: string) => void;
  onNavigate: (section: NavSection) => void;
  onVoiceStateChange: (
    state: 'idle' | 'wake_detected' | 'listening' | 'followup' | 'interrupted' | 'transcribing' | 'error'
  ) => void;
  onChatPhaseChange: (phase: 'idle' | 'thinking' | 'responding' | 'error') => void;
  onTransientSuccess: () => void;
  onSpeakingChange: (speaking: boolean, level?: number) => void;
  onRefreshTelemetry: () => void;
}

export const HomeView: React.FC<HomeViewProps> = ({
  telemetry,
  backendReachable,
  telemetryError,
  faceState,
  speakingLevel,
  selectedModel,
  activeConversationId,
  onSelectConversation,
  onModelChange,
  onNavigate,
  onVoiceStateChange,
  onChatPhaseChange,
  onTransientSuccess,
  onSpeakingChange,
  onRefreshTelemetry,
}) => {
  const {
    workspace,
    editMode,
    setEditMode,
    updateHomeModule,
    reorderHomeZone,
    addHomeModule,
    removeHomeModule,
    resetHomeLayout,
  } = useTelemetry();

  const [inputText, setInputText] = useState('');
  const [inputVisible, setInputVisible] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [pendingTranscript, setPendingTranscript] = useState<string | null>(null);
  const [liveTranscriptLine, setLiveTranscriptLine] = useState<string | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);

  const [isStreaming, setIsStreaming] = useState(false);
  const [quickResponseText, setQuickResponseText] = useState<string | null>(null);
  const [spokenCharIndex, setSpokenCharIndex] = useState<number>(-1);
  const [activeSpokenPhrase, setActiveSpokenPhrase] = useState<string | null>(null);
  const [pendingAutomation, setPendingAutomation] = useState<ScheduledTaskItem | null>(null);
  const [pendingApproval, setPendingApproval] = useState<{
    id: string;
    tool_id: string;
    tool_name: string;
    reason?: string;
    taint_escalated?: boolean;
    parameters?: Record<string, any>;
    task_id?: string;
  } | null>(null);
  const [activeAgentSteps, setActiveAgentSteps] = useState<string[]>([]);
  const [voiceStatus, setVoiceStatus] = useState<VoiceActivationStatus | null>(
    telemetry?.voice || null
  );
  const [isSpeakingAudio, setIsSpeakingAudio] = useState(false);

  const [bottomTab, setBottomTab] = useState<BottomWorkspaceTab>(null);
  const [mobileSection, setMobileSection] = useState<'center' | 'left' | 'right'>('center');
  const [dragInfo, setDragInfo] = useState<{ zone: 'left' | 'right'; id: string } | null>(null);
  const [addTargetZone, setAddTargetZone] = useState<'left' | 'right' | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const speakingTimerRef = useRef<number | null>(null);
  const ttsPlayerRef = useRef<NeuralTtsPlayer | null>(null);
  const activeTtsUidRef = useRef<string | null>(null);
  const voiceWsRef = useRef<WebSocket | null>(null);
  const voiceTurnTtsUidRef = useRef<string | null>(null);
  const voiceTurnTtsReadyRef = useRef<boolean>(false);
  const voiceTurnTtsBufferRef = useRef<string>('');
  const voiceTurnTtsFlushPendingRef = useRef<boolean>(false);
  const quickResponseTextRef = useRef<string>('');
  const activeConversationIdRef = useRef<string | null>(activeConversationId);
  const telemetryRef = useRef<LiveTelemetry | null>(telemetry);
  const isRecordingRef = useRef<boolean>(false);
  const isTranscribingRef = useRef<boolean>(false);

  const layout = workspace.homeLayout || createDefaultHomeLayout();

  useEffect(() => {
    activeConversationIdRef.current = activeConversationId;
  }, [activeConversationId]);

  useEffect(() => {
    telemetryRef.current = telemetry;
  }, [telemetry]);

  useEffect(() => {
    isRecordingRef.current = isRecording;
  }, [isRecording]);

  useEffect(() => {
    isTranscribingRef.current = isTranscribing;
  }, [isTranscribing]);

  useEffect(() => {
    if (telemetry?.voice) {
      setVoiceStatus((prev) => prev || telemetry.voice || null);
    }
  }, [telemetry?.voice]);

  const releaseMicrophone = () => {
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch {
          // ignore
        }
      });
      mediaStreamRef.current = null;
    }
    mediaRecorderRef.current = null;
  };

  const stopSpeaking = () => {
    activeTtsUidRef.current = null;
    ttsPlayerRef.current?.interrupt();
    if (speakingTimerRef.current !== null) {
      window.clearInterval(speakingTimerRef.current);
      speakingTimerRef.current = null;
    }
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      window.speechSynthesis.cancel();
    }
    setIsSpeakingAudio(false);
    setSpokenCharIndex(-1);
    onSpeakingChange(false, 0);
  };

  useEffect(() => {
    if (telemetry?.tts?.volume !== undefined) {
      ttsPlayerRef.current?.setVolume(telemetry.tts.volume);
    }
  }, [telemetry?.tts?.volume]);

  useEffect(() => {
    let lastReportedSpeaking: boolean | null = null;
    const player = new NeuralTtsPlayer({
      onSpeakingChange: (speaking, rms) => {
        setIsSpeakingAudio(speaking);
        onSpeakingChange(speaking, rms);
        if (lastReportedSpeaking !== speaking) {
          lastReportedSpeaking = speaking;
          if (voiceWsRef.current && voiceWsRef.current.readyState === WebSocket.OPEN) {
            try {
              voiceWsRef.current.send(
                JSON.stringify({
                  type: 'tts_playback',
                  speaking,
                  text: quickResponseTextRef.current,
                })
              );
            } catch {
              // ignore
            }
          }
        }
      },
      onCaptionProgress: (charIdx, phraseText) => {
        setSpokenCharIndex(charIdx);
        setActiveSpokenPhrase(phraseText || null);
      },
    });
    ttsPlayerRef.current = player;
    player.setVolume(telemetry?.tts?.volume ?? 1.0);
    player.preconnect();
    return () => {
      releaseMicrophone();
      stopSpeaking();
      player.dispose();
      ttsPlayerRef.current = null;
    };
  }, []);

  // Live connection to Baymax local Wake-Word & Conversational Voice Orchestrator (/ws/voice)
  useEffect(() => {
    let closed = false;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(`${proto}//${window.location.host}/ws/voice`);
      voiceWsRef.current = ws;

      ws.onopen = () => {
        try {
          ws.send(
            JSON.stringify({
              type: 'ui_context',
              conversation_id: activeConversationId,
              model: selectedModel,
              playback_capable: true,
            })
          );
        } catch {
          // ignore
        }
      };

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'voice_status' && msg.data) {
            const vs = msg.data as VoiceActivationStatus;
            setVoiceStatus(vs);
            if (!isRecordingRef.current && !isTranscribingRef.current) {
              if (vs.state === 'wake_detected') onVoiceStateChange('wake_detected');
              else if (vs.state === 'listening') onVoiceStateChange('listening');
              else if (vs.state === 'followup') onVoiceStateChange('followup');
              else if (vs.state === 'processing' && vs.stt_active)
                onVoiceStateChange('transcribing');
              else if (vs.state === 'error') onVoiceStateChange('error');
              else onVoiceStateChange('idle');
            }
          } else if (msg.type === 'wake_detected') {
            setLocalError(null);
            setPendingTranscript(null);
            setLiveTranscriptLine(`Listening (${msg.phrase || 'Hey Baymax'})...`);
          } else if (msg.type === 'tts_duck') {
            ttsPlayerRef.current?.setDucked(Boolean(msg.ducked));
          } else if (msg.type === 'voice_transcript') {
            setLocalError(null);
            setLiveTranscriptLine(msg.text || '');
          } else if (msg.type === 'voice_turn_start') {
            ttsPlayerRef.current?.setDucked(false);
            if (msg.conversation_id && msg.conversation_id !== activeConversationIdRef.current) {
              onSelectConversation(msg.conversation_id);
            }
            quickResponseTextRef.current = '';
            setQuickResponseText('');
            setSpokenCharIndex(-1);
            setActiveAgentSteps([]);
            onChatPhaseChange('thinking');

            const liveTts = telemetryRef.current?.tts;
            const shouldSpeak =
              liveTts?.enabled !== false &&
              liveTts?.auto_speak !== false &&
              liveTts?.configured_engine !== 'browser';
            if (shouldSpeak && ttsPlayerRef.current) {
              const uid = `vutt_${Date.now()}`;
              voiceTurnTtsUidRef.current = uid;
              voiceTurnTtsReadyRef.current = false;
              voiceTurnTtsBufferRef.current = '';
              voiceTurnTtsFlushPendingRef.current = false;
              activeTtsUidRef.current = uid;
              ttsPlayerRef.current
                .startStreamingUtterance(uid)
                .then(() => {
                  if (voiceTurnTtsUidRef.current !== uid) return;
                  voiceTurnTtsReadyRef.current = true;
                  if (voiceTurnTtsBufferRef.current) {
                    ttsPlayerRef.current?.appendToken(uid, voiceTurnTtsBufferRef.current);
                    voiceTurnTtsBufferRef.current = '';
                  }
                  if (voiceTurnTtsFlushPendingRef.current) {
                    ttsPlayerRef.current?.flush(uid);
                    voiceTurnTtsFlushPendingRef.current = false;
                    voiceTurnTtsUidRef.current = null;
                  }
                })
                .catch(() => {
                  voiceTurnTtsUidRef.current = null;
                  voiceTurnTtsFlushPendingRef.current = false;
                });
            }
          } else if (msg.type === 'voice_response_delta' && msg.delta) {
            onChatPhaseChange('responding');
            quickResponseTextRef.current += msg.delta;
            setQuickResponseText(quickResponseTextRef.current);
            const uid = voiceTurnTtsUidRef.current;
            if (uid && ttsPlayerRef.current) {
              if (voiceTurnTtsReadyRef.current) {
                ttsPlayerRef.current.appendToken(uid, msg.delta);
              } else {
                voiceTurnTtsBufferRef.current += msg.delta;
              }
            }
          } else if (msg.type === 'voice_tool_event' && msg.event?.summary) {
            setActiveAgentSteps((prev) => [...prev.slice(-3), String(msg.event.summary)]);
          } else if (msg.type === 'voice_ack' && msg.text) {
            if (!quickResponseTextRef.current && ttsPlayerRef.current) {
              ttsPlayerRef.current.speakOneShot(String(msg.text)).catch(() => {});
            }
          } else if (msg.type === 'voice_approval_prompt' && msg.text) {
            if (msg.approval) setPendingApproval(msg.approval);
            if (ttsPlayerRef.current) {
              ttsPlayerRef.current.speakOneShot(String(msg.text)).catch(() => {});
            }
          } else if (msg.type === 'voice_tool_approval' && msg.approval) {
            setPendingApproval(msg.approval);
          } else if (msg.type === 'voice_response_done') {
            ttsPlayerRef.current?.setDucked(false);
            const hadStreamedText = Boolean(quickResponseTextRef.current);
            const finalTxt = String(msg.text || quickResponseTextRef.current || '');
            quickResponseTextRef.current = finalTxt;
            setQuickResponseText(finalTxt);
            const uid = voiceTurnTtsUidRef.current;
            if (uid && ttsPlayerRef.current) {
              if (voiceTurnTtsReadyRef.current) {
                if (voiceTurnTtsBufferRef.current) {
                  ttsPlayerRef.current.appendToken(uid, voiceTurnTtsBufferRef.current);
                  voiceTurnTtsBufferRef.current = '';
                } else if (!hadStreamedText && finalTxt) {
                  ttsPlayerRef.current.appendToken(uid, finalTxt);
                }
                ttsPlayerRef.current.flush(uid);
                voiceTurnTtsUidRef.current = null;
              } else {
                // Socket still initializing: ensure .then() flushes once connected
                if (!voiceTurnTtsBufferRef.current && finalTxt) {
                  voiceTurnTtsBufferRef.current = finalTxt;
                }
                voiceTurnTtsFlushPendingRef.current = true;
              }
            }
            onChatPhaseChange('idle');
            onRefreshTelemetry();
          } else if (msg.type === 'voice_interrupted') {
            voiceTurnTtsUidRef.current = null;
            voiceTurnTtsReadyRef.current = false;
            voiceTurnTtsBufferRef.current = '';
            voiceTurnTtsFlushPendingRef.current = false;
            ttsPlayerRef.current?.setDucked(false);
            stopSpeaking();
            setActiveSpokenPhrase(null);
            setLiveTranscriptLine(
              msg.state === 'listening' ? 'Interrupted — listening...' : 'Speech interrupted'
            );
            onVoiceStateChange('interrupted');
            window.setTimeout(() => {
              onVoiceStateChange(msg.state === 'listening' ? 'listening' : 'idle');
            }, 340);
            onChatPhaseChange('idle');
          } else if (msg.type === 'voice_session_ended' || msg.type === 'followup_expired') {
            setLiveTranscriptLine(msg.message || 'Standing by');
          } else if (msg.type === 'voice_timeout') {
            if (msg.silent_mic) {
              setLocalError(String(msg.message || 'No microphone audio detected.'));
            } else {
              setLiveTranscriptLine(msg.message || 'Standing by');
            }
          } else if (msg.type === 'voice_error' && msg.error) {
            setLocalError(String(msg.error));
            onChatPhaseChange('error');
          }
        } catch {
          // ignore malformed event
        }
      };

      ws.onclose = () => {
        if (voiceWsRef.current === ws) voiceWsRef.current = null;
        if (!closed) {
          reconnectTimer = window.setTimeout(connect, 2500);
        }
      };
    };

    connect();
    return () => {
      closed = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      try {
        voiceWsRef.current?.close();
      } catch {
        // ignore
      }
      voiceWsRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (voiceWsRef.current && voiceWsRef.current.readyState === WebSocket.OPEN) {
      try {
        voiceWsRef.current.send(
          JSON.stringify({
            type: 'ui_context',
            conversation_id: activeConversationId,
            model: selectedModel,
            playback_capable: true,
          })
        );
      } catch {
        // ignore
      }
    }
  }, [activeConversationId, selectedModel]);

  const startRecording = async () => {
    if (isRecording || isTranscribing || isStreaming) return;
    setLocalError(null);
    setPendingTranscript(null);
    setLiveTranscriptLine('Listening...');

    if (telemetry && !telemetry.stt.enabled) {
      setLocalError('Speech-to-text is disabled in Settings.');
      onVoiceStateChange('error');
      return;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setLocalError('Microphone capture is not supported in this browser.');
      onVoiceStateChange('error');
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      mediaStreamRef.current = stream;

      const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : MediaRecorder.isTypeSupported('audio/webm')
          ? 'audio/webm'
          : '';

      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);

      audioChunksRef.current = [];
      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) audioChunksRef.current.push(ev.data);
      };

      recorder.onstop = async () => {
        const blob = new Blob(audioChunksRef.current, {
          type: recorder.mimeType || 'audio/webm',
        });
        audioChunksRef.current = [];
        releaseMicrophone();
        setIsRecording(false);

        if (blob.size < 200) {
          setLocalError('Recording too short.');
          setLiveTranscriptLine(null);
          onVoiceStateChange('error');
          return;
        }

        setIsTranscribing(true);
        setLiveTranscriptLine('Transcribing...');
        onVoiceStateChange('transcribing');
        try {
          const ext = (recorder.mimeType || '').includes('ogg') ? 'ogg' : 'webm';
          const result = await api.transcribeAudio(blob, `ptt.${ext}`);
          if (!result.text || !result.text.trim()) {
            setLocalError('No speech detected.');
            setLiveTranscriptLine(null);
            onVoiceStateChange('error');
          } else {
            const clean = result.text.trim();
            setPendingTranscript(clean);
            setLiveTranscriptLine(clean);
            onVoiceStateChange('idle');
          }
        } catch (err: any) {
          setLocalError(err.message || 'Speech recognition failed.');
          setLiveTranscriptLine(null);
          onVoiceStateChange('error');
        } finally {
          setIsTranscribing(false);
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setIsRecording(true);
      onVoiceStateChange('listening');
    } catch (err: any) {
      releaseMicrophone();
      setIsRecording(false);
      setLiveTranscriptLine(null);
      setLocalError(
        err?.name === 'NotAllowedError'
          ? 'Microphone permission denied.'
          : err?.message || 'Unable to access microphone.'
      );
      onVoiceStateChange('error');
    }
  };

  const stopRecording = () => {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      mediaRecorderRef.current.stop();
    } else {
      releaseMicrophone();
      setIsRecording(false);
      onVoiceStateChange('idle');
    }
  };

  const handleSubmitPrompt = async (textToSubmit: string) => {
    const clean = textToSubmit.trim();
    if (!clean || isStreaming) return;
    setLocalError(null);
    setPendingTranscript(null);
    setLiveTranscriptLine(clean);
    setPendingAutomation(null);
    setPendingApproval(null);
    setActiveAgentSteps([]);
    setInputText('');
    setQuickResponseText('');
    setSpokenCharIndex(-1);
    stopSpeaking();

    let convId = activeConversationId;
    try {
      setIsStreaming(true);
      onChatPhaseChange('thinking');

      if (!convId) {
        const created = await api.createConversation(clean.slice(0, 50), selectedModel);
        convId = created.id;
        onSelectConversation(created.id);
      }

      let gotFirstToken = false;
      const shouldAutoSpeak =
        telemetry?.tts?.enabled !== false &&
        telemetry?.tts?.auto_speak !== false &&
        telemetry?.tts?.configured_engine !== 'browser';
      let ttsUid: string | null = null;
      let ttsReady = false;
      let bufferedBeforeWsOpen = '';
      let ttsInitPromise: Promise<void> | null = null;

      if (shouldAutoSpeak && ttsPlayerRef.current) {
        ttsUid = `utt_${Date.now()}`;
        activeTtsUidRef.current = ttsUid;
        ttsInitPromise = ttsPlayerRef.current
          .startStreamingUtterance(ttsUid)
          .then(() => {
            ttsReady = true;
            if (bufferedBeforeWsOpen && ttsUid && activeTtsUidRef.current === ttsUid) {
              ttsPlayerRef.current?.appendToken(ttsUid, bufferedBeforeWsOpen);
              bufferedBeforeWsOpen = '';
            }
          })
          .catch(() => {
            ttsUid = null;
          });
      }

      await streamChatMessage({
        conversationId: convId,
        content: clean,
        model: selectedModel,
        think: false,
        onEvent: (ev) => {
          if (ev.type === 'meta') {
            if (ev.automation_proposal) setPendingAutomation(ev.automation_proposal);
          } else if (ev.type === 'tool_event' && ev.event?.summary) {
            setActiveAgentSteps((prev) => [...prev.slice(-3), String(ev.event.summary)]);
          } else if (ev.type === 'tool_approval_required' && ev.approval) {
            setPendingApproval(ev.approval);
          } else if (ev.type === 'token' || ev.type === 'thinking') {
            if (!gotFirstToken) {
              gotFirstToken = true;
              onChatPhaseChange('responding');
            }
            if (ev.type === 'token') {
              quickResponseTextRef.current = (quickResponseTextRef.current || '') + ev.delta;
              setQuickResponseText(quickResponseTextRef.current);
              if (ttsUid && activeTtsUidRef.current === ttsUid) {
                if (ttsReady) {
                  if (bufferedBeforeWsOpen) {
                    ttsPlayerRef.current?.appendToken(ttsUid, bufferedBeforeWsOpen);
                    bufferedBeforeWsOpen = '';
                  }
                  ttsPlayerRef.current?.appendToken(ttsUid, ev.delta);
                } else {
                  bufferedBeforeWsOpen += ev.delta;
                }
              }
            }
          } else if (ev.type === 'error') {
            stopSpeaking();
            setLocalError(ev.error || 'Inference error occurred.');
            onChatPhaseChange('error');
          } else if (ev.type === 'cancelled') {
            stopSpeaking();
            onChatPhaseChange('idle');
          } else if (ev.type === 'done' && ev.message) {
            setQuickResponseText(ev.message.content || '');
            if (ttsUid && activeTtsUidRef.current === ttsUid) {
              const finishTts = () => {
                if (bufferedBeforeWsOpen) {
                  ttsPlayerRef.current?.appendToken(ttsUid!, bufferedBeforeWsOpen);
                  bufferedBeforeWsOpen = '';
                }
                ttsPlayerRef.current?.flush(ttsUid!);
              };
              if (ttsReady) {
                finishTts();
              } else if (ttsInitPromise) {
                ttsInitPromise.then(() => {
                  if (ttsUid && activeTtsUidRef.current === ttsUid) finishTts();
                });
              }
            }
            onChatPhaseChange('idle');
            onRefreshTelemetry();
          }
        },
      });
    } catch (err: any) {
      setLocalError(err.message || 'Failed to send message.');
      onChatPhaseChange('error');
    } finally {
      setIsStreaming(false);
    }
  };

  const handleStopStream = async () => {
    stopSpeaking();
    if (!activeConversationId) return;
    try {
      await api.stopGeneration(activeConversationId);
    } catch {
      // ignore
    }
  };

  const handleSpeakResponse = async () => {
    if (!quickResponseText) return;
    if (isSpeakingAudio) {
      stopSpeaking();
      return;
    }

    const useBrowserOnly = telemetry?.tts?.configured_engine === 'browser';
    if (!useBrowserOnly && ttsPlayerRef.current) {
      try {
        await ttsPlayerRef.current.speakText(quickResponseText);
        return;
      } catch {
        // Fallback smoothly to browser speechSynthesis if WS unavailable
      }
    }

    if (typeof window === 'undefined' || !('speechSynthesis' in window)) {
      setLocalError('Speech synthesis unavailable.');
      return;
    }

    const utterance = new SpeechSynthesisUtterance(quickResponseText);
    utterance.rate = 0.98;
    utterance.onstart = () => {
      setIsSpeakingAudio(true);
      setSpokenCharIndex(0);
      onSpeakingChange(true, 0.5);
      let phase = 0;
      speakingTimerRef.current = window.setInterval(() => {
        phase += 0.6;
        onSpeakingChange(true, 0.35 + Math.abs(Math.sin(phase)) * 0.65);
      }, 120);
    };
    utterance.onboundary = (ev) => {
      if (typeof ev.charIndex === 'number') {
        setSpokenCharIndex(ev.charIndex);
      }
    };
    utterance.onend = () => stopSpeaking();
    utterance.onerror = () => stopSpeaking();
    window.speechSynthesis.speak(utterance);
  };

  const localCaptureReady =
    voiceStatus?.capture_owner !== undefined &&
    voiceStatus.capture_owner !== 'none' &&
    voiceStatus.wake_word_enabled &&
    !voiceStatus.muted;

  const speechMode =
    localError || telemetryError || voiceStatus?.state === 'error'
      ? 'error'
      : isRecording ||
        voiceStatus?.state === 'listening' ||
        voiceStatus?.state === 'wake_detected' ||
        voiceStatus?.state === 'followup'
        ? 'listening'
        : isTranscribing || voiceStatus?.stt_active
          ? 'transcribing'
          : isSpeakingAudio || voiceStatus?.state === 'speaking'
            ? 'speaking'
            : faceState === 'thinking' || voiceStatus?.state === 'processing'
              ? 'thinking'
              : faceState === 'responding'
                ? 'responding'
                : 'idle';

  const emergencyActive = Boolean(telemetry?.agent?.emergency_stop?.active);
  const isOpenAIModel = /^(gpt-|chatgpt-|o1|o3|o4)/i.test(selectedModel || '');
  const idleStatusText = !backendReachable
    ? 'Backend offline'
    : emergencyActive
      ? 'Emergency STOP active'
      : isOpenAIModel && telemetry?.openai && !telemetry.openai.api_key_configured
        ? 'Enter OpenAI API key in Settings'
        : isOpenAIModel && telemetry?.openai?.budget?.cutoff_reached
          ? 'Monthly $10 budget cutoff reached'
          : telemetry && !telemetry.ai_engine.connected
            ? 'AI engine offline'
            : voiceStatus?.state === 'followup'
              ? `Listening for follow-up (${voiceStatus.followup_remaining_s}s)`
              : voiceStatus?.state === 'listening' || voiceStatus?.state === 'wake_detected'
                ? 'Full Speech Transcription Active'
                : voiceStatus?.stt_active
                  ? 'Transcribing speech...'
                  : voiceStatus?.muted
                    ? 'Wake word muted'
                    : voiceStatus?.device_status === 'silent'
                      ? 'Mic zero signal · Check mute or Settings'
                      : !voiceStatus?.wake_word_enabled
                        ? 'Standing by'
                        : `Standby · Say "${voiceStatus.wake_phrase || 'Hey Baymax'}"`;

  const renderZoneModules = (zone: 'left' | 'right') => {
    const items = layout[zone];
    return (
      <div className="space-y-4">
        {editMode && (
          <div className="flex items-center justify-between text-[10px] os-mono pb-1 border-b border-[var(--border-subtle)]">
            <span className="os-label">{zone} column</span>
            <button
              type="button"
              onClick={() => setAddTargetZone(addTargetZone === zone ? null : zone)}
              className="flex items-center gap-0.5 hover:text-[var(--text-primary)] text-[var(--text-secondary)]"
            >
              <Plus className="w-3 h-3" /> Add
            </button>
          </div>
        )}

        {editMode && addTargetZone === zone && (
          <div className="p-2 rounded border border-[var(--border-strong)] bg-[var(--bg-primary)] space-y-1 text-[11px] max-h-48 overflow-y-auto">
            {Object.values(MONITORING_MODULES).map((m) => (
              <button
                key={m.id}
                type="button"
                onClick={() => {
                  addHomeModule(zone, m.id);
                  setAddTargetZone(null);
                }}
                className="w-full text-left px-1.5 py-1 rounded hover:bg-[var(--surface-panel)] text-[var(--text-primary)]"
              >
                {m.name}
              </button>
            ))}
          </div>
        )}

        {items.map((item) => (
          <MinimalMetricModule
            key={item.id}
            item={item}
            editMode={editMode}
            onDragStart={() => setDragInfo({ zone, id: item.id })}
            onDrop={() => {
              if (dragInfo && dragInfo.zone === zone) {
                reorderHomeZone(zone, dragInfo.id, item.id);
              }
              setDragInfo(null);
            }}
            onUpdate={(patch) => updateHomeModule(zone, item.id, patch)}
            onRemove={() => removeHomeModule(zone, item.id)}
            onExpandBottom={(tab) => setBottomTab(tab)}
            onNavigate={onNavigate}
            onModelChange={onModelChange}
          />
        ))}
      </div>
    );
  };

  return (
    <div className="h-full w-full overflow-y-auto lg:overflow-hidden px-4 sm:px-6 pt-4 pb-3 flex flex-col">
      {/* Mobile / Tablet Compact Zone Switcher */}
      <div className="lg:hidden flex items-center justify-center gap-3 pt-12 pb-2 text-[11px] os-mono uppercase tracking-wider">
        {(['center', 'left', 'right'] as const).map((sec) => (
          <button
            key={sec}
            type="button"
            onClick={() => setMobileSection(sec)}
            className={
              mobileSection === sec
                ? 'text-[var(--text-primary)] font-semibold border-b border-[var(--text-primary)]'
                : 'text-[var(--text-muted)]'
            }
          >
            {sec === 'center' ? 'Baymax' : sec === 'left' ? 'Hardware & MC' : 'Classes & AI'}
          </button>
        ))}
      </div>

      {/* Main 5-Zone Layout (Left ~22% | Center ~56% | Right ~22%) */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row gap-6 lg:gap-8">
        {/* ZONE A: Left Hardware & Minecraft Monitoring (directly on canvas) */}
        <aside
          aria-label="Hardware and Minecraft Monitoring"
          className={`${mobileSection === 'left' ? 'block' : 'hidden'
            } lg:block w-full lg:w-[22%] lg:max-w-[320px] shrink-0 overflow-y-auto pr-1 pt-1`}
        >
          {renderZoneModules('left')}
        </aside>

        {/* ZONES C, D, F: Center Workspace (Baymax Face + Lyrics + Open Bottom Space) */}
        <section
          aria-label="Central Assistant Workspace"
          className={`${mobileSection === 'center' ? 'flex' : 'hidden'
            } lg:flex flex-1 min-w-0 flex-col justify-between items-center pt-14 lg:pt-16 pb-1`}
        >
          {editMode && (
            <div className="flex items-center gap-3 text-[10px] os-mono text-[var(--text-secondary)]">
              <span>EDIT LAYOUT MODE — drag or configure left/right modules</span>
              <button
                type="button"
                onClick={resetHomeLayout}
                className="underline flex items-center gap-1 hover:text-[var(--text-primary)]"
              >
                <RotateCcw className="w-3 h-3" /> Reset
              </button>
              <button
                type="button"
                onClick={() => setEditMode(false)}
                className="underline font-semibold text-[var(--text-primary)]"
              >
                Done
              </button>
            </div>
          )}

          {/* Centered Baymax Face + Synchronized Lyrics + Minimalist Interaction Trigger */}
          <div className="flex-1 flex flex-col items-center justify-center w-full max-w-2xl gap-5">
            <BaymaxFace state={faceState} size="lg" speakingLevel={speakingLevel} />

            <SynchronizedSpeechFeed
              mode={speechMode}
              transcriptText={pendingTranscript || liveTranscriptLine}
              responseText={quickResponseText}
              spokenCharIndex={spokenCharIndex}
              activePhraseText={activeSpokenPhrase}
              errorText={localError || telemetryError}
              idleStatusText={idleStatusText}
            />

            {/* Pending Transcription Review / NL Automation Inline Confirm (borderless hairline) */}
            {pendingTranscript !== null && (
              <div className="flex items-center gap-3 text-[11px] os-mono">
                <button
                  type="button"
                  onClick={() => handleSubmitPrompt(pendingTranscript)}
                  className="underline font-medium text-[var(--text-primary)]"
                >
                  Send Voice Input
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setInputText(pendingTranscript);
                    setPendingTranscript(null);
                    setInputVisible(true);
                  }}
                  className="text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                >
                  Edit
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPendingTranscript(null);
                    setLiveTranscriptLine(null);
                  }}
                  className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                >
                  Clear
                </button>
              </div>
            )}

            {pendingApproval && (
              <div className="flex flex-col items-center justify-center gap-1 text-[11px] border-b border-[var(--border-subtle)] pb-1.5">
                <div className="flex flex-wrap items-center justify-center gap-3">
                  <span className="os-mono text-[var(--status-warn)]">
                    {pendingApproval.taint_escalated ? 'Taint-Escalated Action:' : 'Protected Action:'}
                  </span>
                  <span className="text-[var(--text-primary)] truncate max-w-xs">
                    {pendingApproval.tool_name} ({pendingApproval.tool_id})
                  </span>
                  <button
                    type="button"
                    onClick={async () => {
                      const res: any = await api.decideToolApproval(pendingApproval.id, true);
                      setPendingApproval(null);
                      if (res?.agent_resume?.response) {
                        setQuickResponseText(res.agent_resume.response);
                      }
                      onTransientSuccess();
                      onRefreshTelemetry();
                    }}
                    className="os-mono underline flex items-center gap-0.5 text-[var(--text-primary)]"
                  >
                    <Check className="w-3 h-3" /> Confirm
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      const res: any = await api.decideToolApproval(pendingApproval.id, false);
                      setPendingApproval(null);
                      if (res?.agent_resume?.response) {
                        setQuickResponseText(res.agent_resume.response);
                      }
                      onRefreshTelemetry();
                    }}
                    className="os-mono text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                  >
                    Reject
                  </button>
                </div>
                {pendingApproval.reason && (
                  <div className="text-[10px] text-[var(--status-warn)] text-center max-w-xl px-2">
                    {pendingApproval.reason}
                  </div>
                )}
              </div>
            )}

            {activeAgentSteps.length > 0 && isStreaming && (
              <div className="text-[10px] os-mono text-[var(--text-muted)] text-center max-w-md truncate">
                {activeAgentSteps[activeAgentSteps.length - 1]}
              </div>
            )}

            {pendingAutomation && (
              <div className="flex items-center gap-3 text-[11px] border-b border-[var(--border-subtle)] pb-1">
                <CalendarClock className="w-3.5 h-3.5 text-[var(--text-secondary)]" />
                <span className="text-[var(--text-primary)] truncate max-w-xs">
                  {pendingAutomation.name}
                </span>
                <button
                  type="button"
                  onClick={async () => {
                    await api.approveAutomation(pendingAutomation.id, true);
                    setPendingAutomation(null);
                    onTransientSuccess();
                    onRefreshTelemetry();
                  }}
                  className="os-mono underline flex items-center gap-0.5 text-[var(--text-primary)]"
                >
                  <Check className="w-3 h-3" /> Approve
                </button>
                <button
                  type="button"
                  onClick={() => setPendingAutomation(null)}
                  className="text-[var(--text-muted)]"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            )}

            {/* Minimalist Whisper-Light Voice & Underline Text Controls */}
            <div className="w-full max-w-md flex flex-col items-center gap-2 pt-1">
              <div className="flex items-center gap-4 text-[var(--text-secondary)]">
                <button
                  type="button"
                  onClick={async () => {
                    if (isRecording) {
                      stopRecording();
                      return;
                    }
                    if (localCaptureReady) {
                      try {
                        await api.triggerVoiceListen();
                      } catch (err: any) {
                        setLocalError(err?.message || 'Could not trigger voice listening.');
                      }
                      return;
                    }
                    startRecording();
                  }}
                  disabled={isTranscribing || isStreaming}
                  title={
                    isRecording
                      ? 'Stop Voice Capture'
                      : localCaptureReady
                        ? `Speak Now (single local stream: ${voiceStatus?.active_device_name || 'Mic'})`
                        : 'Speak to Baymax'
                  }
                  aria-label={isRecording ? 'Stop recording' : 'Start voice input'}
                  className="p-2 rounded-full hover:text-[var(--text-primary)] transition-colors relative"
                  style={
                    isRecording ||
                      voiceStatus?.state === 'listening' ||
                      voiceStatus?.state === 'wake_detected'
                      ? { color: 'var(--status-ok)' }
                      : voiceStatus?.muted || voiceStatus?.state === 'disabled'
                        ? { color: 'var(--text-muted)' }
                        : undefined
                  }
                >
                  {voiceStatus?.muted || voiceStatus?.state === 'disabled' ? (
                    <MicOff className="w-4 h-4" />
                  ) : isRecording ? (
                    <Square className="w-4 h-4" />
                  ) : (
                    <Mic className="w-4 h-4" />
                  )}
                </button>

                <button
                  type="button"
                  onClick={async () => {
                    try {
                      if (voiceStatus && !voiceStatus.wake_word_enabled) {
                        await api.updateSettings({
                          voice_wake_word_enabled: true,
                          voice_wake_muted: false,
                        });
                        const fresh = await api.getVoiceStatus();
                        setVoiceStatus(fresh);
                      } else {
                        const nextMuted = !(voiceStatus?.muted ?? false);
                        const updated = await api.setVoiceMuted(nextMuted);
                        setVoiceStatus(updated);
                      }
                      onRefreshTelemetry();
                    } catch (err: any) {
                      setLocalError(err?.message || 'Failed to update wake-word state.');
                    }
                  }}
                  title={
                    voiceStatus?.muted || !voiceStatus?.wake_word_enabled
                      ? `Enable '${voiceStatus?.wake_phrase || 'Hey Baymax'}' Wake Word`
                      : `Mute '${voiceStatus?.wake_phrase || 'Hey Baymax'}' Wake Word`
                  }
                  className={`text-[10px] os-mono transition-colors ${voiceStatus?.wake_word_enabled && !voiceStatus?.muted
                    ? 'text-[var(--text-primary)] underline'
                    : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                    }`}
                >
                  {voiceStatus?.state === 'listening' || voiceStatus?.state === 'wake_detected'
                    ? 'stt:active'
                    : voiceStatus?.state === 'followup'
                      ? `followup:${voiceStatus.followup_remaining_s}s`
                      : voiceStatus?.muted
                        ? 'wake:muted'
                        : voiceStatus?.wake_word_enabled
                          ? 'wake:on'
                          : 'wake:off'}
                </button>

                {!inputVisible ? (
                  <button
                    type="button"
                    onClick={() => setInputVisible(true)}
                    className="text-[11px] os-mono text-[var(--text-muted)] hover:text-[var(--text-primary)] border-b border-transparent hover:border-[var(--border-subtle)] pb-0.5 transition-colors"
                  >
                    type command or ask...
                  </button>
                ) : (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      handleSubmitPrompt(inputText);
                    }}
                    className="flex items-center gap-2 border-b border-[var(--border-strong)] pb-0.5 w-72 sm:w-80"
                  >
                    <input
                      autoFocus
                      type="text"
                      value={inputText}
                      onChange={(e) => setInputText(e.target.value)}
                      placeholder={`Ask Baymax (${selectedModel})...`}
                      disabled={isStreaming}
                      className="flex-1 bg-transparent text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
                    />
                    {isStreaming ? (
                      <button type="button" onClick={handleStopStream} title="Stop">
                        <Square className="w-3.5 h-3.5" />
                      </button>
                    ) : (
                      <button
                        type="submit"
                        disabled={!inputText.trim()}
                        className="text-[var(--text-primary)] disabled:opacity-30"
                        title="Send"
                      >
                        <Send className="w-3.5 h-3.5" />
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setInputVisible(false)}
                      className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                      title="Hide input"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </form>
                )}

                {quickResponseText && !isStreaming && (
                  <button
                    type="button"
                    onClick={handleSpeakResponse}
                    title={isSpeakingAudio ? 'Stop speaking' : 'Read response aloud'}
                    className="p-1.5 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                  >
                    {isSpeakingAudio ? (
                      <VolumeX className="w-3.5 h-3.5" />
                    ) : (
                      <Volume2 className="w-3.5 h-3.5" />
                    )}
                  </button>
                )}

                {quickResponseText && (
                  <button
                    type="button"
                    onClick={() => {
                      setQuickResponseText(null);
                      setLiveTranscriptLine(null);
                      stopSpeaking();
                    }}
                    title="Clear speech feed"
                    className="text-[10px] os-mono text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                  >
                    clear
                  </button>
                )}
              </div>
            </div>
          </div>

          {/* ZONE F: Open Negative Space by Default + Expandable Bottom Workspace */}
          <div className="w-full pt-2">
            <BottomWorkspace
              activeTab={bottomTab}
              onSelectTab={setBottomTab}
              onNavigate={onNavigate}
            />
          </div>
        </section>

        {/* ZONE E: Right Classes, Academic Overview & Configurable Secondary Graphs */}
        <aside
          aria-label="Classes and Personal Productivity Overview"
          className={`${mobileSection === 'right' ? 'block' : 'hidden'
            } lg:block w-full lg:w-[22%] lg:max-w-[320px] shrink-0 overflow-y-auto pl-1 pt-1`}
        >
          {renderZoneModules('right')}
        </aside>
      </div>
    </div>
  );
};
