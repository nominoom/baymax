import React from 'react';
import { ArrowUpRight, X } from 'lucide-react';
import { MONITORING_MODULES } from '../../lib/modules';
import { useTelemetry } from '../../context/TelemetryContext';
import type { NavSection } from '../../types';
import { PadContent } from './PadContent';

interface PadDetailDrawerProps {
  onNavigate: (section: NavSection) => void;
  onModelChange: (model: string) => void;
}

export const PadDetailDrawer: React.FC<PadDetailDrawerProps> = ({
  onNavigate,
  onModelChange,
}) => {
  const { workspace, detailPadId, setDetailPadId, updateActivePads } = useTelemetry();
  if (!detailPadId) return null;

  const activePads = workspace.presets[workspace.activePreset] || [];
  const pad = activePads.find((p) => p.id === detailPadId);
  if (!pad) return null;

  const mod = MONITORING_MODULES[pad.moduleId];

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/25 backdrop-blur-[2px]"
      onClick={() => setDetailPadId(null)}
    >
      <aside
        className="w-full max-w-xl h-full bg-[var(--bg-primary)] border-l border-[var(--border-strong)] flex flex-col shadow-xl"
        onClick={(e) => e.stopPropagation()}
        aria-label="Detailed Module View"
      >
        <div className="px-5 py-3.5 border-b border-[var(--border-subtle)] bg-[var(--bg-secondary)]/80 flex items-center justify-between gap-3">
          <div>
            <div className="os-label">Level 3 // Detailed Telemetry</div>
            <h2 className="text-sm font-semibold text-[var(--text-primary)] mt-0.5">
              {pad.title || mod?.name || pad.moduleId}
            </h2>
          </div>

          <div className="flex items-center gap-2">
            {mod?.detailSection && (
              <button
                type="button"
                onClick={() => {
                  const target = mod.detailSection!;
                  setDetailPadId(null);
                  onNavigate(target);
                }}
                className="os-btn px-2.5 py-1 rounded text-[11px] flex items-center gap-1"
              >
                <span>Open Workspace</span>
                <ArrowUpRight className="w-3.5 h-3.5" />
              </button>
            )}
            <button
              type="button"
              onClick={() => setDetailPadId(null)}
              className="os-btn p-1.5 rounded"
              aria-label="Close detail view"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {mod && (
            <div className="os-panel rounded-md p-3 text-xs space-y-1">
              <div className="flex justify-between os-mono text-[10px] text-[var(--text-muted)]">
                <span>MODULE: {mod.id}</span>
                <span>SOURCE: {mod.dataSource}</span>
              </div>
              <p className="text-[var(--text-secondary)]">{mod.description}</p>
            </div>
          )}

          <div className="os-panel rounded-md p-4">
            <PadContent
              pad={{ ...pad, density: 'expanded' }}
              ignoreHiddenMetrics
              onNavigate={(sec) => {
                setDetailPadId(null);
                onNavigate(sec);
              }}
              onModelChange={onModelChange}
            />
          </div>

          <div className="os-panel rounded-md p-3.5 space-y-2 text-xs">
            <div className="os-label">Pad Display Settings (Saved Per Session)</div>
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                onClick={() =>
                  updateActivePads((list) =>
                    list.map((p) =>
                      p.id === pad.id
                        ? {
                            ...p,
                            refreshBehavior: p.refreshBehavior === 'stream' ? 'paused' : 'stream',
                          }
                        : p
                    )
                  )
                }
                className="os-btn px-2.5 py-1 rounded text-[11px] os-mono"
              >
                Stream: {pad.refreshBehavior === 'paused' ? 'Paused' : 'Live'}
              </button>

              {[3, 4, 6, 8, 12].map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() =>
                    updateActivePads((list) =>
                      list.map((p) => (p.id === pad.id ? { ...p, colSpan: w } : p))
                    )
                  }
                  className={`px-2 py-1 rounded text-[11px] os-mono border ${
                    pad.colSpan === w
                      ? 'bg-[var(--accent)] text-[var(--accent-contrast)] border-[var(--accent)]'
                      : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
                  }`}
                >
                  {w} cols
                </button>
              ))}
            </div>
          </div>
        </div>
      </aside>
    </div>
  );
};
