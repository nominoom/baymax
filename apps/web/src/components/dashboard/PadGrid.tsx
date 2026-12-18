import React, { useState } from 'react';
import { Pencil, Plus, RotateCcw } from 'lucide-react';
import { MONITORING_MODULES, PRESET_LABELS } from '../../lib/modules';
import { useTelemetry } from '../../context/TelemetryContext';
import type { NavSection, PadConfig, WorkspacePresetId } from '../../types';
import { PadCard } from './PadCard';

interface PadGridProps {
  onNavigate: (section: NavSection) => void;
  onModelChange: (model: string) => void;
}

const PRESET_ORDER: WorkspacePresetId[] = [
  'overview',
  'ai_monitoring',
  'system_monitoring',
  'minecraft_server',
  'automations',
  'custom',
];

const INTERVAL_OPTIONS = [
  { label: '2s', ms: 2000 },
  { label: '3s', ms: 3000 },
  { label: '5s', ms: 5000 },
  { label: '10s', ms: 10000 },
];

export const PadGrid: React.FC<PadGridProps> = ({ onNavigate, onModelChange }) => {
  const {
    workspace,
    editMode,
    setEditMode,
    selectPreset,
    updateActivePads,
    resetPreset,
    setRefreshIntervalMs,
    setDetailPadId,
  } = useTelemetry();

  const [draggedId, setDraggedId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);
  const [addMenuOpen, setAddMenuOpen] = useState(false);

  const activePads = workspace.presets[workspace.activePreset] || [];

  const handleDropOn = (targetId: string) => {
    if (!draggedId || draggedId === targetId) {
      setDraggedId(null);
      setDragOverId(null);
      return;
    }
    updateActivePads((pads) => {
      const fromIdx = pads.findIndex((p) => p.id === draggedId);
      const toIdx = pads.findIndex((p) => p.id === targetId);
      if (fromIdx < 0 || toIdx < 0) return pads;
      const copy = [...pads];
      const [moved] = copy.splice(fromIdx, 1);
      copy.splice(toIdx, 0, moved);
      return copy;
    });
    setDraggedId(null);
    setDragOverId(null);
  };

  const handleAddPad = (moduleId: string) => {
    const mod = MONITORING_MODULES[moduleId];
    if (!mod) return;
    const newPad: PadConfig = {
      id: `pad-${Date.now().toString(36)}`,
      moduleId: mod.id,
      colSpan: mod.defaultColSpan,
      rowSpan: mod.defaultRowSpan,
      density: 'standard',
      collapsed: false,
      hiddenMetrics: [],
      refreshBehavior: 'stream',
    };
    updateActivePads((pads) => [...pads, newPad]);
    setAddMenuOpen(false);
  };

  return (
    <div className="w-full space-y-3">
      {/* Level 2 Toolbar: Presets, Refresh Interval, Edit Mode */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-1 border-b border-[var(--border-subtle)]">
        <div className="flex flex-wrap items-center gap-1">
          <span className="os-label mr-2">Presets</span>
          {PRESET_ORDER.map((pid) => {
            const active = workspace.activePreset === pid;
            return (
              <button
                key={pid}
                type="button"
                onClick={() => selectPreset(pid)}
                className={`px-2.5 py-1 rounded text-[11px] font-medium transition-colors ${
                  active
                    ? 'bg-[var(--accent)] text-[var(--accent-contrast)]'
                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-panel)]'
                }`}
              >
                {PRESET_LABELS[pid]}
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* Configurable Refresh Rate */}
          <div className="flex items-center gap-1 border border-[var(--border-subtle)] rounded px-1.5 py-0.5 bg-[var(--surface-panel)]">
            <span className="text-[10px] os-mono text-[var(--text-muted)]">RATE</span>
            {INTERVAL_OPTIONS.map((opt) => (
              <button
                key={opt.ms}
                type="button"
                onClick={() => setRefreshIntervalMs(opt.ms)}
                className={`px-1.5 py-0.5 rounded text-[10px] os-mono ${
                  workspace.refreshIntervalMs === opt.ms
                    ? 'bg-[var(--accent)] text-[var(--accent-contrast)]'
                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="relative">
            <button
              type="button"
              onClick={() => setAddMenuOpen((prev) => !prev)}
              className="os-btn px-2.5 py-1 rounded text-[11px] flex items-center gap-1"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Add Pad</span>
            </button>

            {addMenuOpen && (
              <div className="absolute right-0 mt-1.5 w-64 rounded-md border border-[var(--border-strong)] bg-[var(--bg-primary)] shadow-lg z-30 p-1.5 max-h-80 overflow-y-auto">
                <div className="os-label px-2 py-1">Monitoring Modules</div>
                {Object.values(MONITORING_MODULES).map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => handleAddPad(m.id)}
                    className="w-full text-left px-2 py-1.5 rounded hover:bg-[var(--surface-panel-hover)] text-xs space-y-0.5"
                  >
                    <div className="font-medium text-[var(--text-primary)]">{m.name}</div>
                    <div className="text-[10px] text-[var(--text-muted)] truncate">
                      {m.description}
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={() => setEditMode(!editMode)}
            className={`px-2.5 py-1 rounded text-[11px] font-medium border flex items-center gap-1 transition-colors ${
              editMode
                ? 'bg-[var(--accent)] text-[var(--accent-contrast)] border-[var(--accent)]'
                : 'os-btn'
            }`}
          >
            <Pencil className="w-3 h-3" />
            <span>{editMode ? 'Done Editing' : 'Edit Pads'}</span>
          </button>

          {editMode && (
            <button
              type="button"
              onClick={() => resetPreset()}
              className="os-btn px-2 py-1 rounded text-[11px] flex items-center gap-1 text-[var(--text-secondary)]"
              title="Restore default pads for this preset"
            >
              <RotateCcw className="w-3 h-3" />
              <span>Reset</span>
            </button>
          )}
        </div>
      </div>

      {/* Dynamic 12-Column Responsive Pad Grid */}
      {activePads.length === 0 ? (
        <div className="os-panel rounded-md p-8 text-center text-xs text-[var(--text-muted)]">
          No Pads in this preset. Click <strong>Add Pad</strong> above to configure modules.
        </div>
      ) : (
        <div className="grid grid-cols-12 gap-3 auto-rows-min">
          {activePads.map((pad) => (
            <PadCard
              key={pad.id}
              pad={pad}
              editMode={editMode}
              isDragOver={dragOverId === pad.id}
              onDragStart={() => setDraggedId(pad.id)}
              onDragOver={(e) => {
                e.preventDefault();
                if (dragOverId !== pad.id) setDragOverId(pad.id);
              }}
              onDrop={() => handleDropOn(pad.id)}
              onUpdate={(patch) =>
                updateActivePads((list) =>
                  list.map((item) => (item.id === pad.id ? { ...item, ...patch } : item))
                )
              }
              onDuplicate={() =>
                updateActivePads((list) => [
                  ...list,
                  { ...pad, id: `pad-${Date.now().toString(36)}` },
                ])
              }
              onRemove={() =>
                updateActivePads((list) => list.filter((item) => item.id !== pad.id))
              }
              onOpenDetail={() => setDetailPadId(pad.id)}
              onNavigate={onNavigate}
              onModelChange={onModelChange}
            />
          ))}
        </div>
      )}
    </div>
  );
};
