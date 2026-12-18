import React from 'react';
import type { NavSection, PadConfig } from '../../types';
import { useTelemetry } from '../../context/TelemetryContext';
import { Sparkline } from './Sparkline';

interface PadContentProps {
  pad: PadConfig;
  ignoreHiddenMetrics?: boolean;
  onNavigate?: (section: NavSection) => void;
  onModelChange?: (model: string) => void;
}

function formatDuration(sec?: number | null): string {
  if (sec == null) return 'Unavailable';
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export const PadContent: React.FC<PadContentProps> = ({
  pad,
  ignoreHiddenMetrics = false,
  onNavigate,
  onModelChange,
}) => {
  const { telemetry, recentLogs } = useTelemetry();
  const isVisible = (metricId: string) =>
    ignoreHiddenMetrics || !pad.hiddenMetrics.includes(metricId);

  if (!telemetry) {
    return (
      <div className="text-xs os-mono text-[var(--text-muted)] py-3">
        Connecting to telemetry stream...
      </div>
    );
  }

  const sys = telemetry.system;
  const sysHist = telemetry.system_history || [];
  const ai = telemetry.ai_engine;
  const mc = telemetry.minecraft;
  const auto = telemetry.automations;

  switch (pad.moduleId) {
    case 'system_cpu': {
      return (
        <div className="space-y-2.5 text-xs">
          {isVisible('total_percent') && (
            <div className="flex items-baseline justify-between">
              <span className="text-2xl font-medium os-mono text-[var(--text-primary)]">
                {sys.cpu_usage_percent}%
              </span>
              <span className="text-[11px] os-mono text-[var(--text-muted)]">
                {sys.cpu_cores_physical}C / {sys.cpu_cores_logical}T
              </span>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2 text-[11px] os-mono">
            {isVisible('frequency') && (
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">CLK</span>
                <span>{sys.cpu_freq_mhz ? `${sys.cpu_freq_mhz} MHz` : 'Unavailable'}</span>
              </div>
            )}
            {isVisible('temperature') && (
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">TEMP</span>
                <span>{sys.cpu_temperature_c != null ? `${sys.cpu_temperature_c}°C` : 'Unsupported'}</span>
              </div>
            )}
          </div>

          {isVisible('per_core') &&
            sys.per_core_cpu_percent &&
            sys.per_core_cpu_percent.length > 0 &&
            (pad.density !== 'compact' || ignoreHiddenMetrics) && (
              <div className="grid grid-cols-4 gap-1.5 pt-0.5">
                {sys.per_core_cpu_percent.map((val, idx) => (
                  <div key={idx} className="space-y-0.5">
                    <div className="flex justify-between text-[9px] os-mono text-[var(--text-muted)]">
                      <span>C{idx}</span>
                      <span>{val}%</span>
                    </div>
                    <div className="h-1 rounded-full bg-[var(--surface-inset)] overflow-hidden">
                      <div
                        className="h-full bg-[var(--text-primary)]"
                        style={{ width: `${Math.min(100, val)}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}

          {isVisible('sparkline') && (
            <Sparkline
              values={sysHist.map((p) => p.cpu)}
              maxValue={100}
              label="CPU History"
              unit="%"
            />
          )}
        </div>
      );
    }

    case 'system_memory': {
      return (
        <div className="space-y-2.5 text-xs">
          {isVisible('ram_summary') && (
            <div>
              <div className="flex items-baseline justify-between mb-1">
                <span className="text-xl font-medium os-mono text-[var(--text-primary)]">
                  {sys.ram_used_gb} / {sys.ram_total_gb} GB
                </span>
                <span className="text-[11px] os-mono text-[var(--text-secondary)]">
                  {sys.ram_usage_percent}% ({sys.ram_available_gb} GB free)
                </span>
              </div>
              <div className="h-1.5 rounded-full bg-[var(--surface-inset)] overflow-hidden">
                <div
                  className="h-full bg-[var(--text-primary)]"
                  style={{ width: `${Math.min(100, sys.ram_usage_percent)}%` }}
                />
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2 text-[11px] os-mono">
            {isVisible('baymax_rss') && (
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">BAYMAX</span>
                <span>{sys.backend_memory_mb} MB</span>
              </div>
            )}
            {isVisible('ollama_rss') && (
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">OLLAMA</span>
                <span>{sys.ollama_process_running ? `${sys.ollama_memory_mb} MB` : 'Idle/Off'}</span>
              </div>
            )}
          </div>

          {isVisible('sparkline') && (
            <Sparkline
              values={sysHist.map((p) => p.ram)}
              maxValue={100}
              label="RAM Utilization"
              unit="%"
            />
          )}
        </div>
      );
    }

    case 'system_io_gpu': {
      const gpu = sys.gpu;
      return (
        <div className="space-y-2 text-xs os-mono">
          {isVisible('gpu') && (
            <div className="px-2.5 py-1.5 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
              <div className="flex justify-between text-[10px] text-[var(--text-muted)] mb-0.5">
                <span>GPU</span>
                <span>{gpu?.available ? `${gpu.utilization_percent}%` : 'Unsupported'}</span>
              </div>
              <div className="text-[11px] text-[var(--text-primary)] truncate">
                {gpu?.name || 'Integrated Graphics'}
              </div>
              {gpu?.available && (
                <div className="text-[10px] text-[var(--text-secondary)]">
                  VRAM {gpu.vram_used_mb}/{gpu.vram_total_mb} MB · {gpu.temperature_c}°C
                </div>
              )}
            </div>
          )}

          {isVisible('disk_usage') && (
            <div className="px-2.5 py-1.5 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
              <span className="text-[var(--text-muted)]">DISK</span>
              <span>
                {sys.disk_used_gb}/{sys.disk_total_gb} GB ({sys.disk_free_gb} GB free)
              </span>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2 text-[11px]">
            {isVisible('disk_io') && (
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[9px] text-[var(--text-muted)]">DISK R/W</div>
                <div>
                  {sys.disk_read_kbps ?? 0} / {sys.disk_write_kbps ?? 0} KB/s
                </div>
              </div>
            )}
            {isVisible('network_io') && (
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[9px] text-[var(--text-muted)]">NET ↓/↑</div>
                <div>
                  {sys.net_download_kbps ?? 0} / {sys.net_upload_kbps ?? 0} KB/s
                </div>
              </div>
            )}
          </div>
        </div>
      );
    }

    case 'system_processes': {
      const procs = sys.top_processes || [];
      return (
        <div className="space-y-2 text-xs os-mono">
          {isVisible('uptime') && (
            <div className="flex justify-between text-[11px] text-[var(--text-secondary)] border-b border-[var(--border-subtle)] pb-1.5">
              <span>Host Uptime: {formatDuration(sys.host_uptime_seconds)}</span>
              <span>Baymax: {formatDuration(sys.uptime_seconds)}</span>
            </div>
          )}
          {isVisible('top_list') && (
            <div className="space-y-1 max-h-48 overflow-y-auto pr-1">
              {procs.length === 0 ? (
                <div className="text-[var(--text-muted)]">No process metrics available.</div>
              ) : (
                procs.map((p) => (
                  <div
                    key={p.pid}
                    className="flex items-center justify-between px-2 py-1 rounded bg-[var(--surface-inset)] text-[11px]"
                  >
                    <span className="truncate max-w-[170px] text-[var(--text-primary)]">
                      {p.name} <span className="text-[var(--text-muted)]">#{p.pid}</span>
                    </span>
                    <span className="text-[var(--text-secondary)]">
                      {p.memory_mb} MB · {p.cpu_percent}%
                    </span>
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      );
    }

    case 'ai_runtime': {
      const inf = ai.last_inference;
      return (
        <div className="space-y-2.5 text-xs">
          {isVisible('connection') && (
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span
                  className="w-2 h-2 rounded-full"
                  style={{
                    backgroundColor: ai.connected ? 'var(--status-ok)' : 'var(--status-err)',
                  }}
                />
                <span className="font-medium os-mono">
                  {ai.connected ? 'OLLAMA CONNECTED' : 'DISCONNECTED'}
                </span>
              </div>
              <span className="text-[11px] os-mono text-[var(--text-muted)]">
                {ai.latency_ms != null ? `${ai.latency_ms} ms` : 'Unavailable'}
              </span>
            </div>
          )}

          {isVisible('model_select') && (
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] os-mono text-[var(--text-muted)]">MODEL</span>
              {ai.models.length > 0 && onModelChange ? (
                <select
                  value={ai.selected_model}
                  onChange={(e) => onModelChange(e.target.value)}
                  className="os-input rounded px-2 py-1 text-[11px] os-mono max-w-[175px]"
                >
                  {ai.models.map((m) => (
                    <option key={m.name} value={m.name}>
                      {m.name}
                    </option>
                  ))}
                </select>
              ) : (
                <span className="text-[11px] os-mono">{ai.selected_model}</span>
              )}
            </div>
          )}

          {isVisible('speed_stats') && (
            <div className="grid grid-cols-3 gap-1.5 text-[11px] os-mono">
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[9px] text-[var(--text-muted)]">TTFT</div>
                <div>{inf?.ttft_ms != null ? `${inf.ttft_ms}ms` : '—'}</div>
              </div>
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[9px] text-[var(--text-muted)]">SPEED</div>
                <div>{inf?.tokens_per_second != null ? `${inf.tokens_per_second}/s` : '—'}</div>
              </div>
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)]">
                <div className="text-[9px] text-[var(--text-muted)]">TOTAL</div>
                <div>
                  {inf?.duration_ms != null ? `${(inf.duration_ms / 1000).toFixed(1)}s` : '—'}
                </div>
              </div>
            </div>
          )}

          {isVisible('active_runs') && (
            <div className="flex justify-between text-[11px] os-mono text-[var(--text-secondary)]">
              <span>Active Jobs: {ai.active_inferences}</span>
              <span>Loaded: {ai.running_models.length}</span>
            </div>
          )}
        </div>
      );
    }

    case 'ai_latency_history': {
      const hist = ai.history || [];
      return (
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {isVisible('ttft_graph') && (
              <Sparkline
                values={hist.map((h) => h.ttft_ms)}
                label="TTFT Latency"
                unit=" ms"
              />
            )}
            {isVisible('tok_graph') && (
              <Sparkline
                values={hist.map((h) => h.tokens_per_second)}
                label="Generation Speed"
                unit=" tok/s"
              />
            )}
          </div>
          {isVisible('recent_runs') && (
            <div className="space-y-1 max-h-36 overflow-y-auto">
              {hist.length === 0 ? (
                <div className="text-[11px] os-mono text-[var(--text-muted)]">
                  No recorded AI completions yet.
                </div>
              ) : (
                hist
                  .slice(-6)
                  .reverse()
                  .map((h, i) => (
                    <div
                      key={i}
                      className="flex justify-between px-2 py-1 rounded bg-[var(--surface-inset)] text-[11px] os-mono"
                    >
                      <span className="truncate">{h.model || 'model'}</span>
                      <span className="text-[var(--text-secondary)]">
                        {h.ttft_ms ?? '—'}ms · {h.tokens_per_second ?? '—'} tok/s · {h.status}
                      </span>
                    </div>
                  ))
              )}
            </div>
          )}
        </div>
      );
    }

    case 'minecraft_health': {
      if (!mc || !mc.configured) {
        return (
          <div className="text-xs space-y-2 py-1">
            <div className="os-mono text-[var(--text-muted)]">
              STATUS: NOT CONFIGURED
            </div>
            {onNavigate && (
              <button
                type="button"
                onClick={() => onNavigate('minecraft')}
                className="os-btn px-2.5 py-1 rounded text-[11px]"
              >
                Configure Minecraft Server
              </button>
            )}
          </div>
        );
      }

      return (
        <div className="space-y-2.5 text-xs os-mono">
          {isVisible('status') && (
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span
                  className="w-2 h-2 rounded-full"
                  style={{
                    backgroundColor: mc.online ? 'var(--status-ok)' : 'var(--status-err)',
                  }}
                />
                <span className="font-medium text-[var(--text-primary)] uppercase">
                  {mc.status.replace(/_/g, ' ')}
                </span>
              </div>
              <span className="text-[11px] text-[var(--text-muted)]">
                {mc.version || mc.loader} {mc.latency_ms != null ? `· ${mc.latency_ms}ms` : ''}
              </span>
            </div>
          )}

          {isVisible('tps_mspt') && (
            <div className="grid grid-cols-2 gap-1.5 text-[11px]">
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">TPS</span>
                <span>{mc.tps != null ? mc.tps : 'Unavail.'}</span>
              </div>
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">MSPT</span>
                <span>{mc.mspt != null ? `${mc.mspt}ms` : 'Unavail.'}</span>
              </div>
            </div>
          )}

          {isVisible('jvm_ram') && (
            <div className="grid grid-cols-2 gap-1.5 text-[11px]">
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">CPU</span>
                <span>{mc.process?.cpu_percent != null ? `${mc.process.cpu_percent}%` : '—'}</span>
              </div>
              <div className="px-2 py-1 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] flex justify-between">
                <span className="text-[var(--text-muted)]">RAM</span>
                <span>
                  {mc.process?.ram_mb != null
                    ? `${(mc.process.ram_mb / 1024).toFixed(1)}G${
                        mc.jvm?.xmx_mb ? `/${(mc.jvm.xmx_mb / 1024).toFixed(0)}G` : ''
                      }`
                    : 'Offline'}
                </span>
              </div>
            </div>
          )}

          {isVisible('storage') && mc.storage && (
            <div className="flex justify-between text-[11px] text-[var(--text-secondary)]">
              <span>World: {mc.storage.world_mb != null ? `${(mc.storage.world_mb / 1024).toFixed(2)} GB` : '—'}</span>
              <span>Backups: {mc.storage.backups_mb != null ? `${(mc.storage.backups_mb / 1024).toFixed(2)} GB` : '—'}</span>
            </div>
          )}

          {isVisible('overload') && mc.overload && mc.overload.warning_count > 0 && (
            <div
              className="px-2 py-1 rounded border text-[10px] truncate"
              style={{
                borderColor: 'var(--status-warn)',
                color: 'var(--status-warn)',
              }}
              title={mc.overload.latest?.message}
            >
              Lag warnings: {mc.overload.warning_count} ({mc.overload.latest?.behind_ticks} ticks behind)
            </div>
          )}
        </div>
      );
    }

    case 'minecraft_players': {
      const pl = mc?.players;
      const activeNames =
        pl?.sample && pl.sample.length > 0
          ? pl.sample
          : (pl?.sessions || []).map((s) => s.name);
      return (
        <div className="space-y-2 text-xs os-mono">
          {isVisible('counts') && (
            <div className="flex items-baseline justify-between">
              <span className="text-xl font-medium text-[var(--text-primary)]">
                {pl?.online ?? 0} / {pl?.max ?? '?'}
              </span>
              <span className="text-[11px] text-[var(--text-muted)]">
                Peak: {pl?.peak ?? 0}
              </span>
            </div>
          )}
          {isVisible('online_list') && (
            <div className="flex flex-wrap gap-1.5">
              {activeNames.length === 0 ? (
                <span className="text-[11px] text-[var(--text-muted)]">No players online</span>
              ) : (
                activeNames.map((name) => (
                  <span
                    key={name}
                    className="px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[11px]"
                  >
                    {name}
                  </span>
                ))
              )}
            </div>
          )}
          {isVisible('recent_events') && pl?.recent_events && pl.recent_events.length > 0 && (
            <div className="space-y-1 max-h-24 overflow-y-auto pt-1 border-t border-[var(--border-subtle)]">
              {pl.recent_events
                .slice(-4)
                .reverse()
                .map((ev, i) => (
                  <div key={i} className="text-[10px] text-[var(--text-secondary)] truncate">
                    [{ev.event.toUpperCase()}] {ev.detail}
                  </div>
                ))}
            </div>
          )}
        </div>
      );
    }

    case 'minecraft_console_mini': {
      const logs = mc?.logs || [];
      return (
        <div className="space-y-2 text-xs os-mono">
          {isVisible('warnings_only') && (
            <div className="flex justify-between text-[10px] text-[var(--text-muted)]">
              <span>Source: latest.log ({logs.length} buffered)</span>
              {mc?.overload && <span>Overloads: {mc.overload.warning_count}</span>}
            </div>
          )}
          {isVisible('tail') && (
            <div className="max-h-44 overflow-y-auto space-y-1 bg-[var(--surface-code)] border border-[var(--border-subtle)] rounded p-2 text-[11px]">
              {logs.length === 0 ? (
                <div className="text-[var(--text-muted)]">No Minecraft log lines available.</div>
              ) : (
                logs.slice(-14).map((line, idx) => (
                  <div
                    key={idx}
                    className="leading-snug break-all"
                    style={{
                      color:
                        line.severity === 'ERROR'
                          ? 'var(--status-err)'
                          : line.severity === 'WARN'
                          ? 'var(--status-warn)'
                          : 'var(--text-secondary)',
                    }}
                  >
                    <span className="text-[var(--text-muted)] mr-1.5">{line.timestamp}</span>
                    <span>[{line.severity}]</span> {line.message}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      );
    }

    case 'automations_summary': {
      return (
        <div className="space-y-2 text-xs os-mono">
          {isVisible('counts') && (
            <div className="flex items-center justify-between">
              <span className="text-[var(--text-primary)] font-medium">
                {auto.paused ? 'PAUSED' : `${auto.enabled_count} ACTIVE`} · {auto.running_count} RUNNING
              </span>
              <span className="text-[11px] text-[var(--text-muted)]">
                Pending: {auto.pending_approval_count ?? 0}
              </span>
            </div>
          )}
          {isVisible('last_run') && (
            <div className="px-2 py-1.5 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[11px] truncate">
              Last: {auto.last_successful_execution ? auto.last_successful_execution.task_name : 'None yet'}
            </div>
          )}
          {isVisible('upcoming') && (
            <div className="space-y-1">
              {auto.upcoming_tasks.slice(0, 3).map((t) => (
                <div key={t.id} className="flex justify-between text-[11px] text-[var(--text-secondary)]">
                  <span className="truncate">{t.name}</span>
                  <span className="text-[var(--text-muted)] shrink-0">
                    {t.next_run_at
                      ? new Date(t.next_run_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
                      : 'Active'}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      );
    }

    case 'integrations_canvas': {
      const integ = telemetry.integrations_summary;
      return (
        <div className="space-y-2 text-xs os-mono">
          {isVisible('connected') && (
            <div className="flex justify-between">
              <span className="text-[var(--text-primary)] font-medium">
                {integ?.connected_count ?? 0} Connected
              </span>
              <span className="text-[11px] text-[var(--text-muted)]">
                {integ?.last_sync_at ? 'Synced' : 'No sync yet'}
              </span>
            </div>
          )}
          {isVisible('canvas_deadline') && (
            <div className="px-2 py-1.5 rounded bg-[var(--surface-inset)] border border-[var(--border-subtle)] text-[11px]">
              <div className="text-[9px] text-[var(--text-muted)]">CANVAS NEXT DEADLINE</div>
              <div className="truncate text-[var(--text-primary)]">
                {integ?.next_canvas_deadline
                  ? `${integ.next_canvas_deadline.title} (${new Date(
                      integ.next_canvas_deadline.due_at
                    ).toLocaleDateString()})`
                  : 'Disconnected / None'}
              </div>
            </div>
          )}
          {isVisible('approvals') && (
            <div className="text-[11px] text-[var(--text-secondary)]">
              Pending Tool Approvals: {telemetry.tools?.pending_approvals ?? 0}
            </div>
          )}
        </div>
      );
    }

    case 'notifications_summary': {
      const notifs = telemetry.ui.recent_notifications || [];
      return (
        <div className="space-y-2 text-xs">
          {isVisible('unread') && (
            <div className="flex justify-between os-mono">
              <span className="font-medium text-[var(--text-primary)]">
                Unread: {telemetry.ui.notifications_unread ?? 0}
              </span>
              <span className="text-[11px] text-[var(--text-muted)]">
                {telemetry.ui.quiet_hours_active ? 'Quiet Hours' : 'Active'}
              </span>
            </div>
          )}
          {isVisible('activity') && (
            <div className="space-y-1 max-h-28 overflow-y-auto">
              {notifs.length > 0 ? (
                notifs.slice(0, 3).map((n) => (
                  <div
                    key={n.id}
                    className="px-2 py-1 rounded bg-[var(--surface-inset)] text-[11px] truncate"
                  >
                    {n.title}
                  </div>
                ))
              ) : (
                (telemetry.ui.recent_activity || []).slice(0, 3).map((a) => (
                  <div
                    key={a.id}
                    className="px-2 py-1 rounded bg-[var(--surface-inset)] text-[11px] truncate text-[var(--text-secondary)]"
                  >
                    {a.title}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      );
    }

    case 'unified_logs_mini': {
      return (
        <div className="space-y-1.5 text-[11px] os-mono max-h-48 overflow-y-auto bg-[var(--surface-code)] border border-[var(--border-subtle)] rounded p-2">
          {recentLogs.length === 0 ? (
            <div className="text-[var(--text-muted)]">No unified log entries yet.</div>
          ) : (
            recentLogs.slice(-14).map((entry, idx) => (
              <div key={entry.id || idx} className="leading-snug break-all">
                <span className="text-[var(--text-muted)] mr-1.5">[{entry.source}]</span>
                <span
                  style={{
                    color:
                      entry.severity === 'ERROR'
                        ? 'var(--status-err)'
                        : entry.severity === 'WARN'
                        ? 'var(--status-warn)'
                        : 'var(--text-primary)',
                  }}
                >
                  {entry.message}
                </span>
              </div>
            ))
          )}
        </div>
      );
    }

    default:
      return <div className="text-xs text-[var(--text-muted)]">Unknown module: {pad.moduleId}</div>;
  }
};
