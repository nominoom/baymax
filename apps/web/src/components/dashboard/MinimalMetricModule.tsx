import React, { useState } from 'react';
import { GripVertical, SlidersHorizontal, X } from 'lucide-react';
import { MONITORING_MODULES } from '../../lib/modules';
import { useTelemetry } from '../../context/TelemetryContext';
import type { GraphTimeWindow, HomeMetricModuleConfig, NavSection } from '../../types';
import type { BottomWorkspaceTab } from '../home/BottomWorkspace';
import { MinimalLineGraph } from './MinimalLineGraph';

interface MinimalMetricModuleProps {
  item: HomeMetricModuleConfig;
  editMode: boolean;
  onDragStart: () => void;
  onDrop: () => void;
  onUpdate: (patch: Partial<HomeMetricModuleConfig>) => void;
  onRemove: () => void;
  onExpandBottom: (tab: BottomWorkspaceTab) => void;
  onNavigate: (section: NavSection) => void;
  onModelChange: (model: string) => void;
}

const TIME_WINDOWS: GraphTimeWindow[] = ['1m', '5m', '15m', '1h'];

export const MinimalMetricModule: React.FC<MinimalMetricModuleProps> = ({
  item,
  editMode,
  onDragStart,
  onDrop,
  onUpdate,
  onRemove,
  onExpandBottom,
  onNavigate,
  onModelChange,
}) => {
  const { telemetry } = useTelemetry();
  const [cfgOpen, setCfgOpen] = useState(false);

  const mod = MONITORING_MODULES[item.moduleId];
  const isVisible = (mId: string) => !item.hiddenMetrics.includes(mId);

  const toggleMetric = (mId: string) => {
    const next = item.hiddenMetrics.includes(mId)
      ? item.hiddenMetrics.filter((x) => x !== mId)
      : [...item.hiddenMetrics, mId];
    onUpdate({ hiddenMetrics: next });
  };

  const renderBody = () => {
    if (!telemetry) {
      return <div className="text-[11px] os-mono text-[var(--text-muted)]">connecting...</div>;
    }

    const sys = telemetry.system;
    const sysHist = telemetry.system_history || [];
    const ai = telemetry.ai_engine;
    const mc = telemetry.minecraft;
    const auto = telemetry.automations;
    const integ = telemetry.integrations_summary;

    switch (item.moduleId) {
      case 'system_cpu':
        return (
          <div className="space-y-1">
            <div className="flex items-baseline justify-between">
              <span className="os-label">CPU</span>
              <span className="text-sm font-medium os-mono text-[var(--text-primary)]">
                {sys.cpu_usage_percent}%
              </span>
            </div>
            {(isVisible('frequency') || isVisible('temperature')) && (
              <div className="flex justify-between text-[10px] os-mono text-[var(--text-muted)]">
                {isVisible('frequency') && (
                  <span>{sys.cpu_freq_mhz ? `${sys.cpu_freq_mhz} MHz` : 'clk —'}</span>
                )}
                {isVisible('temperature') && (
                  <span>{sys.cpu_temperature_c != null ? `${sys.cpu_temperature_c}°C` : 'temp unavail.'}</span>
                )}
              </div>
            )}
            {item.showGraph && (
              <MinimalLineGraph
                points={sysHist.map((p) => ({ ts: p.ts, value: p.cpu }))}
                timeWindow={item.timeWindow}
                maxValue={100}
                unit="%"
                height={26}
                onExpandClick={() => onExpandBottom('graphs')}
              />
            )}
          </div>
        );

      case 'system_gpu': {
        const gpu = sys.gpu;
        return (
          <div className="space-y-1">
            <div className="flex items-baseline justify-between">
              <span className="os-label">GPU</span>
              <span className="text-sm font-medium os-mono text-[var(--text-primary)]">
                {gpu?.available && gpu.utilization_percent != null
                  ? `${gpu.utilization_percent}%`
                  : 'Unsupported'}
              </span>
            </div>
            <div className="flex justify-between text-[10px] os-mono text-[var(--text-muted)] truncate gap-2">
              <span className="truncate">{gpu?.name || 'Integrated GPU'}</span>
              {gpu?.available && gpu.vram_used_mb != null && (
                <span className="shrink-0">
                  {gpu.vram_used_mb}/{gpu.vram_total_mb}M · {gpu.temperature_c ?? '—'}°C
                </span>
              )}
            </div>
            {item.showGraph && gpu?.available && (
              <MinimalLineGraph
                points={sysHist.map((p) => ({ ts: p.ts, value: p.gpu }))}
                timeWindow={item.timeWindow}
                maxValue={100}
                unit="%"
                height={24}
                onExpandClick={() => onExpandBottom('graphs')}
              />
            )}
          </div>
        );
      }

      case 'system_memory':
        return (
          <div className="space-y-1">
            <div className="flex items-baseline justify-between">
              <span className="os-label">RAM</span>
              <span className="text-sm font-medium os-mono text-[var(--text-primary)]">
                {sys.ram_used_gb} / {sys.ram_total_gb} GB
              </span>
            </div>
            <div className="flex justify-between text-[10px] os-mono text-[var(--text-muted)]">
              <span>{sys.ram_usage_percent}% used</span>
              <span>{sys.ram_available_gb} GB free</span>
            </div>
            {item.showGraph && (
              <MinimalLineGraph
                points={sysHist.map((p) => ({ ts: p.ts, value: p.ram }))}
                timeWindow={item.timeWindow}
                maxValue={100}
                unit="%"
                height={26}
                onExpandClick={() => onExpandBottom('graphs')}
              />
            )}
          </div>
        );

      case 'system_storage_net':
        return (
          <div className="space-y-1.5 text-[11px] os-mono">
            <div className="flex items-baseline justify-between">
              <span className="os-label">Disk / Net / Baymax</span>
              <span className="text-[var(--text-secondary)]">
                {sys.disk_usage_percent}% disk
              </span>
            </div>
            {isVisible('network') && (
              <div className="flex justify-between text-[10px] text-[var(--text-secondary)]">
                <span>↓ {sys.net_download_kbps ?? 0} KB/s</span>
                <span>↑ {sys.net_upload_kbps ?? 0} KB/s</span>
              </div>
            )}
            {isVisible('baymax_proc') && (
              <div className="flex justify-between text-[10px] text-[var(--text-muted)]">
                <span>Baymax {sys.backend_memory_mb} MB</span>
                <span>Ollama {sys.ollama_memory_mb} MB</span>
              </div>
            )}
            {item.showGraph && (
              <MinimalLineGraph
                points={sysHist.map((p) => ({
                  ts: p.ts,
                  value: (p.net_down || 0) + (p.net_up || 0),
                }))}
                timeWindow={item.timeWindow}
                unit=" KB/s"
                height={22}
                onExpandClick={() => onExpandBottom('graphs')}
              />
            )}
          </div>
        );

      case 'minecraft_health': {
        const mcHist = mc?.history || [];
        const uptimeSec = mc?.process?.uptime_seconds;
        const uptimeText =
          uptimeSec != null
            ? `${Math.floor(uptimeSec / 3600)}h ${Math.floor((uptimeSec % 3600) / 60)}m`
            : '—';
        return (
          <div className="space-y-1.5 pt-2 border-t border-[var(--border-subtle)]">
            <div className="flex items-center justify-between">
              <button
                type="button"
                onClick={() => onExpandBottom('mc_console')}
                className="os-label hover:text-[var(--text-primary)] flex items-center gap-1.5"
                title="Open Minecraft Console"
              >
                <span
                  className="w-1.5 h-1.5 rounded-full"
                  style={{
                    backgroundColor: mc?.online ? 'var(--status-ok)' : 'var(--text-muted)',
                  }}
                />
                <span>Minecraft</span>
              </button>
              <span className="text-[11px] os-mono text-[var(--text-primary)]">
                {!mc?.configured
                  ? 'Not Configured'
                  : mc.online
                  ? `ONLINE · ${mc.version || 'MC'}`
                  : 'OFFLINE'}
              </span>
            </div>

            {mc?.configured && (
              <>
                <div className="grid grid-cols-2 gap-x-3 gap-y-0.5 text-[10px] os-mono text-[var(--text-secondary)]">
                  <span>
                    TPS: {mc.tps != null ? mc.tps : 'Unavail.'}
                  </span>
                  <span className="text-right">
                    MSPT: {mc.mspt != null ? `${mc.mspt}ms` : 'Unavail.'}
                  </span>
                  <span>
                    JVM:{' '}
                    {mc.process?.ram_mb != null
                      ? `${(mc.process.ram_mb / 1024).toFixed(1)}G`
                      : '—'}
                  </span>
                  <span className="text-right">Up: {uptimeText}</span>
                </div>
                {item.showGraph && mcHist.length >= 2 && (
                  <MinimalLineGraph
                    points={mcHist.map((h) => ({ ts: h.ts, value: h.ram_mb }))}
                    timeWindow={item.timeWindow}
                    unit=" MB"
                    height={22}
                    onExpandClick={() => onExpandBottom('mc_console')}
                  />
                )}
              </>
            )}
          </div>
        );
      }

      case 'minecraft_players': {
        const pl = mc?.players;
        const names =
          pl?.sample && pl.sample.length > 0
            ? pl.sample
            : (pl?.sessions || []).map((s) => s.name);
        return (
          <div className="space-y-1 text-[10px] os-mono">
            <div className="flex justify-between text-[var(--text-secondary)]">
              <span>Players</span>
              <span>
                {pl?.online ?? 0}/{pl?.max ?? '?'} (peak {pl?.peak ?? 0})
              </span>
            </div>
            {names.length > 0 && (
              <div className="text-[var(--text-primary)] truncate">
                {names.join(', ')}
              </div>
            )}
          </div>
        );
      }

      case 'academic_overview': {
        const assigns = integ?.upcoming_assignments || [];
        const events = integ?.upcoming_events || [];
        const canvasOff = integ?.canvas_status !== 'connected';
        const calOff = integ?.calendar_status !== 'connected';

        return (
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="os-label">Classes & Deadlines</span>
              <button
                type="button"
                onClick={() => onExpandBottom('academic')}
                className="text-[10px] os-mono text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              >
                Expand
              </button>
            </div>

            {calOff && canvasOff ? (
              <div className="text-[11px] text-[var(--text-muted)] space-y-1">
                <div>Canvas & Calendar disconnected.</div>
                <button
                  type="button"
                  onClick={() => onNavigate('integrations')}
                  className="text-[10px] os-mono underline text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                >
                  Connect in Integrations
                </button>
              </div>
            ) : (
              <div className="space-y-2 text-[11px]">
                {events.length > 0 && (
                  <div className="space-y-1">
                    {events.slice(0, 3).map((ev) => (
                      <div key={ev.id} className="flex justify-between gap-2">
                        <span className="truncate text-[var(--text-primary)]">{ev.summary}</span>
                        <span className="os-mono text-[10px] text-[var(--text-muted)] shrink-0">
                          {ev.start
                            ? new Date(ev.start).toLocaleTimeString([], {
                                hour: '2-digit',
                                minute: '2-digit',
                              })
                            : 'Today'}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {assigns.length > 0 ? (
                  <div className="space-y-1 pt-1 border-t border-[var(--border-subtle)]">
                    {assigns.slice(0, 3).map((a, idx) => (
                      <div key={a.id || idx} className="flex justify-between gap-2">
                        <span className="truncate text-[var(--text-secondary)]">{a.title}</span>
                        <span className="os-mono text-[10px] text-[var(--text-muted)] shrink-0">
                          {new Date(a.due_at).toLocaleDateString([], {
                            month: 'short',
                            day: 'numeric',
                          })}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  !canvasOff && (
                    <div className="text-[10px] os-mono text-[var(--text-muted)]">
                      No upcoming Canvas deadlines
                    </div>
                  )
                )}
              </div>
            )}
          </div>
        );
      }

      case 'ai_runtime': {
        const inf = ai.last_inference;
        const oai = telemetry.openai;
        const budget = oai?.budget;
        const sel = (ai.selected_model || '').toLowerCase();
        const isOpenAI = /^(gpt-|chatgpt-|o1|o3|o4)/.test(sel);
        const openaiModels = oai?.models || [
          'gpt-5.4-mini',
          'gpt-5.4-nano',
          'gpt-5.4',
          'gpt-5.5',
          'gpt-4.1-mini',
          'gpt-4.1',
          'gpt-4o-mini',
          'gpt-4o',
        ];
        const modelOptions = Array.from(
          new Set(
            [...openaiModels, ai.selected_model, ...ai.models.map((m) => m.name)].filter(
              (m) => Boolean(m) && !m.toLowerCase().startsWith('claude-')
            )
          )
        );
        const statusText = isOpenAI
          ? !oai?.api_key_configured
            ? 'OpenAI Key'
            : oai.connected
              ? `${oai.latency_ms ?? '—'}ms`
              : 'Disconnected'
          : ai.connected
            ? `${ai.latency_ms ?? '—'}ms`
            : 'Offline';
        return (
          <div className="space-y-1 pt-2 border-t border-[var(--border-subtle)]">
            <div className="flex items-center justify-between">
              <span className="os-label">AI Runtime</span>
              <span className="text-[10px] os-mono text-[var(--text-secondary)]">
                {statusText}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <select
                value={ai.selected_model}
                onChange={(e) => onModelChange(e.target.value)}
                className="bg-transparent text-[11px] os-mono text-[var(--text-primary)] focus:outline-none truncate max-w-[155px]"
                aria-label="Select AI Model"
              >
                {modelOptions.map((mName) => (
                  <option key={mName} value={mName}>
                    {mName}
                  </option>
                ))}
              </select>
              <span className="text-[11px] os-mono text-[var(--text-primary)]">
                {isOpenAI && budget
                  ? `$${Number(budget.monthly_spent_usd ?? 0).toFixed(2)}/$${Number(budget.monthly_budget_usd ?? 10).toFixed(0)}`
                  : inf?.tokens_per_second != null
                    ? `${inf.tokens_per_second} tok/s`
                    : '—'}
              </span>
            </div>
            {isOpenAI && budget && (
              <div className="flex items-center justify-between text-[10px] os-mono text-[var(--text-muted)]">
                <span>
                  {budget.cutoff_reached
                    ? 'CUTOFF'
                    : budget.warning_reached
                      ? `WARN ${budget.percent_used}%`
                      : `${budget.percent_used}% used`}
                </span>
                <button
                  type="button"
                  onClick={() => onExpandBottom('agent')}
                  className="hover:text-[var(--text-primary)] underline"
                >
                  {telemetry.agent?.active_count
                    ? `${telemetry.agent.active_count} active`
                    : 'agent log'}
                </button>
              </div>
            )}
          </div>
        );
      }

      case 'ai_latency_history': {
        const hist = ai.history || [];
        const latest = hist[hist.length - 1];
        return (
          <div className="space-y-1">
            <div className="flex items-baseline justify-between">
              <span className="os-label">AI Latency / TTFT</span>
              <span className="text-xs os-mono text-[var(--text-primary)]">
                {latest?.ttft_ms != null ? `${latest.ttft_ms} ms` : '—'}
              </span>
            </div>
            {item.showGraph && (
              <MinimalLineGraph
                points={hist.map((h) => ({ ts: h.ts, value: h.ttft_ms }))}
                timeWindow={item.timeWindow}
                unit=" ms"
                height={24}
                onExpandClick={() => onExpandBottom('graphs')}
              />
            )}
          </div>
        );
      }

      case 'automations_summary':
        return (
          <div className="space-y-1 pt-2 border-t border-[var(--border-subtle)] text-[11px]">
            <div className="flex items-center justify-between">
              <span className="os-label">Automations</span>
              <span className="os-mono text-[10px] text-[var(--text-secondary)]">
                {auto.paused ? 'Paused' : `${auto.enabled_count} active`}
              </span>
            </div>
            {auto.upcoming_tasks.slice(0, 2).map((t) => (
              <div key={t.id} className="flex justify-between gap-2 text-[var(--text-secondary)]">
                <span className="truncate">{t.name}</span>
                <span className="os-mono text-[10px] text-[var(--text-muted)] shrink-0">
                  {t.next_run_at
                    ? new Date(t.next_run_at).toLocaleTimeString([], {
                        hour: '2-digit',
                        minute: '2-digit',
                      })
                    : 'Ready'}
                </span>
              </div>
            ))}
          </div>
        );

      default:
        return (
          <div className="text-[11px] os-mono text-[var(--text-muted)]">
            {mod?.name || item.moduleId}
          </div>
        );
    }
  };

  return (
    <div
      draggable={editMode}
      onDragStart={onDragStart}
      onDragOver={(e) => {
        if (editMode) e.preventDefault();
      }}
      onDrop={onDrop}
      className={`group relative ${
        editMode
          ? 'p-2 rounded border border-dashed border-[var(--border-strong)] bg-[var(--surface-inset)]'
          : ''
      }`}
    >
      {editMode && (
        <div className="flex items-center justify-between gap-1 mb-1.5 text-[10px] os-mono text-[var(--text-muted)]">
          <span className="flex items-center gap-1 cursor-grab">
            <GripVertical className="w-3 h-3" />
            <span className="truncate">{mod?.name || item.moduleId}</span>
          </span>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => setCfgOpen((p) => !p)}
              className="p-0.5 hover:text-[var(--text-primary)]"
              title="Configure module metrics & graph"
            >
              <SlidersHorizontal className="w-3 h-3" />
            </button>
            <button
              type="button"
              onClick={onRemove}
              className="p-0.5 hover:text-[var(--status-err)]"
              title="Remove module"
            >
              <X className="w-3 h-3" />
            </button>
          </div>
        </div>
      )}

      {editMode && cfgOpen && (
        <div className="mb-2 pb-2 border-b border-[var(--border-subtle)] space-y-1.5 text-[10px] os-mono">
          <select
            value={item.moduleId}
            onChange={(e) => onUpdate({ moduleId: e.target.value, hiddenMetrics: [] })}
            className="w-full os-input rounded px-1.5 py-0.5"
          >
            {Object.values(MONITORING_MODULES).map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
              </option>
            ))}
          </select>

          <div className="flex items-center justify-between gap-1">
            <label className="flex items-center gap-1 cursor-pointer">
              <input
                type="checkbox"
                checked={item.showGraph}
                onChange={(e) => onUpdate({ showGraph: e.target.checked })}
              />
              <span>Graph</span>
            </label>
            <div className="flex gap-0.5">
              {TIME_WINDOWS.map((tw) => (
                <button
                  key={tw}
                  type="button"
                  onClick={() => onUpdate({ timeWindow: tw })}
                  className={`px-1 rounded ${
                    item.timeWindow === tw
                      ? 'bg-[var(--accent)] text-[var(--accent-contrast)]'
                      : 'text-[var(--text-muted)]'
                  }`}
                >
                  {tw}
                </button>
              ))}
            </div>
          </div>

          {mod && mod.metrics.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-0.5">
              {mod.metrics.map((m) => (
                <label key={m.id} className="flex items-center gap-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={!item.hiddenMetrics.includes(m.id)}
                    onChange={() => toggleMetric(m.id)}
                  />
                  <span>{m.label}</span>
                </label>
              ))}
            </div>
          )}
        </div>
      )}

      {renderBody()}
    </div>
  );
};
