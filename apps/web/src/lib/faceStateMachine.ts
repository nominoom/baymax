import type { BaymaxFaceState } from '../types';

export interface FaceStateSignals {
  backendReachable: boolean;
  ollamaConnected: boolean;
  voicePhase: 'idle' | 'wake_detected' | 'listening' | 'followup' | 'interrupted' | 'transcribing' | 'error';
  chatPhase: 'idle' | 'thinking' | 'responding' | 'error';
  isSpeaking: boolean;
  transientSuccess: boolean;
  automationRunningCount: number;
  activeToolCount?: number;
}

/**
 * Centralized priority-ordered Baymax facial state resolver.
 */
export function resolveBaymaxFaceState(signals: FaceStateSignals): BaymaxFaceState {
  if (!signals.backendReachable || !signals.ollamaConnected) {
    return 'disconnected';
  }
  if (signals.voicePhase === 'error' || signals.chatPhase === 'error') {
    return 'error';
  }
  if (signals.voicePhase === 'interrupted') {
    return 'interrupted';
  }
  if (signals.voicePhase === 'wake_detected') {
    return 'wake_detected';
  }
  if (signals.voicePhase === 'listening') {
    return 'listening';
  }
  if (signals.voicePhase === 'transcribing') {
    return 'transcribing';
  }
  if (signals.isSpeaking) {
    return 'speaking';
  }
  if (signals.chatPhase === 'thinking') {
    return 'thinking';
  }
  if (signals.chatPhase === 'responding') {
    return 'responding';
  }
  if (signals.voicePhase === 'followup') {
    return 'followup';
  }
  if ((signals.activeToolCount || 0) > 0) {
    return 'thinking';
  }
  if (signals.transientSuccess) {
    return 'success';
  }
  if (signals.automationRunningCount > 0) {
    return 'automation';
  }
  return 'idle';
}
