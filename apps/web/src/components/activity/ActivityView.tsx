import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  History,
  Info,
  RefreshCw,
  Search,
  AlertTriangle,
} from 'lucide-react';
import { ActivityLogItem } from '../../types';
import { api } from '../../lib/api';

const EVENT_TYPES = [
  { id: 'all', label: 'All Events' },
  { id: 'automation', label: 'Automations' },
  { id: 'memory', label: 'Memory' },
  { id: 'tool', label: 'Tool Actions' },
  { id: 'integration', label: 'Integrations' },
  { id: 'system', label: 'System' },
];

export const ActivityView: React.FC = () => {
  const [events, setEvents] = useState<ActivityLogItem[]>([]);
  const [eventType, setEventType] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [loading, setLoading] = useState(true);

  const loadTimeline = async () => {
    setLoading(true);
    try {
      const list = await api.getActivityTimeline({
        event_type: eventType,
        status: statusFilter,
        q: searchQuery,
        limit: 120,
      });
      setEvents(list);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    const t = setTimeout(loadTimeline, 150);
    return () => clearTimeout(t);
  }, [eventType, statusFilter, searchQuery]);

  return (
    <div className="h-full overflow-y-auto p-6 lg:p-8 space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#1a263e] pb-5">
        <div>
          <h1 className="text-2xl font-semibold text-slate-100 flex items-center gap-2.5">
            <History className="w-6 h-6 text-blue-400" />
            <span>Chronological Activity Timeline</span>
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Verified audit trail of recorded Baymax actions, automations, memory approvals, and system events
          </p>
        </div>

        <button
          onClick={loadTimeline}
          className="p-2 rounded-lg bg-[#131c2e] hover:bg-[#1b2740] text-slate-300 border border-[#1e2b45] self-start"
          title="Refresh Timeline"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {/* Filters */}
      <div className="flex flex-col sm:flex-row gap-3">
        <div className="relative flex-1">
          <Search className="w-4 h-4 text-slate-500 absolute left-3.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search timeline events or error diagnostics..."
            className="w-full pl-10 pr-4 py-2 rounded-xl bg-[#101827] border border-[#1c2942] text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500"
          />
        </div>
        <select
          value={eventType}
          onChange={(e) => setEventType(e.target.value)}
          className="px-3.5 py-2 rounded-xl bg-[#101827] border border-[#1c2942] text-xs text-slate-200"
        >
          {EVENT_TYPES.map((t) => (
            <option key={t.id} value={t.id}>
              {t.label}
            </option>
          ))}
        </select>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="px-3.5 py-2 rounded-xl bg-[#101827] border border-[#1c2942] text-xs text-slate-200"
        >
          <option value="all">All Statuses</option>
          <option value="completed">Completed</option>
          <option value="pending_approval">Pending Approval</option>
          <option value="failed">Failed</option>
          <option value="paused">Paused</option>
        </select>
      </div>

      {/* Timeline */}
      {events.length === 0 ? (
        <div className="p-8 rounded-xl bg-[#101827] border border-[#1c2942] text-center text-xs text-slate-500">
          No recorded activity events match the selected filters.
        </div>
      ) : (
        <div className="space-y-2.5">
          {events.map((ev) => {
            const Icon =
              ev.severity === 'error'
                ? AlertCircle
                : ev.severity === 'warning'
                ? AlertTriangle
                : ev.severity === 'success'
                ? CheckCircle2
                : Info;
            const iconColor =
              ev.severity === 'error'
                ? 'text-rose-400'
                : ev.severity === 'warning'
                ? 'text-amber-400'
                : ev.severity === 'success'
                ? 'text-emerald-400'
                : 'text-blue-400';

            return (
              <div
                key={ev.id}
                className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] flex flex-col gap-1.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Icon className={`w-4 h-4 shrink-0 ${iconColor}`} />
                    <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                      {ev.event_type}
                    </span>
                    <span className="text-xs font-semibold text-slate-100">
                      {ev.title}
                    </span>
                    {ev.status && (
                      <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#0a101d] border border-[#1e2b45] text-slate-400">
                        {ev.status}
                      </span>
                    )}
                  </div>

                  <span className="text-[11px] font-mono text-slate-500 shrink-0">
                    {new Date(ev.created_at).toLocaleString()}
                  </span>
                </div>

                {ev.details && (
                  <p className="text-xs text-slate-300 pl-6 leading-relaxed">
                    {ev.details}
                  </p>
                )}

                {ev.error_details && (
                  <p className="text-xs text-rose-300 font-mono bg-rose-950/30 border border-rose-500/30 rounded p-2 ml-6">
                    Error: {ev.error_details}
                  </p>
                )}

                <div className="text-[10px] font-mono text-slate-500 pl-6 flex flex-wrap gap-3">
                  <span>Source: {ev.source_event || ev.event_type}</span>
                  {ev.related_task_id && (
                    <span>Task ID: {ev.related_task_id.slice(0, 8)}</span>
                  )}
                  {ev.related_conversation_id && (
                    <span>Chat ID: {ev.related_conversation_id.slice(0, 8)}</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
