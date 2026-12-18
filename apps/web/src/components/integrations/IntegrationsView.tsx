import React, { useEffect, useState } from 'react';
import { api } from '../../lib/api';
import type { CanvasOverview, IntegrationItem, ToolApprovalItem, ToolRegistryItem } from '../../types';
import {
  BookOpen,
  Calendar,
  Check,
  Clock,
  ExternalLink,
  FolderOpen,
  KeyRound,
  Mail,
  Plug,
  Power,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldOff,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';

interface IntegrationsViewProps {
  onApprovalUpdated?: () => void;
}

const STATUS_META: Record<string, { label: string; badgeClass: string }> = {
  connected: {
    label: 'Connected',
    badgeClass: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  },
  syncing: {
    label: 'Syncing',
    badgeClass: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
  },
  authentication_required: {
    label: 'Auth Required',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  },
  needs_oauth_verification: {
    label: 'Auth Required',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  },
  limited_permissions: {
    label: 'Limited Permissions',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  },
  error: {
    label: 'Error',
    badgeClass: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  },
  not_configured: {
    label: 'Not Configured',
    badgeClass: 'bg-zinc-800 text-zinc-400 border-zinc-700',
  },
  disconnected: {
    label: 'Disconnected',
    badgeClass: 'bg-zinc-800 text-zinc-400 border-zinc-700',
  },
};

function getStatusBadge(status: string) {
  return STATUS_META[status] || STATUS_META.disconnected;
}

function formatExpiry(expiresAt?: string | null): string {
  if (!expiresAt) return 'No expiry';
  const diffMs = new Date(expiresAt).getTime() - Date.now();
  if (diffMs <= 0) return 'Expired';
  const mins = Math.floor(diffMs / 60000);
  const secs = Math.floor((diffMs % 60000) / 1000);
  return `${mins}m ${secs}s left`;
}

export const IntegrationsView: React.FC<IntegrationsViewProps> = ({ onApprovalUpdated }) => {
  const [activeTab, setActiveTab] = useState<'services' | 'approvals' | 'registry'>('services');
  const [integrations, setIntegrations] = useState<IntegrationItem[]>([]);
  const [canvasOverview, setCanvasOverview] = useState<CanvasOverview | null>(null);
  const [tools, setTools] = useState<ToolRegistryItem[]>([]);
  const [approvals, setApprovals] = useState<ToolApprovalItem[]>([]);
  const [externalToolsEnabled, setExternalToolsEnabled] = useState<boolean>(true);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  // Canvas config inputs
  const [canvasUrl, setCanvasUrl] = useState('');
  const [canvasToken, setCanvasToken] = useState('');
  const [canvasBusy, setCanvasBusy] = useState(false);

  // Google OAuth client wizard inputs
  const [googleClientId, setGoogleClientId] = useState('');
  const [googleClientSecret, setGoogleClientSecret] = useState('');
  const [googleServices, setGoogleServices] = useState<Record<string, boolean>>({
    google_calendar: true,
    gmail: true,
    google_drive: true,
  });
  const [googleIncludeWrite, setGoogleIncludeWrite] = useState(false);
  const [googleBusy, setGoogleBusy] = useState(false);

  // Tool tester state
  const [selectedToolId, setSelectedToolId] = useState('notes.write');
  const [testParamsJson, setTestParamsJson] = useState(
    '{\n  "filename": "phase4_check.md",\n  "content": "Verified Phase 04 tool sandbox"\n}'
  );
  const [testReason, setTestReason] = useState('Manual verification test from Tool Registry');

  const loadAll = async () => {
    setLoading(true);
    try {
      const [intData, toolData, canvasData] = await Promise.all([
        api.getIntegrations(),
        api.getToolsAndApprovals(),
        api.getCanvasOverview().catch(() => null),
      ]);
      setIntegrations(intData);
      setTools(toolData.tools);
      setApprovals(toolData.approvals);
      setExternalToolsEnabled(toolData.external_tools_enabled);
      setCanvasOverview(canvasData);

      const canvas = intData.find((i) => i.id === 'canvas_lms');
      if (canvas?.config?.base_url && !canvasUrl) {
        setCanvasUrl(canvas.config.base_url);
      }
    } catch (err: any) {
      setNotice({ kind: 'err', text: err.message || 'Failed to load integrations' });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const showNotice = (kind: 'ok' | 'err', text: string) => {
    setNotice({ kind, text });
  };

  const handleToggleGlobalTools = async () => {
    try {
      const res = await api.toggleExternalTools(!externalToolsEnabled);
      setExternalToolsEnabled(res.external_tools_enabled);
      showNotice(
        'ok',
        res.external_tools_enabled
          ? 'External AI tool execution is now enabled.'
          : 'All external AI tools have been paused globally.'
      );
    } catch (err: any) {
      showNotice('err', err.message || 'Failed to toggle global tools setting');
    }
  };

  const handleSaveCanvas = async (e: React.FormEvent) => {
    e.preventDefault();
    setCanvasBusy(true);
    try {
      const res = await api.configureIntegration('canvas_lms', {
        config: { base_url: canvasUrl.trim() },
        secret_token: canvasToken.trim() || undefined,
      });
      setCanvasToken('');
      await loadAll();
      if (res.status === 'connected') {
        showNotice('ok', `Canvas LMS verified for ${res.account_identifier || 'student account'}.`);
      } else {
        showNotice('err', res.last_error || 'Canvas LMS configuration saved but not connected.');
      }
    } catch (err: any) {
      showNotice('err', err.message || 'Canvas verification failed');
    } finally {
      setCanvasBusy(false);
    }
  };

  const handleSyncCanvas = async () => {
    setCanvasBusy(true);
    try {
      const res = await api.syncCanvas();
      await loadAll();
      showNotice(
        'ok',
        `Canvas synced (${res.courses_count} courses, ${res.assignments_count} assignments, ${res.changes_detected.length} changes detected).`
      );
    } catch (err: any) {
      showNotice('err', err.message || 'Canvas sync failed');
    } finally {
      setCanvasBusy(false);
    }
  };

  const handleDisconnect = async (id: string, label: string) => {
    try {
      await api.disconnectIntegration(id);
      await loadAll();
      showNotice('ok', `Disconnected ${label}.`);
    } catch (err: any) {
      showNotice('err', err.message || `Failed to disconnect ${label}`);
    }
  };

  const handleSaveGoogleClient = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!googleClientId.trim()) return;
    setGoogleBusy(true);
    try {
      await api.saveGoogleClient(googleClientId.trim(), googleClientSecret.trim() || undefined);
      setGoogleClientSecret('');
      await loadAll();
      showNotice('ok', 'Google OAuth client configuration saved securely to Windows Credential Manager.');
    } catch (err: any) {
      showNotice('err', err.message || 'Failed to save Google OAuth client');
    } finally {
      setGoogleBusy(false);
    }
  };

  const handleStartGoogleOAuth = async () => {
    const selected = Object.entries(googleServices)
      .filter(([, checked]) => checked)
      .map(([k]) => k);
    if (selected.length === 0) {
      showNotice('err', 'Select at least one Google service to authorize.');
      return;
    }
    setGoogleBusy(true);
    try {
      const res = await api.startGoogleOAuth(selected, googleIncludeWrite);
      window.open(res.authorization_url, '_blank', 'noopener,noreferrer');
      showNotice(
        'ok',
        'Google authorization window opened. Complete sign-in in your browser, then click Refresh.'
      );
    } catch (err: any) {
      showNotice('err', err.message || 'Unable to start Google OAuth flow');
    } finally {
      setGoogleBusy(false);
    }
  };

  const handleDecideApproval = async (id: string, approve: boolean) => {
    try {
      await api.decideToolApproval(id, approve);
      await loadAll();
      onApprovalUpdated?.();
      showNotice('ok', approve ? 'Tool action approved and executed.' : 'Tool action rejected.');
    } catch (err: any) {
      showNotice('err', err.message || 'Failed to decide tool approval');
      await loadAll();
    }
  };

  const handleInvokeTool = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const parsedParams = JSON.parse(testParamsJson || '{}');
      const res = await api.invokeTool({
        tool_id: selectedToolId,
        parameters: parsedParams,
        reason: testReason,
      });
      await loadAll();
      onApprovalUpdated?.();
      if (res.status === 'pending_approval') {
        showNotice('ok', 'Tool invocation queued for Level 2 approval.');
        setActiveTab('approvals');
      } else {
        showNotice('ok', `Tool ${selectedToolId} executed successfully.`);
      }
    } catch (err: any) {
      showNotice('err', err.message || 'Tool invocation failed');
    }
  };

  const handleClearHistory = async () => {
    try {
      const res = await api.clearToolHistory();
      await loadAll();
      showNotice('ok', `Cleared ${res.deleted} completed/expired tool audit entries.`);
    } catch (err: any) {
      showNotice('err', err.message || 'Failed to clear tool history');
    }
  };

  const pendingApprovals = approvals.filter((a) => a.status === 'pending');
  const historyApprovals = approvals.filter((a) => a.status !== 'pending');
  const canvasInt = integrations.find((i) => i.id === 'canvas_lms');
  const localInt = integrations.find((i) => i.id === 'local_files');
  const googleInts = integrations.filter((i) =>
    ['google_calendar', 'gmail', 'google_drive'].includes(i.id)
  );
  const googleClientConfigured = googleInts.some((g) => g.oauth_client_configured);
  const googleRedirectUri =
    googleInts.find((g) => g.oauth_redirect_uri)?.oauth_redirect_uri ||
    'http://127.0.0.1:8420/api/integrations/google/callback';
  const googleConnectedAccount = googleInts.find((g) => g.account_identifier)?.account_identifier;

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 max-w-6xl mx-auto w-full">
      {/* Header & Global Safety Controls */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 mb-5">
        <div>
          <h2 className="text-base font-semibold text-zinc-100 flex items-center gap-2">
            <Plug className="w-4 h-4 text-emerald-400" />
            Connected Intelligence & Tool Framework
          </h2>
          <p className="text-xs text-zinc-500 mt-0.5">
            Local Windows Credential Manager storage, OAuth PKCE, Canvas monitoring, and 3-tier tool governance.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={handleToggleGlobalTools}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium border flex items-center gap-1.5 transition-colors ${
              externalToolsEnabled
                ? 'bg-emerald-500/15 border-emerald-500/30 text-emerald-300 hover:bg-emerald-500/25'
                : 'bg-rose-500/15 border-rose-500/30 text-rose-300 hover:bg-rose-500/25'
            }`}
          >
            <Power className="w-3.5 h-3.5" />
            {externalToolsEnabled ? 'External Tools: Enabled' : 'External Tools: Paused'}
          </button>

          <button
            onClick={loadAll}
            className="px-3 py-1.5 rounded-lg text-xs border border-[#262c3d] bg-[#101218] text-zinc-300 hover:text-zinc-100 flex items-center gap-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {notice && (
        <div
          className={`mb-4 px-3.5 py-2.5 rounded-xl border text-xs flex items-center justify-between ${
            notice.kind === 'ok'
              ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
              : 'bg-rose-500/10 border-rose-500/30 text-rose-300'
          }`}
        >
          <span>{notice.text}</span>
          <button onClick={() => setNotice(null)} className="text-zinc-400 hover:text-zinc-200 ml-3">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Sub-navigation Tabs */}
      <div className="flex items-center gap-1.5 mb-5 border-b border-[#1c2130] pb-2">
        <button
          onClick={() => setActiveTab('services')}
          className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
            activeTab === 'services'
              ? 'bg-[#1a1f2c] text-zinc-100 border border-[#2a3144]'
              : 'text-zinc-400 hover:text-zinc-200'
          }`}
        >
          Services & Academic Overview
        </button>
        <button
          onClick={() => setActiveTab('approvals')}
          className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 transition-colors ${
            activeTab === 'approvals'
              ? 'bg-[#1a1f2c] text-zinc-100 border border-[#2a3144]'
              : 'text-zinc-400 hover:text-zinc-200'
          }`}
        >
          Approvals & Activity
          {pendingApprovals.length > 0 && (
            <span className="px-1.5 py-0.2 rounded-full bg-amber-500/20 text-amber-300 text-[10px]">
              {pendingApprovals.length}
            </span>
          )}
        </button>
        <button
          onClick={() => setActiveTab('registry')}
          className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
            activeTab === 'registry'
              ? 'bg-[#1a1f2c] text-zinc-100 border border-[#2a3144]'
              : 'text-zinc-400 hover:text-zinc-200'
          }`}
        >
          Tool Registry ({tools.length})
        </button>
      </div>

      {activeTab === 'services' && (
        <div className="space-y-5">
          {/* Canvas LMS & Academic Overview */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="p-4 rounded-xl bg-[#101218]/90 border border-[#1e2330] space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <BookOpen className="w-4 h-4 text-sky-400" />
                  <div>
                    <div className="text-sm font-medium text-zinc-100">Canvas LMS</div>
                    <div className="text-[11px] text-zinc-500">
                      REST API v1 · Courses, assignments, grades & announcements
                    </div>
                  </div>
                </div>
                {canvasInt && (
                  <span
                    className={`text-[10px] px-2 py-0.5 rounded-full border ${
                      getStatusBadge(canvasInt.status).badgeClass
                    }`}
                  >
                    {getStatusBadge(canvasInt.status).label}
                  </span>
                )}
              </div>

              {canvasInt?.account_identifier && (
                <div className="text-[11px] text-emerald-300/90 bg-emerald-500/10 border border-emerald-500/20 rounded-lg px-2.5 py-1.5 flex items-center justify-between">
                  <span>Signed in as {canvasInt.account_identifier}</span>
                  {canvasInt.last_synced_at && (
                    <span className="text-zinc-400">
                      Synced {new Date(canvasInt.last_synced_at).toLocaleString()}
                    </span>
                  )}
                </div>
              )}

              {canvasInt?.last_error && (
                <div className="text-[11px] text-rose-400 bg-rose-500/10 border border-rose-500/20 rounded-lg p-2">
                  {canvasInt.last_error}
                </div>
              )}

              <form onSubmit={handleSaveCanvas} className="space-y-2">
                <input
                  value={canvasUrl}
                  onChange={(e) => setCanvasUrl(e.target.value)}
                  placeholder="https://your-school.instructure.com"
                  className="w-full px-3 py-1.5 rounded-lg bg-[#0d0f14] border border-[#232938] text-xs text-zinc-200 focus:outline-none focus:border-sky-500/50"
                />
                <input
                  type="password"
                  value={canvasToken}
                  onChange={(e) => setCanvasToken(e.target.value)}
                  placeholder={
                    canvasInt?.has_stored_credential
                      ? '•••••••• (Stored in Windows Credential Manager; enter to replace)'
                      : 'Canvas Personal Access Token'
                  }
                  className="w-full px-3 py-1.5 rounded-lg bg-[#0d0f14] border border-[#232938] text-xs text-zinc-200 focus:outline-none focus:border-sky-500/50"
                />
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="submit"
                    disabled={canvasBusy}
                    className="px-3 py-1.5 rounded-lg bg-zinc-200 hover:bg-white text-zinc-950 text-xs font-medium disabled:opacity-50"
                  >
                    {canvasBusy ? 'Working...' : 'Verify & Connect'}
                  </button>
                  {canvasInt?.status === 'connected' && (
                    <>
                      <button
                        type="button"
                        onClick={handleSyncCanvas}
                        disabled={canvasBusy}
                        className="px-3 py-1.5 rounded-lg border border-sky-500/30 bg-sky-500/10 text-sky-300 hover:bg-sky-500/20 text-xs font-medium"
                      >
                        Sync Courses & Deadlines
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDisconnect('canvas_lms', 'Canvas LMS')}
                        className="px-2.5 py-1.5 rounded-lg border border-[#262c3d] text-zinc-400 hover:text-rose-300 text-xs"
                      >
                        Disconnect
                      </button>
                    </>
                  )}
                </div>
              </form>
            </div>

            {/* Canvas Live Academic Snapshot */}
            <div className="p-4 rounded-xl bg-[#101218]/90 border border-[#1e2330] flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between mb-3">
                  <span className="text-sm font-medium text-zinc-100">Academic Snapshot</span>
                  <span className="text-[11px] text-zinc-500">
                    {canvasOverview?.courses?.length || 0} active courses
                  </span>
                </div>

                {!canvasInt || canvasInt.status !== 'connected' ? (
                  <div className="py-8 text-center text-xs text-zinc-500">
                    Connect Canvas LMS and click <strong className="text-zinc-300">Sync</strong> to inspect live deadlines, courses, grades, and announcements.
                  </div>
                ) : (
                  <div className="space-y-3">
                    {canvasOverview && canvasOverview.overdue_assignments.length > 0 && (
                      <div className="p-2.5 rounded-lg bg-amber-500/10 border border-amber-500/25">
                        <div className="text-[11px] font-medium text-amber-300 mb-1">
                          Overdue / Unsubmitted ({canvasOverview.overdue_assignments.length})
                        </div>
                        {canvasOverview.overdue_assignments.slice(0, 3).map((a) => (
                          <div key={a.id} className="text-[11px] text-zinc-300 flex justify-between gap-2">
                            <span className="truncate">{a.name}</span>
                            <span className="text-amber-300/80 shrink-0">{a.course_name}</span>
                          </div>
                        ))}
                      </div>
                    )}

                    <div>
                      <div className="text-[11px] text-zinc-400 uppercase tracking-wider mb-1.5">
                        Upcoming Deadlines
                      </div>
                      {!canvasOverview || canvasOverview.upcoming_assignments.length === 0 ? (
                        <div className="text-xs text-zinc-500">No upcoming Canvas deadlines cached yet.</div>
                      ) : (
                        <div className="space-y-1.5">
                          {canvasOverview.upcoming_assignments.slice(0, 4).map((a) => (
                            <div
                              key={a.id}
                              className="px-2.5 py-1.5 rounded-lg bg-[#0d0f14] border border-[#1c2130] flex items-center justify-between gap-2 text-xs"
                            >
                              <div className="min-w-0">
                                <div className="text-zinc-200 truncate">{a.name}</div>
                                <div className="text-[10px] text-zinc-500 truncate">{a.course_name}</div>
                              </div>
                              <span className="text-[11px] text-sky-300 shrink-0">
                                {new Date(a.due_at).toLocaleDateString()}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    {canvasOverview && canvasOverview.courses.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {canvasOverview.courses.slice(0, 6).map((c) => (
                          <span
                            key={c.id}
                            className="text-[11px] px-2 py-0.5 rounded-md bg-[#0d0f14] border border-[#1e2330] text-zinc-300"
                          >
                            {c.course_code || c.name}
                            {c.current_score != null ? ` (${c.current_score}%)` : ''}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* Google Workspace OAuth 2.0 PKCE Section */}
          <div className="p-4 rounded-xl bg-[#101218]/90 border border-[#1e2330] space-y-4">
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-2">
              <div>
                <div className="text-sm font-medium text-zinc-100 flex items-center gap-2">
                  <KeyRound className="w-4 h-4 text-emerald-400" />
                  Google Workspace (OAuth 2.0 PKCE + Loopback)
                </div>
                <p className="text-[11px] text-zinc-500 mt-0.5">
                  Connect Google Calendar, Gmail, and Google Drive using your Google Cloud Desktop OAuth client with incremental scopes.
                </p>
              </div>
              {googleConnectedAccount && (
                <span className="text-xs text-emerald-300 bg-emerald-500/10 border border-emerald-500/25 px-2.5 py-1 rounded-lg">
                  Signed in: {googleConnectedAccount}
                </span>
              )}
            </div>

            {/* Individual Google Service Status Badges */}
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              {googleInts.map((g) => {
                const badge = getStatusBadge(g.status);
                const Icon = g.id === 'google_calendar' ? Calendar : g.id === 'gmail' ? Mail : FolderOpen;
                return (
                  <div key={g.id} className="p-3 rounded-lg bg-[#0d0f14] border border-[#1e2330] space-y-1.5">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2 text-xs font-medium text-zinc-200">
                        <Icon className="w-3.5 h-3.5 text-zinc-400" />
                        {g.name}
                      </div>
                      <span className={`text-[10px] px-2 py-0.5 rounded-full border ${badge.badgeClass}`}>
                        {badge.label}
                      </span>
                    </div>
                    <div className="text-[11px] text-zinc-500">
                      {g.granted_scopes && g.granted_scopes.length > 0
                        ? `${g.granted_scopes.length} scope(s) granted`
                        : g.last_error || 'Awaiting Google OAuth sign-in'}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Step 1 & Step 2 Google OAuth Wizard */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 pt-1">
              <form onSubmit={handleSaveGoogleClient} className="p-3 rounded-lg bg-[#0d0f14] border border-[#1c2130] space-y-2.5">
                <div className="text-xs font-medium text-zinc-200">
                  1. OAuth Client Credentials {googleClientConfigured && <span className="text-emerald-400 ml-1">✓ Configured</span>}
                </div>
                <div className="text-[11px] text-zinc-500">
                  Authorized Redirect URI: <code className="text-zinc-300 select-all">{googleRedirectUri}</code>
                </div>
                <input
                  value={googleClientId}
                  onChange={(e) => setGoogleClientId(e.target.value)}
                  placeholder={googleClientConfigured ? 'Replace Google OAuth Client ID' : 'Google OAuth Client ID (.apps.googleusercontent.com)'}
                  className="w-full px-3 py-1.5 rounded-lg bg-[#12151d] border border-[#232938] text-xs text-zinc-200 focus:outline-none"
                />
                <input
                  type="password"
                  value={googleClientSecret}
                  onChange={(e) => setGoogleClientSecret(e.target.value)}
                  placeholder="Optional Client Secret (leave blank for pure PKCE desktop client)"
                  className="w-full px-3 py-1.5 rounded-lg bg-[#12151d] border border-[#232938] text-xs text-zinc-200 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={googleBusy || !googleClientId.trim()}
                  className="px-3 py-1.5 rounded-lg bg-[#1c2231] hover:bg-[#252c3f] border border-[#2c344a] text-xs text-zinc-200 disabled:opacity-50"
                >
                  Save OAuth Client
                </button>
              </form>

              <div className="p-3 rounded-lg bg-[#0d0f14] border border-[#1c2130] space-y-2.5">
                <div className="text-xs font-medium text-zinc-200">2. Incremental Scopes & Authorization</div>
                <div className="flex flex-wrap gap-3 text-xs text-zinc-300">
                  {[
                    { id: 'google_calendar', label: 'Calendar' },
                    { id: 'gmail', label: 'Gmail' },
                    { id: 'google_drive', label: 'Drive' },
                  ].map((item) => (
                    <label key={item.id} className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={googleServices[item.id]}
                        onChange={(e) =>
                          setGoogleServices((prev) => ({ ...prev, [item.id]: e.target.checked }))
                        }
                        className="rounded border-zinc-600"
                      />
                      {item.label}
                    </label>
                  ))}
                </div>
                <label className="flex items-center gap-2 text-[11px] text-zinc-400 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={googleIncludeWrite}
                    onChange={(e) => setGoogleIncludeWrite(e.target.checked)}
                    className="rounded border-zinc-600"
                  />
                  Request write scopes (create events, Gmail drafts/send, Drive file ops — still gated by Level 2 approval)
                </label>
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    onClick={handleStartGoogleOAuth}
                    disabled={googleBusy}
                    className="px-3 py-1.5 rounded-lg bg-zinc-200 hover:bg-white text-zinc-950 text-xs font-medium flex items-center gap-1.5 disabled:opacity-50"
                  >
                    <ExternalLink className="w-3.5 h-3.5" />
                    {googleConnectedAccount ? 'Reconnect / Update Scopes' : 'Connect Google Account'}
                  </button>
                  {googleConnectedAccount && (
                    <button
                      type="button"
                      onClick={() => handleDisconnect('gmail', 'Google Workspace')}
                      className="px-3 py-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20 text-xs"
                    >
                      Revoke & Disconnect
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* Local Workspace Card */}
          {localInt && (
            <div className="p-4 rounded-xl bg-[#101218]/90 border border-[#1e2330] flex items-center justify-between">
              <div>
                <div className="text-sm font-medium text-zinc-100">{localInt.name}</div>
                <div className="text-[11px] text-zinc-500">
                  Sandboxed local notes & file reads inside C:\Baymax
                </div>
              </div>
              <div className="flex items-center gap-2">
                <span className={`text-[10px] px-2 py-0.5 rounded-full border ${getStatusBadge(localInt.status).badgeClass}`}>
                  {getStatusBadge(localInt.status).label}
                </span>
                <button
                  onClick={async () => {
                    await api.configureIntegration('local_files', {
                      config: localInt.config || {},
                      enabled: !localInt.enabled,
                    });
                    loadAll();
                  }}
                  className="px-3 py-1.5 rounded-lg border border-[#262c3d] text-xs text-zinc-300 hover:text-zinc-100"
                >
                  {localInt.enabled ? 'Disable' : 'Enable'}
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {activeTab === 'approvals' && (
        <div className="space-y-5">
          {/* Pending Level 2 Approval Queue */}
          <div>
            <h3 className="text-xs font-medium uppercase tracking-wider text-zinc-400 mb-3 flex items-center gap-1.5">
              <ShieldAlert className="w-3.5 h-3.5 text-amber-400" />
              Pending Level 2 Action Approvals ({pendingApprovals.length})
            </h3>
            {pendingApprovals.length === 0 ? (
              <div className="p-5 rounded-xl bg-[#101218]/70 border border-[#1e2330] text-xs text-zinc-500 text-center">
                No tool actions waiting for approval right now.
              </div>
            ) : (
              <div className="space-y-2.5">
                {pendingApprovals.map((a) => (
                  <div
                    key={a.id}
                    className="p-4 rounded-xl bg-[#11151f] border border-amber-500/30 flex flex-col md:flex-row md:items-center justify-between gap-3"
                  >
                    <div className="space-y-1.5 min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-medium text-zinc-100">{a.tool_name}</span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-400 font-mono">
                          {a.tool_id}
                        </span>
                        <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-300 flex items-center gap-1">
                          <Clock className="w-3 h-3" />
                          {formatExpiry(a.expires_at)}
                        </span>
                        {typeof a.reason === 'string' &&
                          a.reason.toLowerCase().includes('prompt-injection guard') && (
                            <span className="text-[10px] px-2 py-0.5 rounded-full bg-red-500/20 border border-red-500/40 text-red-300 font-medium">
                              Taint Escalated
                            </span>
                          )}
                      </div>
                      {a.reason && (
                        <div className="text-xs text-amber-200/90 bg-amber-500/10 border border-amber-500/25 rounded px-2.5 py-1.5">
                          {a.reason}
                        </div>
                      )}
                      <pre className="text-[11px] text-zinc-400 bg-[#0b0d12] border border-[#1c2130] rounded-lg p-2 overflow-x-auto font-mono">
                        {JSON.stringify(a.parameters, null, 2)}
                      </pre>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        onClick={() => handleDecideApproval(a.id, true)}
                        className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-xs font-medium text-white flex items-center gap-1"
                      >
                        <Check className="w-3.5 h-3.5" />
                        Approve & Execute
                      </button>
                      <button
                        onClick={() => handleDecideApproval(a.id, false)}
                        className="px-3 py-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-xs font-medium text-zinc-300 flex items-center gap-1"
                      >
                        <X className="w-3.5 h-3.5" />
                        Reject
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Audit Log History */}
          <div>
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-xs font-medium uppercase tracking-wider text-zinc-400">
                Tool Execution Audit Trail ({historyApprovals.length})
              </h3>
              {historyApprovals.length > 0 && (
                <button
                  onClick={handleClearHistory}
                  className="text-xs text-zinc-400 hover:text-rose-300 flex items-center gap-1"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  Clear Completed History
                </button>
              )}
            </div>
            <div className="space-y-2">
              {historyApprovals.map((a) => (
                <div
                  key={a.id}
                  className="p-3 rounded-xl bg-[#101218]/90 border border-[#1c2130] text-xs space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-medium text-zinc-200">{a.tool_name}</span>
                      <span className="text-[10px] font-mono text-zinc-500">{a.tool_id}</span>
                      {a.trigger_source && (
                        <span className="text-[10px] px-1.5 py-0.2 rounded bg-zinc-800 text-zinc-400">
                          {a.trigger_source}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      {a.duration_ms != null && (
                        <span className="text-[10px] text-zinc-500">{a.duration_ms}ms</span>
                      )}
                      <span
                        className={`text-[10px] px-2 py-0.5 rounded-full ${
                          a.status === 'executed'
                            ? 'bg-emerald-500/15 text-emerald-300'
                            : a.status === 'rejected' || a.status === 'expired'
                            ? 'bg-zinc-800 text-zinc-400'
                            : 'bg-rose-500/15 text-rose-300'
                        }`}
                      >
                        {a.status}
                      </span>
                    </div>
                  </div>
                  {a.summary && <div className="text-[11px] text-zinc-400">{a.summary}</div>}
                  {a.error_message && <div className="text-[11px] text-rose-400">{a.error_message}</div>}
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {activeTab === 'registry' && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
          <div className="lg:col-span-2 grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {tools.map((tool) => (
              <div
                key={tool.id}
                onClick={() => setSelectedToolId(tool.id)}
                className={`p-3 rounded-xl border cursor-pointer transition-colors ${
                  selectedToolId === tool.id
                    ? 'bg-[#141925] border-sky-500/40'
                    : 'bg-[#101218]/90 border-[#1e2330] hover:border-[#2c3448]'
                }`}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="text-xs font-medium text-zinc-100">{tool.name}</span>
                  <span
                    className={`text-[10px] px-1.5 py-0.5 rounded flex items-center gap-1 ${
                      tool.permission_level === 'read_only'
                        ? 'bg-emerald-500/10 text-emerald-300'
                        : tool.permission_level === 'approval_required'
                        ? 'bg-amber-500/10 text-amber-300'
                        : 'bg-rose-500/10 text-rose-300'
                    }`}
                  >
                    {tool.permission_level === 'read_only' && <ShieldCheck className="w-3 h-3" />}
                    {tool.permission_level === 'approval_required' && <ShieldAlert className="w-3 h-3" />}
                    {tool.permission_level === 'restricted' && <ShieldOff className="w-3 h-3" />}
                    {tool.permission_level === 'read_only'
                      ? 'L1 Auto'
                      : tool.permission_level === 'approval_required'
                      ? 'L2 Approval'
                      : 'L3 Blocked'}
                  </span>
                </div>
                <div className="text-[10px] font-mono text-zinc-500 mb-1">{tool.id}</div>
                <div className="text-[11px] text-zinc-400">{tool.description}</div>
              </div>
            ))}
          </div>

          <form
            onSubmit={handleInvokeTool}
            className="p-4 rounded-xl bg-[#101218]/90 border border-[#1e2330] space-y-3 h-fit"
          >
            <div className="text-xs font-medium text-zinc-100 flex items-center gap-1.5">
              <Wrench className="w-3.5 h-3.5 text-sky-400" />
              Test Registered Tool
            </div>
            <select
              value={selectedToolId}
              onChange={(e) => setSelectedToolId(e.target.value)}
              className="w-full px-3 py-1.5 rounded-lg bg-[#0d0f14] border border-[#232938] text-xs text-zinc-200"
            >
              {tools.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.id} ({t.permission_level})
                </option>
              ))}
            </select>
            <input
              value={testReason}
              onChange={(e) => setTestReason(e.target.value)}
              placeholder="Reason for execution"
              className="w-full px-3 py-1.5 rounded-lg bg-[#0d0f14] border border-[#232938] text-xs text-zinc-200"
            />
            <textarea
              rows={5}
              value={testParamsJson}
              onChange={(e) => setTestParamsJson(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-[#0d0f14] border border-[#232938] text-xs font-mono text-zinc-200"
            />
            <button
              type="submit"
              className="w-full px-3 py-2 rounded-lg bg-zinc-200 hover:bg-white text-zinc-950 text-xs font-medium"
            >
              Execute / Queue Tool
            </button>
          </form>
        </div>
      )}
    </div>
  );
};
