import React, { useEffect, useState } from 'react';
import { RefreshCw, X } from 'lucide-react';
import { ModuleCard, ModuleItem } from './ModuleCard';
import { ModuleFrame } from './ModuleFrame';

export const ModulesView: React.FC = () => {
  const [modules, setModules] = useState<ModuleItem[]>([]);
  const [activeFrame, setActiveFrame] = useState<ModuleItem | null>(null);
  const [logsModal, setLogsModal] = useState<{ name: string; lines: string[] } | null>(null);
  const [loading, setLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const resp = await fetch('/api/modules', { credentials: 'same-origin' });
      if (resp.ok) {
        const data = await resp.json();
        setModules(data.modules || []);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  if (activeFrame) {
    return <ModuleFrame mod={activeFrame} onBack={() => setActiveFrame(null)} />;
  }

  const handleToggleEnable = async (mod: ModuleItem) => {
    const action = mod.enabled ? 'disable' : 'enable';
    await fetch(`/api/modules/${mod.id}/${action}`, { method: 'POST', credentials: 'same-origin' });
    void load();
  };

  const handleStartStop = async (mod: ModuleItem) => {
    const isRunning = mod.state === 'running' || mod.state === 'degraded';
    const action = isRunning ? 'stop' : 'start';
    await fetch(`/api/modules/${mod.id}/${action}`, { method: 'POST', credentials: 'same-origin' });
    void load();
  };

  const handleShowLogs = async (mod: ModuleItem) => {
    const resp = await fetch(`/api/modules/${mod.id}/logs`, { credentials: 'same-origin' });
    if (resp.ok) {
      const data = await resp.json();
      setLogsModal({ name: mod.name, lines: data.lines || [] });
    }
  };

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">Plug-In Modules</h2>
          <p className="text-xs text-slate-400">
            Generic isolated child-process modules communicating with Baymax over Module API v1.
          </p>
        </div>
        <button
          onClick={() => void load()}
          className="px-3 py-1.5 rounded-lg bg-[#101827] border border-[#1e2b45] text-xs text-slate-200 flex items-center gap-1.5"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </div>

      {modules.length === 0 ? (
        <div className="p-8 rounded-xl bg-[#0b1120] border border-[#1a263e] text-center text-xs text-slate-400">
          No plug-in modules installed in <span className="font-mono">modules/*/module.json</span>.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {modules.map((m) => (
            <ModuleCard
              key={m.id}
              mod={m}
              onToggleEnable={handleToggleEnable}
              onStartStop={handleStartStop}
              onOpenDashboard={setActiveFrame}
              onShowLogs={handleShowLogs}
            />
          ))}
        </div>
      )}

      {logsModal && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center p-4 z-50">
          <div className="w-full max-w-3xl rounded-xl bg-[#0b1120] border border-[#1e2b45] overflow-hidden">
            <div className="px-4 py-2.5 border-b border-[#1a263e] flex items-center justify-between text-xs">
              <span className="font-semibold text-slate-200">{logsModal.name} — Logs</span>
              <button onClick={() => setLogsModal(null)} className="text-slate-400 hover:text-slate-200">
                <X className="w-4 h-4" />
              </button>
            </div>
            <pre className="p-4 text-[11px] font-mono text-slate-300 max-h-96 overflow-auto whitespace-pre-wrap">
              {logsModal.lines.length ? logsModal.lines.join('\n') : '(No log output yet)'}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
};
