import React, { useEffect, useRef } from 'react';
import type { BaymaxFaceState } from '../../types';

interface GeometricCoreProps {
  state: BaymaxFaceState;
  speakingLevel?: number;
  paused?: boolean;
  size?: 'sm' | 'md' | 'lg';
}

const STATE_DESCRIPTIONS: Record<BaymaxFaceState, string> = {
  idle: 'STANDBY // NOMINAL',
  wake_detected: 'WAKE PHRASE // DETECTED',
  listening: 'AUDIO INPUT // CAPTURING',
  followup: 'CONVERSATIONAL WINDOW // READY',
  interrupted: 'BARGE-IN // INTERRUPTED',
  transcribing: 'LOCAL WHISPER // DECODING',
  thinking: 'INFERENCE // REASONING',
  responding: 'STREAM // SYNTHESIZING',
  speaking: 'VOICE OUTPUT // ACTIVE',
  automation: 'SCHEDULER // BACKGROUND JOB',
  success: 'EXECUTION // VERIFIED',
  error: 'FAULT // ATTENTION REQUIRED',
  disconnected: 'OFFLINE // RUNTIME UNREACHABLE',
};

type Vec3 = [number, number, number];

// Outer cube + inner octahedron vertices for restrained architectural wireframe
const CUBE_VERTS: Vec3[] = [
  [-1, -1, -1],
  [1, -1, -1],
  [1, 1, -1],
  [-1, 1, -1],
  [-1, -1, 1],
  [1, -1, 1],
  [1, 1, 1],
  [-1, 1, 1],
];

const CUBE_EDGES: [number, number][] = [
  [0, 1], [1, 2], [2, 3], [3, 0],
  [4, 5], [5, 6], [6, 7], [7, 4],
  [0, 4], [1, 5], [2, 6], [3, 7],
  // Subtle diagonal architectural bracing on two faces
  [0, 2], [4, 6],
];

const OCT_VERTS: Vec3[] = [
  [0.72, 0, 0],
  [-0.72, 0, 0],
  [0, 0.72, 0],
  [0, -0.72, 0],
  [0, 0, 0.72],
  [0, 0, -0.72],
];

const OCT_EDGES: [number, number][] = [
  [0, 2], [0, 3], [0, 4], [0, 5],
  [1, 2], [1, 3], [1, 4], [1, 5],
  [2, 4], [4, 3], [3, 5], [5, 2],
];

function project(v: Vec3, ax: number, ay: number, scale: number, cx: number, cy: number): [number, number] {
  const cosY = Math.cos(ay);
  const sinY = Math.sin(ay);
  const x1 = v[0] * cosY - v[2] * sinY;
  const z1 = v[0] * sinY + v[2] * cosY;

  const cosX = Math.cos(ax);
  const sinX = Math.sin(ax);
  const y2 = v[1] * cosX - z1 * sinX;
  const z2 = v[1] * sinX + z1 * cosX;

  const perspective = 3.6 / (3.6 - z2);
  return [cx + x1 * scale * perspective, cy + y2 * scale * perspective];
}

