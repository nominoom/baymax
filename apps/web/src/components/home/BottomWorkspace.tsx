import React, { useState } from 'react';
import { ChevronDown, ChevronRight, Download, Search, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useTelemetry } from '../../context/TelemetryContext';
import type { GraphTimeWindow, NavSection } from '../../types';
import { MinimalLineGraph } from '../dashboard/MinimalLineGraph';

export type BottomWorkspaceTab = 'mc_console' | 'graphs' | 'logs' | 'academic' | 'agent' | null;

interface BottomWorkspaceProps {
  activeTab: BottomWorkspaceTab;
  onSelectTab: (tab: BottomWorkspaceTab) => void;
  onNavigate: (section: NavSection) => void;
}

const WINDOWS: GraphTimeWindow[] = ['1m', '5m', '15m', '1h'];

export const BottomWorkspace: React.FC<BottomWorkspaceProps> = ({
  activeTab,
  onSelectTab,
  onNavigate,
}) => {
  const { telemetry, recentLogs, refreshTelemetry } = useTelemetry();
  const [logFilter, setLogFilter] = useState<'ALL' | 'INFO' | 'WARN' | 'ERROR'>('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [timeWindow, setTimeWindow] = useState<GraphTimeWindow>('5m');
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);

  if (!activeTab) {
    // Open negative space when closed — only a quiet minimalist hairline strip
    return (
      <div className="flex items-center justify-center gap-4 text-[10px] os-mono tracking-wider uppercase text-[var(--text-muted)] pt-1">
        <button
          type="button"
          onClick={() => onSelectTab('mc_console')}
          className="hover:text-[var(--text-primary)] transition-colors"
        >
          MC Console
        </button>
        <span>·</span>
        <button
          type="button"
          onClick={() => onSelectTab('graphs')}
          className="hover:text-[var(--text-primary)] transition-colors"
        >
          Expanded Graphs
        </button>
        <span>·</span>
        <button
          type="button"
          onClick={() => onSelectTab('logs')}
          className="hover:text-[var(--text-primary)] transition-colors"
        >
          Logs
        </button>
        <span>·</span>
        <button
          type="button"
          onClick={() => onSelectTab('academic')}
          className="hover:text-[var(--text-primary)] transition-colors"
        >
          Classes & Tasks
        </button>
        <span>·</span>
        <button
          type="button"
          onClick={() => onSelectTab('agent')}
          className="hover:text-[var(--text-primary)] transition-colors"
        >
          Agent Log
        </button>
      </div>
    );
  }

  const mcLogs = (telemetry?.minecraft?.logs || []).filter((l) => {
    if (logFilter !== 'ALL' && l.severity !== logFilter) return false;
    if (searchQuery.trim() && !`${l.timestamp} ${l.message}`.toLowerCase().includes(searchQuery.toLowerCase())) {
      return false;
    }
    return true;
  });

  const unifiedFiltered = recentLogs.filter((l) => {
    if (logFilter !== 'ALL' && l.severity !== logFilter) return false;
    if (searchQuery.trim() && !`${l.source} ${l.message}`.toLowerCase().includes(searchQuery.toLowerCase())) {
      return false;
    }
    return true;
  });

  const sysHist = telemetry?.system_history || [];
  const aiHist = telemetry?.ai_engine?.history || [];
  const integ = telemetry?.integrations_summary;

  return (
    <div className="w-full max-w-3xl mx-auto border-t border-[var(--border-subtle)] pt-3 space-y-2.5 text-xs">
      {/* Header tabs */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-3 text-[10px] os-mono uppercase tracking-wider">
          {([
            ['mc_console', 'MC Console'],
            ['graphs', 'Graphs'],
            ['logs', 'Unified Logs'],
            ['academic', 'Classes & Calendar'],
            ['agent', 'Agent Tasks'],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => onSelectTab(key)}
              className={`pb-0.5 transition-colors ${
                activeTab === key
                  ? 'text-[var(--text-primary)] border-b border-[var(--text-primary)] font-semibold'
                  : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2">
          {activeTab === 'mc_console' && (
            <button
              type="button"
              onClick={() => onNavigate('minecraft')}
              className="text-[10px] os-mono underline text-[var(--text-secondary)]"
            >
              Full MC Console
            </button>
          )}
          {activeTab === 'logs' && (
            <button
              type="button"
              onClick={() => onNavigate('console')}
              className="text-[10px] os-mono underline text-[var(--text-secondary)]"
            >
              Full Logs View
            </button>
          )}
          <button
            type="button"
            onClick={() => onSelectTab(null)}
            className="text-[var(--text-muted)] hover:text-[var(--text-primary)] p-0.5"
            aria-label="Close bottom workspace"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Tab Contents (purely borderless / hairline typography) */}
      {(activeTab === 'mc_console' || activeTab === 'logs') && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] os-mono">
            <div className="flex items-center gap-1.5 border-b border-[var(--border-subtle)] pb-0.5">
              <Search className="w-3 h-3 text-[var(--text-muted)]" />
              <input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search console..."
                className="bg-transparent text-[11px] focus:outline-none w-44"
              />
            </div>

            <div className="flex items-center gap-2">
              {(['ALL', 'INFO', 'WARN', 'ERROR'] as const).map((lvl) => (
                <button
                  key={lvl}
                  type="button"
                  onClick={() => setLogFilter(lvl)}
                  className={
                    logFilter === lvl
                      ? 'text-[var(--text-primary)] font-semibold underline'
                      : 'text-[var(--text-muted)]'
                  }
                >
                  {lvl}
                </button>
              ))}
              <button
                type="button"
                onClick={() => {
                  const rows = activeTab === 'mc_console' ? mcLogs : unifiedFiltered;
                  const blob = new Blob(
                    [rows.map((r) => `${r.timestamp} [${r.severity}] ${r.message}`).join('\n')],
                    { type: 'text/plain' }
                  );
                  const url = URL.createObjectURL(blob);
                  const a = document.createElement('a');
                  a.href = url;
                  a.download = `${activeTab}.log`;
                  a.click();
                  URL.revokeObjectURL(url);
                }}
                title="Export visible log"
                className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              >
                <Download className="w-3 h-3" />
              </button>
            </div>
          </div>

          <div className="max-h-40 overflow-y-auto os-mono text-[11px] space-y-1 pr-1">
            {(activeTab === 'mc_console' ? mcLogs : unifiedFiltered).length === 0 ? (
              <div className="text-[var(--text-muted)] py-2">No matching log entries.</div>
            ) : (
              (activeTab === 'mc_console' ? mcLogs : unifiedFiltered)
                .slice(-40)
                .map((entry, idx) => (
                  <div
                    key={idx}
                    className="leading-snug break-all"
                    style={{
                      color:
                        entry.severity === 'ERROR'
                          ? 'var(--status-err)'
                          : entry.severity === 'WARN'
                          ? 'var(--status-warn)'
                          : 'var(--text-secondary)',
                    }}
                  >
                    <span className="text-[var(--text-muted)] mr-2">{entry.timestamp}</span>
                    {activeTab === 'logs' && (
                      <span className="text-[var(--text-muted)] mr-1.5">[{entry.source}]</span>
                    )}
                    <span>{entry.message}</span>
                  </div>
                ))
            )}
          </div>
        </div>
      )}

      {activeTab === 'graphs' && (
        <div className="space-y-3">
          <div className="flex items-center justify-between text-[10px] os-mono text-[var(--text-muted)]">
            <span>TIME WINDOW</span>
            <div className="flex gap-2">
              {WINDOWS.map((tw) => (
                <button
                  key={tw}
                  type="button"
                  onClick={() => setTimeWindow(tw)}
                  className={
                    timeWindow === tw
                      ? 'text-[var(--text-primary)] font-semibold underline'
                      : 'hover:text-[var(--text-primary)]'
                  }
                >
                  {tw}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div>
              <div className="flex justify-between text-[10px] os-mono mb-1">
                <span className="os-label">CPU Load</span>
                <span>{telemetry?.system.cpu_usage_percent ?? '—'}%</span>
              </div>
              <MinimalLineGraph
                points={sysHist.map((p) => ({ ts: p.ts, value: p.cpu }))}
                timeWindow={timeWindow}
                maxValue={100}
                unit="%"
                height={56}
                expanded
              />
            </div>

            <div>
              <div className="flex justify-between text-[10px] os-mono mb-1">
                <span className="os-label">Memory</span>
                <span>{telemetry?.system.ram_usage_percent ?? '—'}%</span>
              </div>
              <MinimalLineGraph
                points={sysHist.map((p) => ({ ts: p.ts, value: p.ram }))}
                timeWindow={timeWindow}
                maxValue={100}
                unit="%"
                height={56}
                expanded
              />
            </div>

            <div>
              <div className="flex justify-between text-[10px] os-mono mb-1">
                <span className="os-label">AI TTFT</span>
                <span>
                  {telemetry?.ai_engine.last_inference?.ttft_ms != null
                    ? `${telemetry.ai_engine.last_inference.ttft_ms} ms`
                    : '—'}
                </span>
              </div>
              <MinimalLineGraph
                points={aiHist.map((h) => ({ ts: h.ts, value: h.ttft_ms }))}
                timeWindow={timeWindow}
                unit=" ms"
                height={56}
                expanded
              />
            </div>
          </div>
        </div>
      )}

      {activeTab === 'academic' && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-[11px] max-h-40 overflow-y-auto">
          <div className="space-y-1">
            <div className="os-label">Google Calendar Events</div>
            {integ?.calendar_status !== 'connected' ? (
              <div className="text-[var(--text-muted)]">
                Calendar disconnected.{' '}
                <button
                  type="button"
                  onClick={() => onNavigate('integrations')}
                  className="underline text-[var(--text-secondary)]"
                >
                  Connect
                </button>
              </div>
            ) : (integ.upcoming_events || []).length === 0 ? (
              <div className="text-[var(--text-muted)]">No upcoming events.</div>
            ) : (
              (integ.upcoming_events || []).map((ev) => (
                <div key={ev.id} className="flex justify-between gap-2">
                  <span className="truncate">{ev.summary}</span>
                  <span className="os-mono text-[10px] text-[var(--text-muted)] shrink-0">
                    {ev.start ? new Date(ev.start).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—'}
                  </span>
                </div>
              ))
            )}
          </div>

          <div className="space-y-1">
            <div className="os-label">Canvas Deadlines</div>
            {integ?.canvas_status !== 'connected' ? (
              <div className="text-[var(--text-muted)]">
                Canvas LMS disconnected.{' '}
                <button
                  type="button"
                  onClick={() => onNavigate('integrations')}
                  className="underline text-[var(--text-secondary)]"
                >
                  Connect
                </button>
              </div>
            ) : (integ.upcoming_assignments || []).length === 0 ? (
              <div className="text-[var(--text-muted)]">No upcoming deadlines cached.</div>
            ) : (
              (integ.upcoming_assignments || []).map((a, i) => (
                <div key={a.id || i} className="flex justify-between gap-2">
                  <span className="truncate">{a.course}: {a.title}</span>
                  <span className="os-mono text-[10px] text-[var(--text-muted)] shrink-0">
                    {new Date(a.due_at).toLocaleDateString()}
                  </span>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {activeTab === 'agent' && (
        <div className="space-y-2 max-h-48 overflow-y-auto">
          {(telemetry?.agent?.recent_tasks || []).length === 0 ? (
            <div className="text-[11px] text-[var(--text-muted)]">
              No ChatGPT agent tasks recorded yet.
            </div>
          ) : (
            (telemetry?.agent?.recent_tasks || []).map((t) => {
              const open = expandedTaskId === t.id;
              return (
                <div key={t.id} className="border-b border-[var(--border-subtle)] pb-1.5">
                  <div className="flex items-center justify-between gap-2 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setExpandedTaskId(open ? null : t.id)}
                      className="flex items-center gap-1.5 text-left truncate text-[var(--text-primary)]"
                    >
                      {open ? <ChevronDown className="w-3 h-3 shrink-0" /> : <ChevronRight className="w-3 h-3 shrink-0" />}
                      <span className="truncate font-medium">{t.goal}</span>
                    </button>
                    <div className="flex items-center gap-2 shrink-0 text-[10px] os-mono text-[var(--text-muted)]">
                      <span>{t.status}</span>
                      <span>${Number(t.total_cost_usd || 0).toFixed(4)}</span>
                      {(t.status === 'running' || t.status === 'awaiting_approval') && (
                        <button
                          type="button"
                          onClick={async () => {
                            await api.cancelAgentTask(t.id);
                            refreshTelemetry();
                          }}
                          className="underline text-red-500"
                        >
                          Cancel
                        </button>
                      )}
                    </div>
                  </div>
                  {open && (
                    <div className="pl-4 pt-1 space-y-1 text-[10px] os-mono text-[var(--text-secondary)]">
                      {(t.steps || []).length === 0 ? (
                        <div className="text-[var(--text-muted)]">No tool steps logged.</div>
                      ) : (
                        t.steps.map((s) => (
                          <div key={s.step} className="flex items-center justify-between gap-2">
                            <span className="truncate">
                              #{s.step} [{s.tier}] {s.tool_id} — {s.summary}
                            </span>
                            <span className="text-[var(--text-muted)] shrink-0">{s.status}</span>
                          </div>
                        ))
                      )}
                      {t.error_message && <div className="text-red-500">{t.error_message}</div>}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </div>
  );
};
