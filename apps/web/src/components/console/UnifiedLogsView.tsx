import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Copy,
  Download,
  Pause,
  Play,
  RefreshCw,
  Search,
  Terminal,
} from 'lucide-react';
import { api } from '../../lib/api';
import type { UnifiedLogEntry } from '../../types';

const SOURCES = [
  { id: 'baymax_backend', label: 'Baymax Backend' },
  { id: 'ai_runtime', label: 'AI Runtime' },
  { id: 'minecraft_console', label: 'Minecraft Console' },
  { id: 'automation_events', label: 'Automations' },
  { id: 'integration_errors', label: 'Integrations & Tools' },
  { id: 'system_monitoring', label: 'System Events' },
];

const SEVERITIES = ['all', 'INFO', 'WARN', 'ERROR', 'DEBUG'] as const;

const TIME_FILTERS = [
  { label: 'All Time', minutes: undefined },
  { label: 'Last 15m', minutes: 15 },
  { label: 'Last 1h', minutes: 60 },
  { label: 'Last 6h', minutes: 360 },
  { label: 'Last 24h', minutes: 1440 },
];

const ROW_HEIGHT = 28;

export const UnifiedLogsView: React.FC = () => {
  const [selectedSources, setSelectedSources] = useState<string[]>(SOURCES.map((s) => s.id));
  const [severity, setSeverity] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [sinceMinutes, setSinceMinutes] = useState<number | undefined>(undefined);
  const [includeMcHistory, setIncludeMcHistory] = useState(false);
  const [limit, setLimit] = useState(350);
  const [livePaused, setLivePaused] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [entries, setEntries] = useState<UnifiedLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [copiedNotice, setCopiedNotice] = useState(false);

  // Simple lightweight virtualized viewport state
  const containerRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(480);

  const fetchLogs = async () => {
    try {
      const res = await api.getUnifiedLogs({
        sources: selectedSources,
        severity,
        q: searchQuery,
        since_minutes: sinceMinutes,
        include_mc_history: includeMcHistory,
        limit,
      });
      setEntries(res.entries);
    } catch {
      // keep previous list if transient failure
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setLoading(true);
    fetchLogs();
    if (livePaused) return;
    const t = window.setInterval(fetchLogs, 3500);
    return () => window.clearInterval(t);
  }, [selectedSources, severity, searchQuery, sinceMinutes, includeMcHistory, limit, livePaused]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    setViewportHeight(el.clientHeight || 480);
    if (autoScroll && !livePaused) {
      el.scrollTop = el.scrollHeight;
    }
  }, [entries.length, autoScroll, livePaused]);

  const toggleSource = (id: string) => {
    setSelectedSources((prev) =>
      prev.includes(id)
        ? prev.length > 1
          ? prev.filter((x) => x !== id)
          : prev
        : [...prev, id]
    );
  };

  const { visibleRows, topSpacer, bottomSpacer } = useMemo(() => {
    const total = entries.length;
    const overscan = 8;
    const startIdx = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - overscan);
    const visibleCount = Math.ceil(viewportHeight / ROW_HEIGHT) + overscan * 2;
    const endIdx = Math.min(total, startIdx + visibleCount);
    return {
      visibleRows: entries.slice(startIdx, endIdx),
      topSpacer: startIdx * ROW_HEIGHT,
      bottomSpacer: Math.max(0, (total - endIdx) * ROW_HEIGHT),
    };
  }, [entries, scrollTop, viewportHeight]);

  const exportText = () =>
    entries
      .map((e) => `${e.timestamp} [${e.source}] [${e.severity}] (${e.logger || ''}) ${e.message}`)
      .join('\n');

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(exportText());
      setCopiedNotice(true);
      setTimeout(() => setCopiedNotice(false), 2000);
    } catch {
      // ignore clipboard errors
    }
  };

  const handleDownload = () => {
    const blob = new Blob([exportText()], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `baymax-unified-logs-${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="h-full flex flex-col px-4 sm:px-6 lg:px-8 py-5 overflow-hidden">
      <div className="max-w-7xl mx-auto w-full flex flex-col h-full gap-4">
        {/* Header */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3 shrink-0">
          <div>
            <div className="os-label">Read-Only Multi-Source Stream</div>
            <h1 className="text-lg font-semibold text-[var(--text-primary)] flex items-center gap-2 mt-0.5">
              <Terminal className="w-4 h-4" />
              Unified Console & System Logs
            </h1>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setAutoScroll((p) => !p)}
              className="os-btn px-2.5 py-1 rounded text-[11px] os-mono"
            >
              Auto-scroll: {autoScroll ? 'ON' : 'OFF'}
            </button>
            <button
              type="button"
              onClick={() => setLivePaused((p) => !p)}
              className="os-btn px-2.5 py-1 rounded text-[11px] os-mono flex items-center gap-1"
            >
              {livePaused ? <Play className="w-3 h-3" /> : <Pause className="w-3 h-3" />}
              {livePaused ? 'Resume' : 'Pause'}
            </button>
            <button
              type="button"
              onClick={handleCopy}
              className="os-btn px-2.5 py-1 rounded text-[11px] os-mono flex items-center gap-1"
            >
              <Copy className="w-3 h-3" />
              {copiedNotice ? 'Copied' : 'Copy'}
            </button>
            <button
              type="button"
              onClick={handleDownload}
              className="os-btn px-2.5 py-1 rounded text-[11px] os-mono flex items-center gap-1"
            >
              <Download className="w-3 h-3" /> Export
            </button>
            <button
              type="button"
              onClick={fetchLogs}
              className="os-btn p-1.5 rounded"
              title="Refresh logs"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>

        {/* Filter Bar */}
        <div className="os-panel rounded p-3 space-y-2.5 shrink-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="os-label mr-1">Sources</span>
            {SOURCES.map((src) => {
              const active = selectedSources.includes(src.id);
              return (
                <button
                  key={src.id}
                  type="button"
                  onClick={() => toggleSource(src.id)}
                  className={`px-2 py-0.5 rounded text-[11px] os-mono border transition-colors ${
                    active
                      ? 'bg-[var(--accent)] text-[var(--accent-contrast)] border-[var(--accent)]'
                      : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
                  }`}
                >
                  {src.label}
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <div className="relative flex-1 min-w-[200px]">
              <Search className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
              <input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search across all selected log sources..."
                className="w-full os-input rounded pl-8 pr-3 py-1 text-xs os-mono"
              />
            </div>

            <div className="flex items-center gap-1">
              {SEVERITIES.map((sev) => (
                <button
                  key={sev}
                  type="button"
                  onClick={() => setSeverity(sev)}
                  className={`px-2 py-1 rounded text-[10px] os-mono border ${
                    severity === sev
                      ? 'bg-[var(--accent)] text-[var(--accent-contrast)] border-[var(--accent)]'
                      : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
                  }`}
                >
                  {sev.toUpperCase()}
                </button>
              ))}
            </div>

            <select
              value={sinceMinutes ?? ''}
              onChange={(e) => setSinceMinutes(e.target.value ? Number(e.target.value) : undefined)}
              className="os-input rounded px-2 py-1 text-[11px] os-mono"
            >
              {TIME_FILTERS.map((tf) => (
                <option key={tf.label} value={tf.minutes ?? ''}>
                  {tf.label}
                </option>
              ))}
            </select>

            <select
              value={limit}
              onChange={(e) => setLimit(Number(e.target.value))}
              className="os-input rounded px-2 py-1 text-[11px] os-mono"
              title="Retention limit"
            >
              <option value={150}>150 lines</option>
              <option value={350}>350 lines</option>
              <option value={750}>750 lines</option>
            </select>

            <label className="flex items-center gap-1.5 text-[11px] os-mono text-[var(--text-secondary)] cursor-pointer">
              <input
                type="checkbox"
                checked={includeMcHistory}
                onChange={(e) => setIncludeMcHistory(e.target.checked)}
              />
              <span>MC .gz archives</span>
            </label>
          </div>
        </div>

        {/* Virtualized Log Output */}
        <div
          ref={containerRef}
          onScroll={(e) => {
            setScrollTop(e.currentTarget.scrollTop);
            setViewportHeight(e.currentTarget.clientHeight || 480);
          }}
          className="flex-1 overflow-y-auto os-panel rounded bg-[var(--surface-code)] p-3 os-mono text-[11px]"
        >
          {entries.length === 0 ? (
            <div className="py-12 text-center text-[var(--text-muted)]">
              No log entries match your current source/severity/time filters.
            </div>
          ) : (
            <div>
              {topSpacer > 0 && <div style={{ height: topSpacer }} />}
              {visibleRows.map((entry, idx) => (
                <div
                  key={`${entry.id || 'row'}-${idx}`}
                  className="flex items-start gap-2 px-1.5 hover:bg-[var(--surface-panel)] rounded leading-7 truncate"
                  style={{ minHeight: ROW_HEIGHT }}
                  title={`${entry.timestamp} [${entry.source}] [${entry.severity}] ${entry.message}`}
                >
                  <span className="text-[var(--text-muted)] shrink-0 w-36 truncate">
                    {entry.timestamp || '—'}
                  </span>
                  <span className="text-[var(--text-secondary)] shrink-0 w-32 truncate">
                    [{entry.source}]
                  </span>
                  <span
                    className="shrink-0 w-12 font-semibold"
                    style={{
                      color:
                        entry.severity === 'ERROR'
                          ? 'var(--status-err)'
                          : entry.severity === 'WARN'
                          ? 'var(--status-warn)'
                          : 'var(--text-primary)',
                    }}
                  >
                    {entry.severity}
                  </span>
                  <span className="text-[var(--text-primary)] truncate flex-1">
                    {entry.message}
                  </span>
                </div>
              ))}
              {bottomSpacer > 0 && <div style={{ height: bottomSpacer }} />}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
