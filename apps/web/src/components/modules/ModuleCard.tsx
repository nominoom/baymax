import React from 'react';
import { Box, Play, Square, ExternalLink, Terminal, Power } from 'lucide-react';

export interface ModuleItem {
  id: string;
  name: string;
  version: string;
  description: string;
  enabled: boolean;
  state: string;
  port: number;
  ui?: { entry?: string; nav_label?: string };
  health?: {
    status?: string;
    gateway_connected?: boolean;
    latency_ms?: number | null;
    guild_count?: number;
    warnings?: string[];
  };
  tools?: { id: string; name: string; permission_level: string }[];
}

interface ModuleCardProps {
  mod: ModuleItem;
  onToggleEnable: (mod: ModuleItem) => void;
  onStartStop: (mod: ModuleItem) => void;
  onOpenDashboard: (mod: ModuleItem) => void;
  onShowLogs: (mod: ModuleItem) => void;
}

export const ModuleCard: React.FC<ModuleCardProps> = ({
  mod,
  onToggleEnable,
  onStartStop,
  onOpenDashboard,
  onShowLogs,
}) => {
  const isRunning = mod.state === 'running' || mod.state === 'degraded';
  const dotColor =
    mod.state === 'running'
      ? 'bg-emerald-400'
      : mod.state === 'degraded' || mod.state === 'starting'
      ? 'bg-amber-400'
      : mod.state === 'crashed'
      ? 'bg-rose-500'
      : 'bg-slate-500';

  return (
    <div className="p-4 rounded-xl bg-[#0b1120] border border-[#1a263e] space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="p-2 rounded-lg bg-[#101827] border border-[#1e2b45] text-sky-400">
            <Box className="w-4 h-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-sm text-slate-100">{mod.name}</span>
              <span className="text-[11px] font-mono text-slate-500">v{mod.version}</span>
              <span className={`w-2 h-2 rounded-full ${dotColor}`} title={mod.state} />
              <span className="text-[11px] uppercase tracking-wider text-slate-400">{mod.state}</span>
            </div>
            <p className="text-xs text-slate-400 mt-0.5">{mod.description}</p>
          </div>
        </div>

        <button
          onClick={() => onToggleEnable(mod)}
          className={`px-2.5 py-1 rounded-lg text-xs border flex items-center gap-1 ${
            mod.enabled
              ? 'bg-emerald-950/40 border-emerald-700/50 text-emerald-300'
              : 'bg-[#101827] border-[#1e2b45] text-slate-400'
          }`}
        >
          <Power className="w-3 h-3" />
          {mod.enabled ? 'Enabled' : 'Disabled'}
        </button>
      </div>

      <div className="flex flex-wrap gap-3 text-[11px] font-mono text-slate-400">
        <span>Port: {mod.port}</span>
        <span>Guilds: {mod.health?.guild_count ?? 0}</span>
        <span>Latency: {mod.health?.latency_ms != null ? `${mod.health.latency_ms} ms` : '—'}</span>
        <span>Tools: {mod.tools?.length ?? 0}</span>
      </div>

      <div className="flex items-center gap-2 pt-1">
        <button
          onClick={() => onStartStop(mod)}
          className="px-3 py-1.5 rounded-lg text-xs bg-[#101827] hover:bg-[#172338] border border-[#1e2b45] text-slate-200 flex items-center gap-1.5"
        >
          {isRunning ? <Square className="w-3.5 h-3.5 text-rose-400" /> : <Play className="w-3.5 h-3.5 text-emerald-400" />}
          {isRunning ? 'Stop' : 'Start'}
        </button>

        <button
          onClick={() => onShowLogs(mod)}
          className="px-3 py-1.5 rounded-lg text-xs bg-[#101827] hover:bg-[#172338] border border-[#1e2b45] text-slate-300 flex items-center gap-1.5"
        >
          <Terminal className="w-3.5 h-3.5" />
          Logs
        </button>

        {isRunning && (
          <button
            onClick={() => onOpenDashboard(mod)}
            className="px-3 py-1.5 rounded-lg text-xs bg-sky-600/20 hover:bg-sky-600/30 border border-sky-500/40 text-sky-300 flex items-center gap-1.5 ml-auto"
          >
            <ExternalLink className="w-3.5 h-3.5" />
            Open Dashboard
          </button>
        )}
      </div>
    </div>
  );
};
