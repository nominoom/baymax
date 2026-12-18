import React, { useMemo, useState } from 'react';
import type { GraphTimeWindow } from '../../types';

export interface GraphPoint {
  ts: number;
  value: number | null | undefined;
}

interface MinimalLineGraphProps {
  points: GraphPoint[];
  timeWindow?: GraphTimeWindow;
  maxValue?: number;
  unit?: string;
  height?: number;
  expanded?: boolean;
  onExpandClick?: () => void;
}

const WINDOW_MS: Record<GraphTimeWindow, number> = {
  '1m': 60 * 1000,
  '5m': 5 * 60 * 1000,
  '15m': 15 * 60 * 1000,
  '1h': 60 * 60 * 1000,
};

export const MinimalLineGraph: React.FC<MinimalLineGraphProps> = ({
  points,
  timeWindow = '5m',
  maxValue,
  unit = '',
  height = 28,
  expanded = false,
  onExpandClick,
}) => {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const filtered = useMemo(() => {
    const valid = points.filter(
      (p): p is { ts: number; value: number } =>
        typeof p.value === 'number' && Number.isFinite(p.value)
    );
    if (valid.length === 0) return [];
    const latestTs = valid[valid.length - 1].ts;
    const cutoff = latestTs - WINDOW_MS[timeWindow];
    const inWin = valid.filter((p) => p.ts >= cutoff);
    return inWin.length >= 2 ? inWin : valid.slice(-Math.min(valid.length, 20));
  }, [points, timeWindow]);

  if (filtered.length < 2) {
    return (
      <div
        className="w-full flex items-center text-[10px] os-mono text-[var(--text-muted)]"
        style={{ height }}
      >
        <span className="w-full border-b border-dashed border-[var(--border-subtle)] pb-0.5">
          awaiting samples ({timeWindow})
        </span>
      </div>
    );
  }

  const w = expanded ? 520 : 200;
  const h = height;
  const minVal = Math.min(...filtered.map((p) => p.value));
  const peak = maxValue !== undefined ? maxValue : Math.max(...filtered.map((p) => p.value), minVal + 1);
  const span = Math.max(0.0001, peak - minVal);

  const coords = filtered.map((p, idx) => {
    const x = (idx / (filtered.length - 1)) * w;
    const norm = Math.max(0, Math.min(1, (p.value - minVal) / span));
    const y = h - 3 - norm * (h - 6);
    return { x, y, p };
  });

  const polyline = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
  const hovered = hoverIdx !== null && coords[hoverIdx] ? coords[hoverIdx] : null;

  return (
    <div
      className={`relative w-full select-none ${onExpandClick ? 'cursor-pointer' : ''}`}
      onClick={onExpandClick}
      onMouseLeave={() => setHoverIdx(null)}
    >
      {hovered && (
        <div className="absolute -top-4 right-0 text-[10px] os-mono text-[var(--text-primary)] pointer-events-none">
          {hovered.p.value.toFixed(1)}
          {unit} · {new Date(hovered.p.ts).toLocaleTimeString([], { minute: '2-digit', second: '2-digit' })}
        </div>
      )}

      <svg
        viewBox={`0 0 ${w} ${h}`}
        preserveAspectRatio="none"
        className="w-full overflow-visible"
        style={{ height }}
        onMouseMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          const relX = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)));
          const idx = Math.round(relX * (coords.length - 1));
          setHoverIdx(idx);
        }}
      >
        {expanded && (
          <>
            <line x1="0" y1={h * 0.25} x2={w} y2={h * 0.25} stroke="var(--border-subtle)" strokeWidth="0.6" />
            <line x1="0" y1={h * 0.5} x2={w} y2={h * 0.5} stroke="var(--border-subtle)" strokeWidth="0.6" />
            <line x1="0" y1={h * 0.75} x2={w} y2={h * 0.75} stroke="var(--border-subtle)" strokeWidth="0.6" />
          </>
        )}
        <line
          x1="0"
          y1={h - 1}
          x2={w}
          y2={h - 1}
          stroke="var(--border-subtle)"
          strokeWidth="0.6"
        />
        <polyline
          fill="none"
          stroke="var(--text-primary)"
          strokeWidth="1.25"
          strokeLinecap="round"
          strokeLinejoin="round"
          points={polyline}
        />
        {hovered && (
          <circle
            cx={hovered.x}
            cy={hovered.y}
            r="2.4"
            fill="var(--text-primary)"
          />
        )}
      </svg>
    </div>
  );
};