export const GeometricCore: React.FC<GeometricCoreProps> = ({
  state,
  speakingLevel = 0,
  paused = false,
  size = 'lg',
}) => {
  const outerLinesRef = useRef<(SVGLineElement | null)[]>([]);
  const innerLinesRef = useRef<(SVGLineElement | null)[]>([]);
  const angleRef = useRef({ ax: 0.48, ay: 0.62 });

  const pxSize = size === 'sm' ? 96 : size === 'md' ? 148 : 204;
  const center = pxSize / 2;
  const baseRadius = pxSize * 0.255;

  useEffect(() => {
    const reducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const renderFrame = (scaleFactor: number) => {
      const { ax, ay } = angleRef.current;
      const rOuter = baseRadius * scaleFactor;
      const rInner = baseRadius * (0.86 + (scaleFactor - 1) * 1.3);

      const projectedCube = CUBE_VERTS.map((v) => project(v, ax, ay, rOuter, center, center));
      CUBE_EDGES.forEach(([i, j], idx) => {
        const el = outerLinesRef.current[idx];
        if (!el) return;
        el.setAttribute('x1', projectedCube[i][0].toFixed(1));
        el.setAttribute('y1', projectedCube[i][1].toFixed(1));
        el.setAttribute('x2', projectedCube[j][0].toFixed(1));
        el.setAttribute('y2', projectedCube[j][1].toFixed(1));
      });

      const projectedOct = OCT_VERTS.map((v) =>
        project(v, -ax * 0.8, ay * 1.45, rInner, center, center)
      );
      OCT_EDGES.forEach(([i, j], idx) => {
        const el = innerLinesRef.current[idx];
        if (!el) return;
        el.setAttribute('x1', projectedOct[i][0].toFixed(1));
        el.setAttribute('y1', projectedOct[i][1].toFixed(1));
        el.setAttribute('x2', projectedOct[j][0].toFixed(1));
        el.setAttribute('y2', projectedOct[j][1].toFixed(1));
      });
    };

    renderFrame(1);

    if (paused || reducedMotion || state === 'disconnected') {
      return;
    }

    let rafId = 0;
    let lastTs = performance.now();

    const tick = (now: number) => {
      const dt = Math.min(0.08, (now - lastTs) / 1000);
      lastTs = now;

      let speedY = 0.16;
      let speedX = 0.07;
      let pulse = 1.0;

      if (state === 'listening') {
        speedY = 0.42;
        speedX = 0.18;
        pulse = 1.05 + 0.03 * Math.sin(now * 0.005);
      } else if (state === 'transcribing' || state === 'thinking') {
        speedY = 0.95;
        speedX = 0.45;
        pulse = 1.0 + 0.035 * Math.sin(now * 0.007);
      } else if (state === 'responding') {
        speedY = 0.55;
        speedX = 0.25;
        pulse = 1.02 + 0.045 * Math.sin(now * 0.008);
      } else if (state === 'speaking') {
        speedY = 0.48;
        speedX = 0.2;
        pulse = 1.0 + Math.min(0.14, speakingLevel * 0.14);
      } else if (state === 'automation') {
        speedY = 0.36;
        speedX = 0.14;
      } else if (state === 'error') {
        speedY = 0.04;
        speedX = 0.0;
      }

      angleRef.current.ay += speedY * dt;
      angleRef.current.ax += speedX * dt;
      renderFrame(pulse);
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(rafId);
  }, [state, paused, speakingLevel, baseRadius, center]);

  const strokePrimary =
    state === 'error'
      ? 'var(--status-warn)'
      : state === 'disconnected'
      ? 'var(--text-muted)'
      : 'var(--wireframe-stroke)';

  const strokeSecondary =
    state === 'error' ? 'var(--status-warn)' : 'var(--wireframe-faint)';

  return (
    <div
      className="flex flex-col items-center justify-center select-none"
      role="status"
      aria-label={STATE_DESCRIPTIONS[state]}
    >
      <div
        className={`relative flex items-center justify-center transition-opacity duration-300 ${
          state === 'disconnected' ? 'opacity-45' : 'opacity-100'
        }`}
        style={{ width: pxSize, height: pxSize }}
      >
        <svg
          width={pxSize}
          height={pxSize}
          viewBox={`0 0 ${pxSize} ${pxSize}`}
          className="overflow-visible"
        >
          {/* Subtle architectural calibration ring */}
          <circle
            cx={center}
            cy={center}
            r={pxSize * 0.44}
            fill="none"
            stroke="var(--border-subtle)"
            strokeWidth="1"
            strokeDasharray={state === 'listening' || state === 'thinking' ? '4 4' : undefined}
          />

          {/* Inner geometric octahedron */}
          <g stroke={strokeSecondary} strokeWidth="1" strokeLinecap="round">
            {OCT_EDGES.map((_, idx) => (
              <line
                key={`oct-${idx}`}
                ref={(el) => {
                  innerLinesRef.current[idx] = el;
                }}
              />
            ))}
          </g>

          {/* Outer wireframe cube */}
          <g stroke={strokePrimary} strokeWidth="1.25" strokeLinecap="round">
            {CUBE_EDGES.map((_, idx) => (
              <line
                key={`cube-${idx}`}
                ref={(el) => {
                  outerLinesRef.current[idx] = el;
                }}
              />
            ))}
          </g>

          {/* Restrained Baymax eye-bridge reticle centered cleanly inside core */}
          <g
            transform={`translate(${center}, ${center})`}
            className={state === 'idle' || state === 'automation' ? 'baymax-eye-blink' : ''}
          >
            <line
              x1="-14"
              y1="0"
              x2="14"
              y2="0"
              stroke={strokePrimary}
              strokeWidth="1.5"
              className={state === 'thinking' ? 'baymax-line-thinking' : ''}
            />
            <circle cx="-15" cy="0" r="3" fill={strokePrimary} />
            <circle cx="15" cy="0" r="3" fill={strokePrimary} />
          </g>
        </svg>
      </div>

      <div className="mt-1 flex items-center gap-2 text-[10px] os-mono tracking-[0.16em] uppercase text-[var(--text-muted)]">
        <span
          className="w-1.5 h-1.5 rounded-full"
          style={{
            backgroundColor:
              state === 'error'
                ? 'var(--status-warn)'
                : state === 'disconnected'
                ? 'var(--status-err)'
                : 'var(--status-ok)',
          }}
        />
        <span>{STATE_DESCRIPTIONS[state]}</span>
      </div>
    </div>
  );
};
