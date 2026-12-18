import React from 'react';
import { BaymaxFaceState } from '../../types';

interface BaymaxFaceProps {
  state: BaymaxFaceState;
  automationRunning?: boolean;
  size?: 'sm' | 'md' | 'lg';
  speakingLevel?: number;
  className?: string;
}

export const BaymaxLogoMark: React.FC<{ className?: string }> = ({
  className = 'w-8 h-5',
}) => (
  <svg
    viewBox="0 0 120 44"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    className={className}
    aria-hidden="true"
  >
    <line
      x1="28"
      y1="22"
      x2="92"
      y2="22"
      stroke="currentColor"
      strokeWidth="3.5"
      strokeLinecap="round"
    />
    <circle cx="24" cy="22" r="10.5" fill="currentColor" />
    <circle cx="96" cy="22" r="10.5" fill="currentColor" />
  </svg>
);

const STATE_LABELS: Record<BaymaxFaceState, string> = {
  idle: 'Baymax is on standby',
  wake_detected: 'Wake phrase detected',
  listening: 'Baymax is listening',
  followup: 'Baymax is ready for follow-up',
  interrupted: 'Voice interrupted',
  transcribing: 'Baymax is processing speech',
  thinking: 'Baymax is thinking',
  responding: 'Baymax is responding',
  speaking: 'Baymax is speaking',
  automation: 'Baymax background task running',
  success: 'Action completed',
  error: 'Attention required',
  disconnected: 'Offline / disconnected',
};

export const BaymaxFace: React.FC<BaymaxFaceProps> = ({
  state,
  size = 'lg',
  speakingLevel = 0,
  className = '',
}) => {
  const dimensions =
    size === 'sm'
      ? 'w-28 h-12'
      : size === 'md'
      ? 'w-44 h-16'
      : 'w-56 sm:w-64 md:w-72 h-20 sm:h-24';

  const inkColor =
    state === 'error'
      ? 'var(--status-warn)'
      : state === 'disconnected'
      ? 'var(--text-muted)'
      : 'var(--text-primary)';

  const opacityClass =
    state === 'disconnected'
      ? 'opacity-35'
      : state === 'followup'
      ? 'opacity-90'
      : 'opacity-100';

  const eyeRadius =
    state === 'speaking'
      ? 19 + Math.min(3.2, Math.max(0, speakingLevel) * 3.2)
      : state === 'wake_detected'
      ? 22.8
      : state === 'interrupted'
      ? 16.8
      : state === 'listening'
      ? 21.5
      : state === 'followup'
      ? 20.8
      : state === 'thinking' || state === 'transcribing'
      ? 18.2
      : 20;

  const eyeOffset =
    state === 'thinking' || state === 'transcribing'
      ? 56
      : state === 'wake_detected'
      ? 45
      : 48;

  const faceWrapperClass =
    state === 'idle' || state === 'automation'
      ? 'baymax-face-idle'
      : state === 'responding'
      ? 'baymax-face-responding'
      : '';

  const eyeClass = state === 'idle' || state === 'automation' ? 'baymax-eye-blink' : '';
  const lineClass = state === 'thinking' || state === 'transcribing' ? 'baymax-line-thinking' : '';

  return (
    <div
      className={`inline-flex flex-col items-center justify-center select-none transition-opacity duration-300 ${opacityClass} ${className}`}
      role="img"
      aria-label={STATE_LABELS[state]}
      title={STATE_LABELS[state]}
    >
      <svg
        viewBox="0 0 260 88"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        className={`${dimensions} ${faceWrapperClass} transition-transform duration-200`}
      >
        <line
          x1={eyeOffset + eyeRadius - 4}
          y1="44"
          x2={260 - eyeOffset - eyeRadius + 4}
          y2="44"
          stroke={inkColor}
          strokeWidth="4.2"
          strokeLinecap="round"
          className={`${lineClass} transition-all duration-300`}
        />
        <circle
          cx={eyeOffset}
          cy="44"
          r={eyeRadius}
          fill={inkColor}
          className={`${eyeClass} transition-all duration-200`}
        />
        <circle
          cx={260 - eyeOffset}
          cy="44"
          r={eyeRadius}
          fill={inkColor}
          className={`${eyeClass} transition-all duration-200`}
        />
      </svg>
    </div>
  );
};
