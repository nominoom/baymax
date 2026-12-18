import React from 'react';

interface SparklineProps {
  values: (number | null | undefined)[];
  height?: number;
  maxValue?: number;
  label?: string;
  unit?: string;
}

export const Sparkline: React.FC<SparklineProps> = ({
  values,
  height = 34,
  maxValue,
  label,
  unit = '',
}) => {
  const clean = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
  if (clean.length < 2) {
    return (
      <div
        className="w-full flex items-center justify-between px-2 border border-dashed border-[var(--border-subtle)] rounded text-[10px] os-mono text-[var(--text-muted)]"
        style={{ height }}
      >
        <span>{label || 'TREND'}</span>
        <span>Awaiting samples...</span>
      </div>
    );
  }

  const minVal = Math.min(...clean);
  const peak = maxValue !== undefined ? maxValue : Math.max(...clean, minVal + 1);
  const span = Math.max(0.0001, peak - minVal);
  const w = 220;
  const h = height;

  const points = clean
    .map((val, idx) => {
      const x = (idx / (clean.length - 1)) * w;
      const norm = Math.max(0, Math.min(1, (val - minVal) / span));
      const y = h - 4 - norm * (h - 8);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(' ');

  const latest = clean[clean.length - 1];

  return (
    <div className="w-full space-y-1">
      {label && (
        <div className="flex items-center justify-between text-[10px] os-mono text-[var(--text-muted)]">
          <span className="uppercase tracking-wider">{label}</span>
          <span>
            {latest.toFixed(1)}
            {unit}
          </span>
        </div>
      )}
      <svg
        viewBox={`0 0 ${w} ${h}`}
        preserveAspectRatio="none"
        className="w-full rounded border border-[var(--border-subtle)] bg-[var(--surface-inset)]"
        style={{ height }}
      >
        <polyline
          fill="none"
          stroke="var(--text-primary)"
          strokeWidth="1.25"
          strokeLinejoin="round"
          strokeLinecap="round"
          points={points}
        />
      </svg>
    </div>
  );
};
