import React, { useEffect, useState } from 'react';
import {
  Activity,
  Cpu,
  Database,
  HardDrive,
  Mic,
  RefreshCw,
  RotateCcw,
  Server,
  Terminal,
} from 'lucide-react';
import { api } from '../../lib/api';
import { ActivityLogItem, LiveTelemetry, OllamaStatus, SystemMetrics } from '../../types';

export const SystemView: React.FC = () => {
  const [metrics, setMetrics] = useState<SystemMetrics | null>(null);
  const [ollama, setOllama] = useState<OllamaStatus | null>(null);
  const [telemetry, setTelemetry] = useState<LiveTelemetry | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [activities, setActivities] = useState<ActivityLogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const loadSystem = async () => {
    setLoading(true);
    try {
      const [data, tel] = await Promise.all([
        api.getSystemDetails(),
        api.getTelemetry(),
      ]);
      setMetrics(data.metrics);
      setOllama(data.ollama);
      setLogs(data.logs);
      setActivities(data.activities);
      setTelemetry(tel);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadSystem();
  }, []);

  const handleReloadScheduler = async () => {
    await api.reloadScheduler();
    setStatusMsg('Autonomous task scheduler reloaded from SQLite database.');
    setTimeout(() => setStatusMsg(null), 4000);
    loadSystem();
  };

  if (!metrics) {
    return (
      <div className="p-8 text-slate-400 flex items-center gap-2">
        <RefreshCw className="w-4 h-4 animate-spin" /> Loading system diagnostics...
      </div>
    );
  }

  return (
    <div className="h-full overflow-y-auto p-6 lg:p-8 space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#1a263e] pb-5">
        <div>
          <h1 className="text-2xl font-semibold text-slate-100">
            System Telemetry & Diagnostics
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            {metrics.hostname} • {metrics.os} • {metrics.processor}
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            onClick={handleReloadScheduler}
            className="px-3.5 py-2 rounded-lg bg-[#141e33] hover:bg-[#1c2b48] text-blue-300 border border-blue-500/30 text-xs font-medium flex items-center gap-1.5 transition"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Reload Scheduler Service</span>
          </button>
          <button
            onClick={loadSystem}
            className="p-2 rounded-lg bg-[#131c2e] hover:bg-[#1b2740] text-slate-300 border border-[#1e2b45]"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {statusMsg && (
        <div className="p-3 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-xs text-emerald-200">
          {statusMsg}
        </div>
      )}

      {/* Hardware Telemetry Cards */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Processor ({metrics.cpu_cores_physical}C / {metrics.cpu_cores_logical}T)</span>
            <Cpu className="w-4 h-4 text-blue-400" />
          </div>
          <div className="text-2xl font-semibold text-slate-100 font-mono">
            {metrics.cpu_usage_percent}%
          </div>
          <p className="text-xs text-slate-400">
            Baymax CPU: {metrics.backend_cpu_percent ?? 'Unavailable'}% • Budget: {metrics.budgets.cpu_limit_percent}%
          </p>
        </div>

        <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>System & Model RAM</span>
            <Server className="w-4 h-4 text-indigo-400" />
          </div>
          <div className="text-2xl font-semibold text-slate-100 font-mono">
            {metrics.ram_used_gb} / {metrics.ram_total_gb} GB
          </div>
          <p className="text-xs text-slate-400">
            Avail: {metrics.ram_available_gb} GB • Baymax: {metrics.backend_memory_mb} MB • Ollama: {metrics.ollama_memory_mb} MB
          </p>
        </div>

        <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Storage & Network I/O</span>
            <HardDrive className="w-4 h-4 text-emerald-400" />
          </div>
          <div className="text-2xl font-semibold text-slate-100 font-mono">
            {metrics.disk_free_gb} GB Free
          </div>
          <p className="text-xs text-slate-400">
            Disk R/W: {metrics.disk_read_kbps ?? 0}/{metrics.disk_write_kbps ?? 0} KB/s • Net ↓/↑: {metrics.net_download_kbps ?? 0}/{metrics.net_upload_kbps ?? 0} KB/s
          </p>
        </div>
      </div>

      {/* Expanded Hardware Breakdown: Per-Core CPU, GPU, Top Processes */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Per-Core CPU & Frequency</span>
            <span className="font-mono">
              {metrics.cpu_freq_mhz ? `${metrics.cpu_freq_mhz} MHz` : '—'}
              {metrics.cpu_temperature_c != null ? ` • ${metrics.cpu_temperature_c}°C` : ''}
            </span>
          </div>
          <div className="grid grid-cols-4 gap-2">
            {(metrics.per_core_cpu_percent || []).map((pct, i) => (
              <div key={i} className="space-y-1">
                <div className="flex justify-between text-[10px] font-mono text-slate-400">
                  <span>C{i}</span>
                  <span>{pct}%</span>
                </div>
                <div className="h-1.5 rounded bg-[#0a0f1a] overflow-hidden">
                  <div className="h-full bg-current" style={{ width: `${Math.min(100, pct)}%` }} />
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Graphics Runtime (GPU)</span>
            <span className="font-mono">{metrics.gpu?.available ? `${metrics.gpu.utilization_percent}%` : 'Unsupported'}</span>
          </div>
          <div className="text-sm font-mono text-slate-100 truncate">
            {metrics.gpu?.name || 'Integrated Graphics'}
          </div>
          <p className="text-xs text-slate-400">
            {metrics.gpu?.available
              ? `VRAM: ${metrics.gpu.vram_used_mb}/${metrics.gpu.vram_total_mb} MB • Temp: ${metrics.gpu.temperature_c}°C`
              : 'Hardware GPU counters unavailable on this driver/host.'}
          </p>
        </div>

        <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Top Resident Processes</span>
            <span className="font-mono">PID / RAM / CPU</span>
          </div>
          <div className="space-y-1 max-h-32 overflow-y-auto text-[11px] font-mono">
            {(metrics.top_processes || []).slice(0, 6).map((p) => (
              <div key={p.pid} className="flex justify-between text-slate-300">
                <span className="truncate max-w-[160px]">{p.name} (#{p.pid})</span>
                <span>{p.memory_mb} MB · {p.cpu_percent}%</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Inference Latency & Speech Subsystem Diagnostics */}
      {telemetry && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Last AI Inference Performance</span>
              <Activity className="w-4 h-4 text-blue-400" />
            </div>
            <div className="grid grid-cols-3 gap-3 pt-1 text-xs">
              <div>
                <div className="text-slate-500">TTFT</div>
                <div className="font-mono text-slate-100 text-sm">
                  {telemetry.ai_engine.last_inference.ttft_ms != null
                    ? `${telemetry.ai_engine.last_inference.ttft_ms} ms`
                    : 'Unavailable'}
                </div>
              </div>
              <div>
                <div className="text-slate-500">Total Duration</div>
                <div className="font-mono text-slate-100 text-sm">
                  {telemetry.ai_engine.last_inference.duration_ms != null
                    ? `${(telemetry.ai_engine.last_inference.duration_ms / 1000).toFixed(2)}s`
                    : 'Unavailable'}
                </div>
              </div>
              <div>
                <div className="text-slate-500">Speed</div>
                <div className="font-mono text-indigo-300 text-sm">
                  {telemetry.ai_engine.last_inference.tokens_per_second != null
                    ? `${telemetry.ai_engine.last_inference.tokens_per_second} tok/s`
                    : 'Unavailable'}
                </div>
              </div>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>Local Speech Recognition (Whisper STT)</span>
              <Mic className="w-4 h-4 text-emerald-400" />
            </div>
            <div className="text-sm font-mono text-slate-100">
              {telemetry.stt.engine} • {telemetry.stt.configured_model}
            </div>
            <p className="text-xs text-slate-400">
              Status: {telemetry.stt.enabled ? (telemetry.stt.available ? 'Ready (Lazy-loaded on push-to-talk)' : 'Package Unavailable') : 'Disabled in Settings'}
              {telemetry.stt.loaded ? ` • Loaded in RAM (${telemetry.stt.loaded_model})` : ''}
            </p>
          </div>
        </div>
      )}

      {/* Installed Local Models */}
      <div className="rounded-xl bg-[#101827] border border-[#1c2942] p-5 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
            <Database className="w-4 h-4 text-blue-400" />
            <span>Installed Ollama Models ({ollama?.models.length || 0})</span>
          </h2>
          <span className="text-xs font-mono text-slate-400">
            Endpoint: {ollama?.base_url}
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
          {ollama?.models.map((m) => (
            <div
              key={m.name}
              className="p-3.5 rounded-lg bg-[#090d16] border border-[#1a263e] space-y-1"
            >
              <div className="flex items-center justify-between">
                <span className="text-xs font-mono font-semibold text-blue-300">
                  {m.name}
                </span>
                <span className="text-xs font-mono text-slate-400">
                  {m.size_gb} GB
                </span>
              </div>
              <div className="text-[11px] text-slate-400">
                Family: {m.family || 'qwen3'} • Params: {m.parameter_size || '4B'} • Quant: {m.quantization_level || 'Q4_K_M'}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Live Application Log Viewer */}
      <div className="rounded-xl bg-[#101827] border border-[#1c2942] p-5 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
            <Terminal className="w-4 h-4 text-emerald-400" />
            <span>Structured Application Log (C:\Baymax\logs\baymax.log)</span>
          </h2>
          <span className="text-[11px] font-mono text-slate-500">
            Last {logs.length} lines
          </span>
        </div>

        <div className="p-4 rounded-lg bg-[#060911] border border-[#1a263e] font-mono text-[11px] text-slate-300 max-h-80 overflow-y-auto space-y-1">
          {logs.length === 0 ? (
            <div className="text-slate-500">Log file is empty.</div>
          ) : (
            logs.map((line, i) => (
              <div key={i} className="whitespace-pre-wrap break-all">
                {line}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
