import React, { useEffect, useState } from 'react';
import { Server, ShieldAlert, ShieldCheck, RefreshCw, Trash2, Plus } from 'lucide-react';

interface McpServerItem {
  id: string;
  name: string;
  transport: 'http' | 'stdio';
  command_or_url: string;
  args: string[];
  trusted: boolean;
  enabled: boolean;
  discovered_tools: { name: string; description?: string }[];
}

export const McpServersSection: React.FC = () => {
  const [servers, setServers] = useState<McpServerItem[]>([]);
  const [name, setName] = useState('');
  const [transport, setTransport] = useState<'http' | 'stdio'>('http');
  const [target, setTarget] = useState('');

  const load = async () => {
    const resp = await fetch('/api/mcp/servers', { credentials: 'same-origin' });
    if (resp.ok) {
      const data = await resp.json();
      setServers(data.servers || []);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const addServer = async () => {
    if (!name.trim() || !target.trim()) return;
    const resp = await fetch('/api/mcp/servers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ name: name.trim(), transport, command_or_url: target.trim(), trusted: false }),
    });
    if (resp.ok) {
      setName('');
      setTarget('');
      void load();
    }
  };

  const toggleTrusted = async (srv: McpServerItem) => {
    await fetch(`/api/mcp/servers/${srv.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ trusted: !srv.trusted }),
    });
    void load();
  };

  const discover = async (id: string) => {
    await fetch(`/api/mcp/servers/${id}/discover`, { method: 'POST', credentials: 'same-origin' });
    void load();
  };

  const remove = async (id: string) => {
    await fetch(`/api/mcp/servers/${id}`, { method: 'DELETE', credentials: 'same-origin' });
    void load();
  };

  return (
    <div className="p-4 rounded-xl bg-[#0b1120] border border-[#1a263e] space-y-3">
      <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
        <Server className="w-4 h-4 text-sky-400" />
        <span>MCP Servers (Model Context Protocol)</span>
      </div>
      <p className="text-xs text-slate-400">
        Discovered MCP tools default to the Protected approval tier and untrusted output wrapping until you explicitly mark a server Trusted.
      </p>

      <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 text-xs">
        <input
          placeholder="Server name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="px-2.5 py-1.5 rounded bg-[#090d16] border border-[#1e2b45] text-slate-200"
        />
        <select
          value={transport}
          onChange={(e) => setTransport(e.target.value as 'http' | 'stdio')}
          className="px-2.5 py-1.5 rounded bg-[#090d16] border border-[#1e2b45] text-slate-200"
        >
          <option value="http">HTTP (JSON-RPC)</option>
          <option value="stdio">stdio (local command)</option>
        </select>
        <input
          placeholder={transport === 'http' ? 'http://127.0.0.1:9000/mcp' : 'npx -y @modelcontextprotocol/...'}
          value={target}
          onChange={(e) => setTarget(e.target.value)}
          className="px-2.5 py-1.5 rounded bg-[#090d16] border border-[#1e2b45] text-slate-200"
        />
        <button
          onClick={() => void addServer()}
          className="px-3 py-1.5 rounded bg-sky-600/20 hover:bg-sky-600/30 border border-sky-500/40 text-sky-300 flex items-center justify-center gap-1"
        >
          <Plus className="w-3.5 h-3.5" /> Add Server
        </button>
      </div>

      <div className="space-y-2">
        {servers.map((srv) => (
          <div
            key={srv.id}
            className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] flex items-center justify-between gap-2 text-xs"
          >
            <div>
              <div className="font-semibold text-slate-200">
                {srv.name} <span className="text-slate-500 font-mono">({srv.transport})</span>
              </div>
              <div className="text-[11px] text-slate-400 font-mono">{srv.command_or_url}</div>
              <div className="text-[11px] text-slate-500">
                {srv.discovered_tools.length} tool(s) discovered
              </div>
            </div>
            <div className="flex items-center gap-2">
              <button
                onClick={() => void toggleTrusted(srv)}
                className={`px-2.5 py-1 rounded border flex items-center gap-1 ${
                  srv.trusted
                    ? 'bg-emerald-950/40 border-emerald-700/50 text-emerald-300'
                    : 'bg-amber-950/40 border-amber-700/50 text-amber-300'
                }`}
              >
                {srv.trusted ? <ShieldCheck className="w-3.5 h-3.5" /> : <ShieldAlert className="w-3.5 h-3.5" />}
                {srv.trusted ? 'Trusted' : 'Protected'}
              </button>
              <button
                onClick={() => void discover(srv.id)}
                className="px-2.5 py-1 rounded bg-[#101827] border border-[#1e2b45] text-slate-300 flex items-center gap-1"
              >
                <RefreshCw className="w-3 h-3" /> Discover
              </button>
              <button
                onClick={() => void remove(srv.id)}
                className="p-1.5 rounded bg-rose-950/30 border border-rose-800/40 text-rose-300"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};
