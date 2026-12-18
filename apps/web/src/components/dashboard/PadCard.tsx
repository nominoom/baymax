import React, { useState } from 'react';
import {
  ChevronDown,
  ChevronUp,
  Copy,
  GripVertical,
  Maximize2,
  SlidersHorizontal,
  X,
} from 'lucide-react';
import { MONITORING_MODULES } from '../../lib/modules';
import type { NavSection, PadConfig, PadDensity } from '../../types';
import { PadContent } from './PadContent';

interface PadCardProps {
  pad: PadConfig;
  editMode: boolean;
  isDragOver: boolean;
  onDragStart: () => void;
  onDragOver: (e: React.DragEvent) => void;
  onDrop: () => void;
  onUpdate: (patch: Partial<PadConfig>) => void;
  onDuplicate: () => void;
  onRemove: () => void;
  onOpenDetail: () => void;
  onNavigate: (section: NavSection) => void;
  onModelChange: (model: string) => void;
}

const SPAN_CLASS: Record<number, string> = {
  3: 'lg:col-span-3 md:col-span-6 col-span-12',
  4: 'lg:col-span-4 md:col-span-6 col-span-12',
  6: 'lg:col-span-6 md:col-span-6 col-span-12',
  8: 'lg:col-span-8 md:col-span-12 col-span-12',
  12: 'col-span-12',
};

const ROW_SPAN_CLASS: Record<number, string> = {
  1: 'row-span-1',
  2: 'lg:row-span-2',
  3: 'lg:row-span-3',
};

const DENSITIES: PadDensity[] = ['compact', 'standard', 'expanded'];
const COL_SPANS = [3, 4, 6, 8, 12];

