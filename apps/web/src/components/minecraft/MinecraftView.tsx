import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Box,
  Download,
  Maximize2,
  Minimize2,
  Pause,
  Play,
  Power,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  Settings2,
  Terminal,
  Users,
} from 'lucide-react';
import { api } from '../../lib/api';
import type { MinecraftTelemetry } from '../../types';
import { Sparkline } from '../dashboard/Sparkline';

export const MinecraftView: React.FC = () => {
  const [data, setData] = useState<MinecraftTelemetry | null>(null);
  const [loading, setLoading] = useState(true);
  const [livePaused, setLivePaused] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [fullScreenConsole, setFullScreenConsole] = useState(false);
  const [levelFilter, setLevelFilter] = useState<'ALL' | 'INFO' | 'WARN' | 'ERROR'>('ALL');
  const [searchQuery, setSearchQuery] = useState('');
  const [notice, setNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  // Configuration drawer
  const [showConfig, setShowConfig] = useState(false);
  const [cfgDir, setCfgDir] = useState('');
  const [cfgHost, setCfgHost] = useState('127.0.0.1');
  const [cfgPort, setCfgPort] = useState(25565);
  const [cfgScript, setCfgScript] = useState('run.bat');
  const [cfgRconEnabled, setCfgRconEnabled] = useState(false);
  const [cfgRconPort, setCfgRconPort] = useState(25575);
  const [cfgRconPassword, setCfgRconPassword] = useState('');
  const [cfgAllowCommands, setCfgAllowCommands] = useState(false);

  // Explicit confirmation modal for start/stop/restart
  const [confirmAction, setConfirmAction] = useState<'start' | 'stop' | 'restart' | null>(null);
  const [actionBusy, setActionBusy] = useState(false);

  // Command input (RCON gated)
  const [cmdInput, setCmdInput] = useState('');
  const [cmdOutput, setCmdOutput] = useState<string | null>(null);

  const logEndRef = useRef<HTMLDivElement>(null);

  const loadStatus = async () => {
    try {
      const res = await api.getMinecraftStatus(true);
      setData(res);
      if (res.config) {
        setCfgDir((prev) => prev || res.config.server_dir || '');
        setCfgHost(res.config.host || '127.0.0.1');
        setCfgPort(res.config.port || 25565);
        setCfgScript(res.config.launch_script || 'run.bat');
        setCfgRconEnabled(Boolean(res.config.rcon_enabled));
        setCfgRconPort(res.config.rcon_port || 25575);
        setCfgAllowCommands(Boolean(res.config.allow_commands));
      }
    } catch (err: any) {
      setNotice({ kind: 'err', text: err.message || 'Failed to read Minecraft telemetry' });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadStatus();
    if (livePaused) return;
    const timer = window.setInterval(loadStatus, 3000);
    return () => window.clearInterval(timer);
  }, [livePaused]);

  useEffect(() => {
    if (autoScroll && !livePaused) {
      logEndRef.current?.scrollIntoView({ behavior: 'auto' });
    }
  }, [data?.logs?.length, autoScroll, livePaused]);

  const handleAutoDetect = async () => {
    try {
      const det = await api.discoverMinecraft();
      if (det.found && det.server_dir) {
        setCfgDir(det.server_dir);
        setCfgPort(det.port);
        setCfgRconPort(det.rcon_port);
        setCfgScript(det.launch_script);
        setNotice({
          kind: 'ok',
          text: `Detected ${det.loader_hint} server at ${det.server_dir} (PID ${det.pid ?? 'offline'}). Click Save Config to apply.`,
        });
      } else {
        setNotice({ kind: 'err', text: 'No local Minecraft server directory detected automatically.' });
      }
    } catch (err: any) {
      setNotice({ kind: 'err', text: err.message || 'Auto-detect failed' });
    }
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await api.updateMinecraftConfig({
        server_dir: cfgDir.trim(),
        host: cfgHost.trim(),
        port: Number(cfgPort) || 25565,
        launch_script: cfgScript.trim() || 'run.bat',
        rcon_enabled: cfgRconEnabled,
        rcon_port: Number(cfgRconPort) || 25575,
        allow_commands: cfgAllowCommands,
        rcon_password: cfgRconPassword || undefined,
      });
      setCfgRconPassword('');
      setShowConfig(false);
      await loadStatus();
      setNotice({ kind: 'ok', text: 'Minecraft server monitoring configuration saved.' });
    } catch (err: any) {
      setNotice({ kind: 'err', text: err.message || 'Failed to save configuration' });
    }
  };

  const handleConfirmedControl = async () => {
    if (!confirmAction) return;
    setActionBusy(true);
    try {
      const res = await api.controlMinecraft(confirmAction, true);
      setNotice({ kind: 'ok', text: res.message });
      setConfirmAction(null);
      await loadStatus();
    } catch (err: any) {
      setNotice({ kind: 'err', text: err.message || 'Server action failed' });
    } finally {
      setActionBusy(false);
    }
  };

  const handleRunCommand = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cmdInput.trim()) return;
    try {
      const res = await api.runMinecraftCommand(cmdInput.trim());
      setCmdOutput(res.output || '(Command executed with empty output)');
      setCmdInput('');
      await loadStatus();
    } catch (err: any) {
      setNotice({ kind: 'err', text: err.message || 'Command execution denied/failed' });
    }
  };

  const handleDownloadLogs = () => {
    const lines = filteredLogs.map((l) => `${l.timestamp} [${l.severity}] ${l.message}`).join('\n');
    const blob = new Blob([lines], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `minecraft-console-${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const rawLogs = data?.logs || [];
  const filteredLogs = rawLogs.filter((l) => {
    if (levelFilter !== 'ALL' && l.severity !== levelFilter) return false;
    if (searchQuery.trim()) {
      const hay = `${l.timestamp} ${l.severity} ${l.logger || ''} ${l.message}`.toLowerCase();
      if (!hay.includes(searchQuery.trim().toLowerCase())) return false;
    }
    return true;
  });

  const hist = data?.history || [];
  const proc = data?.process;
  const pl = data?.players;

  return (
    <div className="h-full overflow-y-auto px-4 sm:px-6 lg:px-8 py-5">
      <div className="max-w-7xl mx-auto space-y-5">
        {/* Header */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-4">
          <div>
            <div className="os-label">Level 3 // Server Telemetry & Console</div>
            <h1 className="text-lg font-semibold text-[var(--text-primary)] flex items-center gap-2 mt-0.5">
              <Box className="w-4 h-4" />
              <span>Minecraft Server Management</span>
              {data && (
                <span className="text-[11px] os-mono px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-panel)]">
                  {data.online ? 'ONLINE' : 'OFFLINE'}
                </span>
              )}
            </h1>
            <p className="text-xs os-mono text-[var(--text-muted)] mt-0.5">
              {data?.config?.server_dir || 'Server directory unconfigured'} ·{' '}
              {data?.version || data?.loader || 'Java'} · {data?.mod_count ?? 0} mods
              {data?.spark_installed ? ' · Spark detected' : ''}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setConfirmAction('start')}
              disabled={Boolean(proc?.running)}
              className="os-btn px-2.5 py-1.5 rounded text-xs flex items-center gap-1 disabled:opacity-40"
            >
              <Play className="w-3.5 h-3.5" /> Start
            </button>
            <button
              type="button"
              onClick={() => setConfirmAction('restart')}
              className="os-btn px-2.5 py-1.5 rounded text-xs flex items-center gap-1"
            >
              <RotateCcw className="w-3.5 h-3.5" /> Restart
            </button>
            <button
              type="button"
              onClick={() => setConfirmAction('stop')}
              disabled={!proc?.running}
              className="os-btn px-2.5 py-1.5 rounded text-xs flex items-center gap-1 disabled:opacity-40"
              style={proc?.running ? { color: 'var(--status-err)' } : undefined}
            >
              <Power className="w-3.5 h-3.5" /> Graceful Stop
            </button>
            <button
              type="button"
              onClick={() => setShowConfig((prev) => !prev)}
              className="os-btn px-2.5 py-1.5 rounded text-xs flex items-center gap-1"
            >
              <Settings2 className="w-3.5 h-3.5" /> Configure
            </button>
            <button
              type="button"
              onClick={loadStatus}
              className="os-btn p-1.5 rounded"
              title="Refresh Minecraft state"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>

        {notice && (
          <div
            className="os-panel rounded px-3.5 py-2 text-xs flex items-center justify-between"
            style={{
              borderColor: notice.kind === 'ok' ? 'var(--status-ok)' : 'var(--status-err)',
            }}
          >
            <span>{notice.text}</span>
            <button type="button" onClick={() => setNotice(null)} className="os-mono text-[11px]">
              DISMISS
            </button>
          </div>
        )}

        {/* Explicit Lifecycle Confirmation Banner */}
        {confirmAction && (
          <div
            className="os-panel rounded p-4 space-y-2 border-2"
            style={{ borderColor: 'var(--status-warn)' }}
          >
            <div className="text-xs font-semibold flex items-center gap-2">
              <AlertTriangle className="w-4 h-4" style={{ color: 'var(--status-warn)' }} />
              Confirm Minecraft Server Action: {confirmAction.toUpperCase()}
            </div>
            <p className="text-xs text-[var(--text-secondary)]">
              {confirmAction === 'stop'
                ? 'This will shut down the running Java server (attempting graceful RCON stop first if enabled, then process termination).'
                : confirmAction === 'restart'
                ? 'This will stop the running server cleanly and execute the configured launch script.'
                : `This will run ${data?.config?.launch_script || 'run.bat'} inside ${data?.config?.server_dir}.`}
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={actionBusy}
                onClick={handleConfirmedControl}
                className="os-btn-primary px-3 py-1.5 rounded text-xs font-medium"
              >
                {actionBusy ? 'Executing...' : `Confirm ${confirmAction}`}
              </button>
              <button
                type="button"
                onClick={() => setConfirmAction(null)}
                className="os-btn px-3 py-1.5 rounded text-xs"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {/* Configuration Form */}
        {showConfig && (
          <form onSubmit={handleSaveConfig} className="os-panel rounded p-4 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="os-label">Minecraft Server Paths & RCON Config</span>
              <button
                type="button"
                onClick={handleAutoDetect}
                className="os-btn px-2.5 py-1 rounded text-[11px]"
              >
                Auto-Detect Local Server
              </button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <div className="md:col-span-2">
                <label className="os-label block mb-1">Server Directory</label>
                <input
                  value={cfgDir}
                  onChange={(e) => setCfgDir(e.target.value)}
                  placeholder="C:\MinecraftServer"
                  className="w-full os-input rounded px-2.5 py-1.5 os-mono text-xs"
                />
              </div>
              <div>
                <label className="os-label block mb-1">Launch Script</label>
                <input
                  value={cfgScript}
                  onChange={(e) => setCfgScript(e.target.value)}
                  placeholder="run.bat"
                  className="w-full os-input rounded px-2.5 py-1.5 os-mono text-xs"
                />
              </div>
              <div>
                <label className="os-label block mb-1">SLP Host</label>
                <input
                  value={cfgHost}
                  onChange={(e) => setCfgHost(e.target.value)}
                  className="w-full os-input rounded px-2.5 py-1.5 os-mono text-xs"
                />
              </div>
              <div>
                <label className="os-label block mb-1">Server Port</label>
                <input
                  type="number"
                  value={cfgPort}
                  onChange={(e) => setCfgPort(Number(e.target.value))}
                  className="w-full os-input rounded px-2.5 py-1.5 os-mono text-xs"
                />
              </div>
              <div>
                <label className="os-label block mb-1">RCON Port</label>
                <input
                  type="number"
                  value={cfgRconPort}
                  onChange={(e) => setCfgRconPort(Number(e.target.value))}
                  className="w-full os-input rounded px-2.5 py-1.5 os-mono text-xs"
                />
              </div>
              <div className="md:col-span-2">
                <label className="os-label block mb-1">RCON Password (Stored in Windows Keyring)</label>
                <input
                  type="password"
                  value={cfgRconPassword}
                  onChange={(e) => setCfgRconPassword(e.target.value)}
                  placeholder={data?.config?.has_rcon_password ? '•••• (Stored; enter to replace)' : 'Optional RCON password'}
                  className="w-full os-input rounded px-2.5 py-1.5 os-mono text-xs"
                />
              </div>
              <div className="flex flex-col justify-end gap-1.5">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={cfgRconEnabled}
                    onChange={(e) => setCfgRconEnabled(e.target.checked)}
                  />
                  <span>Enable RCON telemetry (TPS/Spark)</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={cfgAllowCommands}
                    onChange={(e) => setCfgAllowCommands(e.target.checked)}
                  />
                  <span>Allow RCON Console Commands</span>
                </label>
              </div>
            </div>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowConfig(false)} className="os-btn px-3 py-1 rounded">
                Cancel
              </button>
              <button type="submit" className="os-btn-primary px-3 py-1 rounded font-medium">
                Save Configuration
              </button>
            </div>
          </form>
        )}

        {/* Metrics Row */}
        {!fullScreenConsole && (
          <>
            <div className="grid grid-cols-2 lg:grid-cols-6 gap-3 os-mono text-xs">
              <div className="os-panel rounded p-3">
                <div className="os-label">Process & PID</div>
                <div className="text-base font-medium mt-1">
                  {proc?.running ? `PID ${proc.pid}` : 'Stopped'}
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  CPU {proc?.cpu_percent ?? '—'}% · {proc?.threads ?? '—'} thr
                </div>
              </div>

              <div className="os-panel rounded p-3">
                <div className="os-label">JVM RAM / Ceiling</div>
                <div className="text-base font-medium mt-1">
                  {proc?.ram_mb != null ? `${(proc.ram_mb / 1024).toFixed(2)} GB` : '—'}
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  Alloc: {data?.jvm?.xms_mb ? `${data.jvm.xms_mb / 1024}G` : '—'} –{' '}
                  {data?.jvm?.xmx_mb ? `${data.jvm.xmx_mb / 1024}G` : '—'}
                </div>
              </div>

              <div className="os-panel rounded p-3">
                <div className="os-label">TPS / MSPT</div>
                <div className="text-base font-medium mt-1">
                  {data?.tps != null ? `${data.tps} TPS` : 'Unavailable'}
                </div>
                <div className="text-[11px] text-[var(--text-muted)] truncate">
                  {data?.mspt != null
                    ? `${data.mspt} mspt`
                    : data?.capabilities?.rcon_enabled_in_properties === false
                    ? 'RCON disabled in properties'
                    : 'Enable Spark + RCON'}
                </div>
              </div>

              <div className="os-panel rounded p-3">
                <div className="os-label">Players</div>
                <div className="text-base font-medium mt-1">
                  {pl?.online ?? 0} / {pl?.max ?? '?'}
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">Peak: {pl?.peak ?? 0}</div>
              </div>

              <div className="os-panel rounded p-3">
                <div className="os-label">SLP Latency</div>
                <div className="text-base font-medium mt-1">
                  {data?.latency_ms != null ? `${data.latency_ms} ms` : 'Unavailable'}
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  Overloads: {data?.overload?.warning_count ?? 0}
                </div>
              </div>

              <div className="os-panel rounded p-3">
                <div className="os-label">World Storage</div>
                <div className="text-base font-medium mt-1">
                  {data?.storage?.world_mb != null
                    ? `${(data.storage.world_mb / 1024).toFixed(2)} GB`
                    : '—'}
                </div>
                <div className="text-[11px] text-[var(--text-muted)]">
                  Backups:{' '}
                  {data?.storage?.backups_mb != null
                    ? `${(data.storage.backups_mb / 1024).toFixed(2)} GB`
                    : '—'}
                </div>
              </div>
            </div>

            {/* Historical Sparklines & Player Activity */}
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
              <div className="os-panel rounded p-3.5 space-y-2.5 lg:col-span-2">
                <div className="os-label">Historical Server Resource & Player Trends</div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                  <Sparkline values={hist.map((h) => h.cpu)} label="JVM CPU" unit="%" maxValue={100} />
                  <Sparkline values={hist.map((h) => h.ram_mb)} label="JVM RSS" unit=" MB" />
                  <Sparkline values={hist.map((h) => h.players)} label="Online Players" />
                </div>
              </div>

              <div className="os-panel rounded p-3.5 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="os-label flex items-center gap-1.5">
                    <Users className="w-3 h-3" /> Player Sessions & Events
                  </span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {(pl?.sample && pl.sample.length > 0
                    ? pl.sample
                    : (pl?.sessions || []).map((s) => s.name)
                  ).map((name) => (
                    <span
                      key={name}
                      className="px-2 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--surface-inset)] text-[11px] os-mono"
                    >
                      {name}
                    </span>
                  ))}
                  {(!pl?.online || pl.online === 0) && (
                    <span className="text-xs os-mono text-[var(--text-muted)]">No players connected</span>
                  )}
                </div>
                <div className="space-y-1 max-h-24 overflow-y-auto pt-1 border-t border-[var(--border-subtle)] text-[11px] os-mono">
                  {pl?.recent_events && pl.recent_events.length > 0 ? (
                    pl.recent_events
                      .slice(-6)
                      .reverse()
                      .map((ev, i) => (
                        <div key={i} className="truncate text-[var(--text-secondary)]">
                          <span className="text-[var(--text-muted)] mr-1">{ev.timestamp}</span>
                          [{ev.event.toUpperCase()}] {ev.detail}
                        </div>
                      ))
                  ) : (
                    <div className="text-[var(--text-muted)]">No recent join/leave/death logs.</div>
                  )}
                </div>
              </div>
            </div>
          </>
        )}

        {/* Dedicated Minecraft Console */}
        <div className="os-panel rounded flex flex-col">
          <div className="px-3.5 py-2.5 border-b border-[var(--border-subtle)] flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Terminal className="w-3.5 h-3.5" />
              <span className="os-label">Live Server Console ({filteredLogs.length} lines)</span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="w-3 h-3 absolute left-2 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
                <input
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Filter logs..."
                  className="os-input rounded pl-6 pr-2 py-1 text-[11px] os-mono w-40"
                />
              </div>

              {(['ALL', 'INFO', 'WARN', 'ERROR'] as const).map((lvl) => (
                <button
                  key={lvl}
                  type="button"
                  onClick={() => setLevelFilter(lvl)}
                  className={`px-2 py-0.5 rounded text-[10px] os-mono border ${
                    levelFilter === lvl
                      ? 'bg-[var(--accent)] text-[var(--accent-contrast)] border-[var(--accent)]'
                      : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'
                  }`}
                >
                  {lvl}
                </button>
              ))}

              <button
                type="button"
                onClick={() => setAutoScroll((p) => !p)}
                className="os-btn px-2 py-0.5 rounded text-[10px] os-mono"
              >
                Auto-scroll: {autoScroll ? 'ON' : 'OFF'}
              </button>

              <button
                type="button"
                onClick={() => setLivePaused((p) => !p)}
                className="os-btn px-2 py-0.5 rounded text-[10px] os-mono flex items-center gap-1"
              >
                {livePaused ? <Play className="w-3 h-3" /> : <Pause className="w-3 h-3" />}
                {livePaused ? 'Resume' : 'Pause'}
              </button>

              <button
                type="button"
                onClick={handleDownloadLogs}
                className="os-btn p-1 rounded"
                title="Export filtered console log"
              >
                <Download className="w-3.5 h-3.5" />
              </button>

              <button
                type="button"
                onClick={() => setFullScreenConsole((p) => !p)}
                className="os-btn p-1 rounded"
                title="Toggle full-screen console"
              >
                {fullScreenConsole ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
              </button>
            </div>
          </div>

          <div
            className={`overflow-y-auto bg-[var(--surface-code)] p-3 os-mono text-[11px] space-y-1 ${
              fullScreenConsole ? 'h-[65vh]' : 'h-80'
            }`}
          >
            {filteredLogs.length === 0 ? (
              <div className="text-[var(--text-muted)]">No matching log lines.</div>
            ) : (
              filteredLogs.map((entry, idx) => (
                <div
                  key={idx}
                  className={`leading-relaxed break-all ${
                    entry.highlight ? 'bg-[var(--surface-panel)] px-1 rounded' : ''
                  }`}
                  style={{
                    color:
                      entry.severity === 'ERROR'
                        ? 'var(--status-err)'
                        : entry.severity === 'WARN'
                        ? 'var(--status-warn)'
                        : 'var(--text-primary)',
                  }}
                >
                  <span className="text-[var(--text-muted)] mr-2">{entry.timestamp}</span>
                  <span className="text-[var(--text-secondary)] mr-2">[{entry.severity}]</span>
                  <span>{entry.message}</span>
                </div>
              ))
            )}
            <div ref={logEndRef} />
          </div>

          {/* Permissioned Console Command Execution Bar */}
          <form
            onSubmit={handleRunCommand}
            className="px-3 py-2 border-t border-[var(--border-subtle)] flex items-center gap-2 bg-[var(--surface-panel)]"
          >
            <span className="os-mono text-xs text-[var(--text-muted)]">&gt;</span>
            <input
              type="text"
              value={cmdInput}
              onChange={(e) => setCmdInput(e.target.value)}
              disabled={!data?.capabilities?.rcon || !data?.config?.allow_commands}
              placeholder={
                !data?.config?.allow_commands
                  ? 'Command execution disabled (Enable RCON + Allow Commands in Configure to run commands)'
                  : !data?.capabilities?.rcon
                  ? 'RCON unavailable (Set enable-rcon=true in server.properties and configure password)'
                  : 'Execute RCON server command (e.g. list, spark tps, say ...)'
              }
              className="flex-1 bg-transparent text-xs os-mono text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={!data?.capabilities?.rcon || !data?.config?.allow_commands || !cmdInput.trim()}
              className="os-btn-primary px-2.5 py-1 rounded text-[11px] os-mono disabled:opacity-35 flex items-center gap-1"
            >
              <Send className="w-3 h-3" /> Run
            </button>
          </form>

          {cmdOutput !== null && (
            <div className="px-3 py-2 border-t border-[var(--border-subtle)] text-[11px] os-mono bg-[var(--surface-inset)]">
              <div className="flex justify-between text-[var(--text-muted)] mb-1">
                <span>RCON RESPONSE</span>
                <button type="button" onClick={() => setCmdOutput(null)}>
                  Clear
                </button>
              </div>
              <pre className="whitespace-pre-wrap text-[var(--text-primary)]">{cmdOutput}</pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