export const PadCard: React.FC<PadCardProps> = ({
  pad,
  editMode,
  isDragOver,
  onDragStart,
  onDragOver,
  onDrop,
  onUpdate,
  onDuplicate,
  onRemove,
  onOpenDetail,
  onNavigate,
  onModelChange,
}) => {
  const [configOpen, setConfigOpen] = useState(false);
  const mod = MONITORING_MODULES[pad.moduleId];
  const displayTitle = pad.title || mod?.name || pad.moduleId;

  const cycleDensity = () => {
    const idx = DENSITIES.indexOf(pad.density);
    onUpdate({ density: DENSITIES[(idx + 1) % DENSITIES.length] });
  };

  const toggleMetric = (metricId: string) => {
    const hidden = pad.hiddenMetrics.includes(metricId)
      ? pad.hiddenMetrics.filter((m) => m !== metricId)
      : [...pad.hiddenMetrics, metricId];
    onUpdate({ hiddenMetrics: hidden });
  };

  return (
    <section
      draggable={editMode}
      onDragStart={onDragStart}
      onDragOver={onDragOver}
      onDrop={onDrop}
      aria-label={`${displayTitle} monitoring pad`}
      className={`${SPAN_CLASS[pad.colSpan] || SPAN_CLASS[4]} ${
        !pad.collapsed ? ROW_SPAN_CLASS[pad.rowSpan] || '' : ''
      } os-panel os-panel-hover rounded-md transition-all flex flex-col relative ${
        editMode ? 'ring-1 ring-[var(--border-strong)]' : ''
      } ${isDragOver ? 'outline-2 outline-dashed outline-[var(--text-primary)]' : ''}`}
    >
      {/* Pad Header */}
      <div className="px-3 py-2 border-b border-[var(--border-subtle)] flex items-center justify-between gap-2 select-none">
        <div className="flex items-center gap-1.5 min-w-0">
          {editMode && (
            <span
              className="cursor-grab active:cursor-grabbing text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              title="Drag to reposition Pad"
            >
              <GripVertical className="w-3.5 h-3.5" />
            </span>
          )}
          <span className="os-label truncate">{displayTitle}</span>
          {pad.refreshBehavior === 'paused' && (
            <span className="text-[9px] os-mono px-1 rounded border border-[var(--border-subtle)] text-[var(--text-muted)]">
              PAUSED
            </span>
          )}
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {editMode ? (
            <>
              <button
                type="button"
                onClick={cycleDensity}
                className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[9px] os-mono text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                title="Cycle Pad density (compact / standard / expanded)"
              >
                {pad.density.slice(0, 3).toUpperCase()}
              </button>
              <button
                type="button"
                onClick={() => {
                  const idx = COL_SPANS.indexOf(pad.colSpan);
                  const nextW = COL_SPANS[(idx + 1) % COL_SPANS.length];
                  onUpdate({ colSpan: nextW });
                }}
                className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[9px] os-mono text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                title="Resize Pad width"
              >
                {pad.colSpan}C
              </button>
              <button
                type="button"
                onClick={() => onUpdate({ rowSpan: pad.rowSpan === 1 ? 2 : 1 })}
                className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[9px] os-mono text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                title="Toggle Pad height"
              >
                {pad.rowSpan}R
              </button>
              <button
                type="button"
                onClick={() => setConfigOpen((prev) => !prev)}
                className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-secondary)]"
                title="Configure module & metrics"
              >
                <SlidersHorizontal className="w-3 h-3" />
              </button>
              <button
                type="button"
                onClick={onDuplicate}
                className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-secondary)]"
                title="Duplicate Pad"
              >
                <Copy className="w-3 h-3" />
              </button>
              <button
                type="button"
                onClick={onRemove}
                className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-muted)] hover:text-[var(--status-err)]"
                title="Remove Pad from dashboard"
              >
                <X className="w-3 h-3" />
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                onClick={() => setConfigOpen((prev) => !prev)}
                className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                title="Pad metrics & module options"
              >
                <SlidersHorizontal className="w-3 h-3" />
              </button>
              <button
                type="button"
                onClick={() => onUpdate({ collapsed: !pad.collapsed })}
                className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                title={pad.collapsed ? 'Expand Pad' : 'Collapse Pad'}
              >
                {pad.collapsed ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronUp className="w-3.5 h-3.5" />
                )}
              </button>
              <button
                type="button"
                onClick={onOpenDetail}
                className="p-1 rounded hover:bg-[var(--surface-inset)] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                title="Open Level 3 Detail View"
              >
                <Maximize2 className="w-3 h-3" />
              </button>
            </>
          )}
        </div>
      </div>

      {/* Inline Pad Configurator (Swap source, toggle metrics, density) */}
      {configOpen && (
        <div className="p-2.5 border-b border-[var(--border-subtle)] bg-[var(--surface-inset)] space-y-2 text-[11px]">
          <div className="flex items-center justify-between gap-2">
            <span className="os-label">Source</span>
            <select
              value={pad.moduleId}
              onChange={(e) => onUpdate({ moduleId: e.target.value, hiddenMetrics: [], title: undefined })}
              className="os-input rounded px-2 py-0.5 text-[11px] os-mono flex-1 max-w-[200px]"
            >
              {Object.values(MONITORING_MODULES).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center justify-between gap-2">
            <span className="os-label">Density</span>
            <div className="flex gap-1">
              {DENSITIES.map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => onUpdate({ density: d })}
                  className={`px-2 py-0.5 rounded text-[10px] os-mono border ${
                    pad.density === d
                      ? 'bg-[var(--accent)] text-[var(--accent-contrast)] border-[var(--accent)]'
                      : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
                  }`}
                >
                  {d}
                </button>
              ))}
            </div>
          </div>

          {mod && mod.metrics.length > 0 && (
            <div>
              <div className="os-label mb-1">Visible Metrics</div>
              <div className="flex flex-wrap gap-1.5">
                {mod.metrics.map((m) => {
                  const checked = !pad.hiddenMetrics.includes(m.id);
                  return (
                    <label
                      key={m.id}
                      className="flex items-center gap-1 px-1.5 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-panel)] text-[10px] cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleMetric(m.id)}
                        className="accent-current"
                      />
                      <span>{m.label}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Pad Body */}
      {!pad.collapsed && (
        <div
          className={`flex-1 ${
            pad.density === 'compact' ? 'p-2.5' : pad.density === 'expanded' ? 'p-4' : 'p-3'
          }`}
        >
          <PadContent
            pad={pad}
            onNavigate={onNavigate}
            onModelChange={onModelChange}
          />
        </div>
      )}
    </section>
  );
};
