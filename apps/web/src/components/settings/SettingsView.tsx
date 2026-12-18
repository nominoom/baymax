import React, { useEffect, useRef, useState } from 'react';
import {
  Bell,
  Bot,
  Check,
  Cloud,
  Cpu,
  KeyRound,
  LayoutGrid,
  Mic,
  Power,
  RefreshCw,
  Save,
  Server,
  Shield,
  Volume2,
} from 'lucide-react';
import { api } from '../../lib/api';
import { NeuralTtsPlayer } from '../../lib/neuralTtsPlayer';
import { useTelemetry } from '../../context/TelemetryContext';
import type {
  ApiUsageEntry,
  BudgetSummary,
  StartupOverview,
  StartupValidationResult,
  TtsStatus,
  VoiceActivationStatus,
  VoiceDeviceInfo,
} from '../../types';

interface SettingsViewProps {
  onSettingsSaved: () => void;
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  onSettingsSaved,
}) => {
  const {
    workspace,
    setTheme,
    setRefreshIntervalMs,
    editMode,
    setEditMode,
    resetHomeLayout,
    refreshTelemetry,
  } = useTelemetry();
  const [settings, setSettings] = useState<Record<string, any>>({});
  const [cloudKeyInput, setCloudKeyInput] = useState('');
  const [openaiKeyInput, setOpenaiKeyInput] = useState('');
  const [openaiKeyConfigured, setOpenaiKeyConfigured] = useState(false);
  const [openaiTestResult, setOpenaiTestResult] = useState<string | null>(null);
  const [testingOpenai, setTestingOpenai] = useState(false);
  const [openaiTestModel, setOpenaiTestModel] = useState('gpt-5.4-mini');
  const [budgetSummary, setBudgetSummary] = useState<BudgetSummary | null>(null);
  const [usageHistory, setUsageHistory] = useState<ApiUsageEntry[]>([]);
  const [approvedDirsText, setApprovedDirsText] = useState('');
  const [savedBanner, setSavedBanner] = useState(false);
  const [ttsStatus, setTtsStatus] = useState<TtsStatus | null>(null);
  const [ttsBenchLoading, setTtsBenchLoading] = useState(false);
  const [ttsWarmLoading, setTtsWarmLoading] = useState(false);
  const [startupOverview, setStartupOverview] = useState<StartupOverview | null>(null);
  const [startupValidation, setStartupValidation] = useState<StartupValidationResult | null>(null);
  const [startupBanner, setStartupBanner] = useState<string | null>(null);
  const [elevationCmd, setElevationCmd] = useState<string | null>(null);
  const [startupBusy, setStartupBusy] = useState(false);
  const [voiceStatus, setVoiceStatus] = useState<VoiceActivationStatus | null>(null);
  const [voiceDevices, setVoiceDevices] = useState<VoiceDeviceInfo[]>([]);
  const [picovoiceKeyInput, setPicovoiceKeyInput] = useState('');
  const [wakeTestLoading, setWakeTestLoading] = useState(false);
  const [wakeTestResult, setWakeTestResult] = useState<string | null>(null);
  const [calibratingMic, setCalibratingMic] = useState(false);
  const [calibrationResult, setCalibrationResult] = useState<string | null>(null);
  const previewPlayerRef = useRef<NeuralTtsPlayer | null>(null);
  const [confirmStartupAction, setConfirmStartupAction] = useState<{
    kind: 'toggle' | 'restart';
    target: 'baymax_backend' | 'minecraft_server' | 'baymax_frontend';
    enabled?: boolean;
    label: string;
  } | null>(null);

  const loadSettings = async () => {
    // Load Windows Scheduled Task status asynchronously so it never delays Settings UI rendering
    api
      .getStartupStatus()
      .then((startupRes) => {
        if (startupRes) setStartupOverview(startupRes);
      })
      .catch(() => { });

    const [s, budgetRes, ttsRes, voiceRes, devRes] = await Promise.all([
      api.getSettings(),
      api.getBudgetSummary(15).catch(() => null),
      api.getTtsStatus().catch(() => null),
      api.getVoiceStatus().catch(() => null),
      api.getVoiceDevices(false).catch(() => null),
    ]);
    setSettings(s);
    setOpenaiKeyConfigured(Boolean(s.has_openai_api_key));
    if (s.openai_model) setOpenaiTestModel(String(s.openai_model));
    if (Array.isArray(s.approved_directories)) {
      setApprovedDirsText(s.approved_directories.join('\n'));
    }
    if (budgetRes) {
      setBudgetSummary(budgetRes.summary);
      setUsageHistory(budgetRes.recent_usage || []);
    }
    if (ttsRes) {
      setTtsStatus(ttsRes);
    }
    if (voiceRes) {
      setVoiceStatus(voiceRes);
    }
    if (devRes?.devices) {
      setVoiceDevices(devRes.devices);
    }
  };

  useEffect(() => {
    loadSettings();
    const timer = window.setInterval(() => {
      api.getVoiceStatus().then(setVoiceStatus).catch(() => { });
    }, 800);
    return () => {
      window.clearInterval(timer);
      previewPlayerRef.current?.dispose();
      previewPlayerRef.current = null;
    };
  }, []);

  const updateField = (key: string, value: any) => {
    setSettings((prev) => ({ ...prev, [key]: value }));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    const {
      has_cloud_api_key,
      has_openai_api_key,
      has_picovoice_access_key,
      ...cleanUpdates
    } = settings;
    const dirs = approvedDirsText
      .split(/\r?\n/)
      .map((d) => d.trim())
      .filter(Boolean);
    cleanUpdates.approved_directories = dirs;

    if (openaiKeyInput.trim()) {
      await api.saveOpenAIKey(openaiKeyInput.trim());
    }
    if (picovoiceKeyInput.trim()) {
      await api.savePicovoiceKey(picovoiceKeyInput.trim());
    }
    await api.updateSettings(
      cleanUpdates,
      cloudKeyInput.trim() ? cloudKeyInput.trim() : undefined
    );
    setCloudKeyInput('');
    setOpenaiKeyInput('');
    setPicovoiceKeyInput('');
    setSavedBanner(true);
    onSettingsSaved();
    refreshTelemetry();
    loadSettings();
    setTimeout(() => setSavedBanner(false), 3000);
  };

  const handleTestOpenAI = async () => {
    setTestingOpenai(true);
    setOpenaiTestResult(null);
    try {
      if (openaiKeyInput.trim()) {
        await api.saveOpenAIKey(openaiKeyInput.trim());
        setOpenaiKeyInput('');
        setOpenaiKeyConfigured(true);
      }
      const res = await api.testOpenAIConnection(openaiTestModel);
      setOpenaiTestResult(
        res.connected
          ? `Connected to ${res.model} (${res.latency_ms} ms)`
          : `Failed: ${res.error || 'Unknown error'}`
      );
      if (res.budget) setBudgetSummary(res.budget);
      refreshTelemetry();
    } catch (err: any) {
      setOpenaiTestResult(`Error: ${err.message}`);
    } finally {
      setTestingOpenai(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto p-6 lg:p-8 space-y-6">
      <form onSubmit={handleSave} className="space-y-6 max-w-4xl">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#1a263e] pb-5">
          <div>
            <h1 className="text-2xl font-semibold text-slate-100">
              System & AI Configuration
            </h1>
            <p className="text-sm text-slate-400 mt-1">
              Configure local Ollama inference, optional cloud model routing, resource budgets, and privacy policies
            </p>
          </div>
          <button
            type="submit"
            className="px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium flex items-center gap-2 transition self-start"
          >
            <Save className="w-4 h-4" />
            <span>Save All Settings</span>
          </button>
        </div>

        {savedBanner && (
          <div className="p-3 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-xs text-emerald-200 flex items-center gap-2">
            <Check className="w-4 h-4 text-emerald-400" />
            <span>Configuration persisted to SQLite and OS Credential Manager.</span>
          </div>
        )}

        {/* OpenAI / ChatGPT Computer Agent & $10/mo Budget */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Cloud className="w-4 h-4 text-emerald-400" />
              <span>ChatGPT / OpenAI Computer Agent & $10/mo API Budget</span>
            </div>
            <span className="text-[11px] font-mono text-slate-400">
              Default: {settings.selected_model || 'gpt-5.4-mini'}
            </span>
          </div>

          <div className="space-y-2">
            <label className="block text-xs text-slate-400">
              OpenAI API Key (Stored in Windows Credential Manager — never stored in frontend/localStorage)
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="password"
                value={openaiKeyInput}
                onChange={(e) => setOpenaiKeyInput(e.target.value)}
                placeholder={
                  openaiKeyConfigured
                    ? '•••••••••••••••• (Keyring Configured — enter new key to replace)'
                    : 'sk-proj-...'
                }
                className="flex-1 min-w-[220px] px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
              />
              <select
                value={openaiTestModel}
                onChange={(e) => {
                  setOpenaiTestModel(e.target.value);
                  updateField('openai_model', e.target.value);
                  updateField('selected_model', e.target.value);
                }}
                className="px-2.5 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
              >
                <option value="gpt-5.4-mini">gpt-5.4-mini</option>
                <option value="gpt-5.4-nano">gpt-5.4-nano</option>
                <option value="gpt-5.4">gpt-5.4</option>
                <option value="gpt-5.5">gpt-5.5</option>
                <option value="gpt-4.1-mini">gpt-4.1-mini</option>
                <option value="gpt-4.1">gpt-4.1</option>
                <option value="gpt-4o-mini">gpt-4o-mini</option>
                <option value="gpt-4o">gpt-4o</option>
              </select>
              <button
                type="button"
                disabled={testingOpenai}
                onClick={handleTestOpenAI}
                className="px-3 py-2 rounded-lg bg-emerald-600/20 border border-emerald-500/40 hover:bg-emerald-600/30 text-xs text-emerald-200"
              >
                {testingOpenai ? 'Testing...' : 'Test ChatGPT Connection'}
              </button>
              {openaiKeyConfigured && (
                <button
                  type="button"
                  onClick={async () => {
                    await api.saveOpenAIKey('');
                    setOpenaiKeyConfigured(false);
                    setOpenaiTestResult('OpenAI API key removed from OS keyring.');
                    refreshTelemetry();
                  }}
                  className="px-2.5 py-2 rounded-lg bg-red-500/15 border border-red-500/30 text-xs text-red-300"
                >
                  Clear Key
                </button>
              )}
            </div>
            {openaiTestResult && (
              <div className="text-xs font-mono text-slate-300 pt-1">{openaiTestResult}</div>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-4 gap-3 text-xs">
            <div>
              <label className="block text-slate-400 mb-1">Monthly Budget (USD)</label>
              <input
                type="number"
                step="0.5"
                min={1}
                max={200}
                value={settings.monthly_budget_usd ?? 10}
                onChange={(e) => updateField('monthly_budget_usd', Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] font-mono text-slate-200"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">Warning Alert (USD)</label>
              <input
                type="number"
                step="0.5"
                min={0.5}
                max={200}
                value={settings.budget_warning_usd ?? 8}
                onChange={(e) => updateField('budget_warning_usd', Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] font-mono text-slate-200"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">Max Task Steps</label>
              <input
                type="number"
                min={1}
                max={30}
                value={settings.max_task_steps ?? 12}
                onChange={(e) => updateField('max_task_steps', Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] font-mono text-slate-200"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">Max Per-Task Cost ($)</label>
              <input
                type="number"
                step="0.05"
                min={0.05}
                max={5}
                value={settings.max_task_cost_usd ?? 0.5}
                onChange={(e) => updateField('max_task_cost_usd', Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] font-mono text-slate-200"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.hard_budget_cutoff_enabled !== false}
                onChange={(e) => updateField('hard_budget_cutoff_enabled', e.target.checked)}
              />
              <span>Enforce Hard Cutoff at Monthly Limit (Local features remain active)</span>
            </label>
            <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(settings.managed_require_approval)}
                onChange={(e) => updateField('managed_require_approval', e.target.checked)}
              />
              <span>Strict Mode: Require Approval for Managed Actions too</span>
            </label>
            <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.computer_use_enabled !== false}
                onChange={(e) => updateField('computer_use_enabled', e.target.checked)}
              />
              <span>Enable Desktop GUI Control (Screen, Mouse & Keyboard)</span>
            </label>
            <label className="flex items-center gap-2 p-2.5 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.browser_automation_enabled !== false}
                onChange={(e) => updateField('browser_automation_enabled', e.target.checked)}
              />
              <span>Enable Playwright Browser Automation</span>
            </label>
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1">
              Approved Workspaces / Directories (one path per line)
            </label>
            <textarea
              rows={2}
              value={approvedDirsText}
              onChange={(e) => setApprovedDirsText(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
            />
          </div>

          {budgetSummary && (
            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
                <span className="text-slate-200">
                  Monthly Spend: ${Number(budgetSummary.monthly_spent_usd ?? 0).toFixed(4)} / $
                  {Number(budgetSummary.monthly_budget_usd ?? 10).toFixed(2)} ({Number(budgetSummary.percent_used ?? 0)}%)
                </span>
                <span className="text-slate-400">
                  {budgetSummary.request_count ?? 0} calls · {(budgetSummary.tokens?.input ?? 0).toLocaleString()} in /{' '}
                  {(budgetSummary.tokens?.output ?? 0).toLocaleString()} out · {(budgetSummary.tokens?.cache_read ?? 0).toLocaleString()} cached
                  {typeof budgetSummary.cache_hit_rate_percent === 'number'
                    ? ` (${budgetSummary.cache_hit_rate_percent.toFixed(1)}% hit)`
                    : ''}
                </span>
              </div>
              <div className="w-full h-1.5 bg-slate-800 rounded overflow-hidden">
                <div
                  className={`h-full ${budgetSummary.cutoff_reached
                      ? 'bg-red-500'
                      : budgetSummary.warning_reached
                        ? 'bg-amber-400'
                        : 'bg-emerald-500'
                    }`}
                  style={{ width: `${Math.min(100, budgetSummary.percent_used)}%` }}
                />
              </div>
              <p className="text-[11px] text-slate-400">{budgetSummary.disclaimer}</p>
              {usageHistory.length > 0 && (
                <div className="max-h-28 overflow-y-auto pt-1 border-t border-slate-800/80 space-y-1 text-[11px] font-mono text-slate-400">
                  {usageHistory.slice(0, 6).map((u) => (
                    <div key={u.id} className="flex justify-between gap-2">
                      <span>
                        {u.model} [{u.prompt_tier}] · {u.input_tokens}+{u.output_tokens} tok
                      </span>
                      <span className="text-slate-200">${Number(u.estimated_cost_usd ?? 0).toFixed(5)}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Local AI Inference Section (Legacy Ollama Fallback) */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Bot className="w-4 h-4 text-blue-400" />
            <span>Local AI Engine (Ollama)</span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Default Local Model
              </label>
              <input
                type="text"
                value={settings.selected_model || 'qwen3:4b'}
                onChange={(e) => updateField('selected_model', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
              />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Ollama Local API Endpoint
              </label>
              <input
                type="text"
                value={settings.ollama_base_url || 'http://127.0.0.1:11434'}
                onChange={(e) => updateField('ollama_base_url', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
              />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Sampling Temperature ({settings.temperature ?? 0.6})
              </label>
              <input
                type="range"
                min={0}
                max={1.2}
                step={0.1}
                value={settings.temperature ?? 0.6}
                onChange={(e) =>
                  updateField('temperature', parseFloat(e.target.value))
                }
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Model Keep-Alive Duration
              </label>
              <select
                value={settings.ollama_keep_alive || '10m'}
                onChange={(e) => updateField('ollama_keep_alive', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="5m">5 Minutes (Low Idle RAM)</option>
                <option value="10m">10 Minutes (Balanced)</option>
                <option value="30m">30 Minutes</option>
                <option value="0s">Unload Immediately After Response</option>
              </select>
            </div>
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1">
              Home Status Greeting
            </label>
            <input
              type="text"
              value={settings.home_greeting || 'Hello. I am Baymax, your personal AI assistant.'}
              onChange={(e) => updateField('home_greeting', e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200 mb-3"
            />
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1">
              Global System Prompt
            </label>
            <textarea
              rows={3}
              value={settings.system_prompt || ''}
              onChange={(e) => updateField('system_prompt', e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
            />
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1">
              Core Profile (Static Context: who you are, school, standing preferences)
            </label>
            <textarea
              rows={3}
              value={settings.core_profile || ''}
              onChange={(e) => updateField('core_profile', e.target.value)}
              placeholder="e.g. Name, university/major, classes, standing preferences (kept static for prompt caching)..."
              className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
            />
          </div>
        </div>

        {/* Cloud Inference & Routing */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Cloud className="w-4 h-4 text-indigo-400" />
              <span>Optional Cloud Inference & Model Routing</span>
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(settings.cloud_provider_enabled)}
                onChange={(e) =>
                  updateField('cloud_provider_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Enable Cloud Fallback</span>
            </label>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Routine Summaries & Briefings
              </label>
              <select
                value={settings.route_summaries || 'local'}
                onChange={(e) => updateField('route_summaries', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="local">Local Ollama Model</option>
                <option value="cloud">Cloud Model (Requires Opt-in)</option>
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Complex Multi-Step Reasoning
              </label>
              <select
                value={settings.route_complex_reasoning || 'local'}
                onChange={(e) =>
                  updateField('route_complex_reasoning', e.target.value)
                }
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="local">Local Ollama Model</option>
                <option value="cloud">Cloud Model (Requires Opt-in)</option>
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Daily Cloud Request Limit
              </label>
              <input
                type="number"
                value={settings.cloud_daily_request_limit ?? 50}
                onChange={(e) =>
                  updateField('cloud_daily_request_limit', Number(e.target.value))
                }
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1">
              Cloud API Key (Stored in Windows Credential Manager — Never in plaintext files)
            </label>
            <div className="flex items-center gap-3">
              <input
                type="password"
                value={cloudKeyInput}
                onChange={(e) => setCloudKeyInput(e.target.value)}
                placeholder={
                  settings.has_cloud_api_key
                    ? '•••••••••••••••• (Stored in OS Keyring — enter new key to replace)'
                    : 'Enter optional Gemini / OpenAI API key'
                }
                className="flex-1 px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
              {settings.has_cloud_api_key && (
                <span className="text-xs text-emerald-400 flex items-center gap-1 shrink-0">
                  <KeyRound className="w-3.5 h-3.5" /> Key Stored
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Hardware Resource Budgets */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Cpu className="w-4 h-4 text-emerald-400" />
            <span>Resource Limits (HP EliteBook i5-1145G7 / Co-hosted Services)</span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                CPU Utilization Ceiling (%)
              </label>
              <input
                type="number"
                min={25}
                max={100}
                value={settings.cpu_limit_percent ?? 75}
                onChange={(e) =>
                  updateField('cpu_limit_percent', Number(e.target.value))
                }
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                AI Memory Budget (MB)
              </label>
              <input
                type="number"
                min={2048}
                max={16384}
                step={512}
                value={settings.memory_limit_mb ?? 4096}
                onChange={(e) =>
                  updateField('memory_limit_mb', Number(e.target.value))
                }
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
          </div>
        </div>

        {/* Privacy, Voice & Remote Security */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Shield className="w-4 h-4 text-purple-400" />
            <span>Memory Policy, Voice Subsystem & Remote Access</span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(settings.auto_extract_memory_candidates)}
                onChange={(e) =>
                  updateField('auto_extract_memory_candidates', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Propose candidate memories from conversations for approval</span>
            </label>

            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] flex items-center justify-between gap-3">
              <div>
                <div className="text-slate-200">Local API Session Cookie Timeout (min)</div>
                <div className="text-[11px] text-slate-500">
                  Per-install token auth is always enforced (HttpOnly, SameSite=Strict)
                </div>
              </div>
              <input
                type="number"
                min={15}
                max={10080}
                step={15}
                value={settings.session_timeout_minutes ?? 480}
                onChange={(e) =>
                  updateField('session_timeout_minutes', Math.max(15, Number(e.target.value) || 480))
                }
                className="w-24 px-2.5 py-1 rounded bg-[#101827] border border-[#1e2b45] text-xs font-mono text-slate-200"
              />
            </div>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.stt_enabled !== false}
                onChange={(e) => updateField('stt_enabled', e.target.checked)}
                className="rounded bg-slate-900 border-slate-700"
              />
              <span className="flex items-center gap-1.5">
                <Mic className="w-3.5 h-3.5 text-blue-400" /> Enable Local Push-to-Talk Speech Recognition (Whisper)
              </span>
            </label>

            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] flex items-center justify-between gap-3">
              <span className="text-slate-300">Whisper CPU Model Size</span>
              <select
                value={settings.stt_model_size || 'distil-small.en'}
                onChange={(e) => updateField('stt_model_size', e.target.value)}
                className="bg-[#101827] border border-[#1e2b45] rounded px-2.5 py-1 text-xs font-mono text-slate-200"
              >
                <option value="distil-small.en">distil-small.en (Smart & Clear, Recommended)</option>
                <option value="base.en">base.en (~145 MB, Fast Balanced ~0.8s)</option>
                <option value="small.en">small.en (~460 MB, Max Local Accuracy)</option>
                <option value="tiny.en">tiny.en (~75 MB, Fastest Legacy)</option>
              </select>
            </div>
          </div>
        </div>

        {/* Voice Activation & Local Wake Word */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Mic className="w-4 h-4 text-emerald-400" />
              <span>Voice Activation & Local Wake Word ("Hey Baymax")</span>
            </div>
            <div className="flex items-center gap-3 text-[11px] font-mono text-slate-400">
              <span>State: {voiceStatus?.state || 'standby'}</span>
              <span>Owner: {voiceStatus?.capture_owner || 'none'}</span>
              <span
                className={`px-2 py-0.5 rounded border ${voiceStatus?.vad_active
                    ? 'border-emerald-500/50 text-emerald-300'
                    : 'border-[#1e2b45] text-slate-400'
                  }`}
              >
                VAD: {voiceStatus?.vad_active ? 'Speech Active' : `Idle (${((voiceStatus?.live_rms || 0) * 100).toFixed(1)}%)`}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.voice_wake_word_enabled !== false}
                onChange={(e) =>
                  updateField('voice_wake_word_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Enable Hands-Free Wake Word</span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.voice_continuous_mode !== false}
                onChange={(e) =>
                  updateField('voice_continuous_mode', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Continuous Follow-Up Mode</span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.voice_interruption_enabled !== false}
                onChange={(e) =>
                  updateField('voice_interruption_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Allow Voice Interruption & Barge-In</span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.voice_echo_suppression !== false}
                onChange={(e) =>
                  updateField('voice_echo_suppression', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Playback Self-Echo Suppression</span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(settings.voice_wake_muted)}
                onChange={(e) =>
                  updateField('voice_wake_muted', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Mute Wake Microphone Temporarily</span>
            </label>

            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] flex items-center justify-between gap-2">
              <span className="text-slate-400">Follow-Up Window (s)</span>
              <input
                type="number"
                min={5}
                max={60}
                value={settings.voice_followup_seconds ?? 15}
                onChange={(e) =>
                  updateField('voice_followup_seconds', Number(e.target.value))
                }
                className="w-20 bg-[#101827] border border-[#1e2b45] rounded px-2 py-1 text-xs font-mono text-slate-200"
              />
            </div>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.voice_noise_filter_enabled !== false}
                onChange={(e) =>
                  updateField('voice_noise_filter_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>High-Pass Noise Filter (80 Hz)</span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(settings.voice_allow_destructive_approvals)}
                onChange={(e) =>
                  updateField('voice_allow_destructive_approvals', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Allow Voice Approval for Destructive Actions (off by default)</span>
            </label>
          </div>

          {/* Rolling p50 / p95 Voice Pipeline Latency Metrics */}
          {(voiceStatus as any)?.latency_percentiles && (
            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] space-y-2">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Voice Pipeline Latency (Rolling p50 / p95 ms)
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2 text-[11px] font-mono">
                {[
                  ['time_to_first_audio_ms', 'First Audio'],
                  ['endpointing_ms', 'Endpoint'],
                  ['stt_ms', 'STT'],
                  ['router_ms', 'Router'],
                  ['ai_ttft_ms', 'Model TTFT'],
                  ['tool_ms', 'Tools'],
                  ['tts_first_audio_ms', 'TTS Chunk'],
                ].map(([key, label]) => {
                  const stat = (voiceStatus as any).latency_percentiles?.[key];
                  return (
                    <div key={key} className="p-2 rounded bg-[#101827] border border-[#1c2942]">
                      <div className="text-[10px] text-slate-400">{label}</div>
                      <div className="text-slate-200 mt-0.5">
                        {stat?.p50 != null ? `${stat.p50} / ${stat.p95}` : '—'}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Voice Personality & Conversation Timing */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
            <div>
              <label className="block text-slate-400 mb-1">Response Detail (Voice)</label>
              <select
                value={settings.voice_response_detail || 'brief'}
                onChange={(e) => updateField('voice_response_detail', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 font-mono"
              >
                <option value="brief">Brief (1–3 sentences default)</option>
                <option value="balanced">Balanced (3–5 sentences)</option>
                <option value="detailed">Detailed (Conversational depth)</option>
              </select>
            </div>

            <div>
              <label className="block text-slate-400 mb-1">Speech Style</label>
              <select
                value={settings.voice_speech_style || 'natural'}
                onChange={(e) => updateField('voice_speech_style', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 font-mono"
              >
                <option value="natural">Natural (Default)</option>
                <option value="professional">Professional</option>
                <option value="friendly">Friendly</option>
              </select>
            </div>

            <div>
              <label className="block text-slate-400 mb-1">
                End-of-Speech Pause ({settings.voice_end_silence_ms ?? 520} ms)
              </label>
              <input
                type="range"
                min={300}
                max={1500}
                step={40}
                value={settings.voice_end_silence_ms ?? 520}
                onChange={(e) =>
                  updateField('voice_end_silence_ms', Number(e.target.value))
                }
                className="w-full mt-2"
              />
            </div>

            <div>
              <label className="block text-slate-400 mb-1">
                Interruption Sensitivity ({Number(settings.voice_interruption_sensitivity ?? 0.65).toFixed(2)})
              </label>
              <input
                type="range"
                min={0.15}
                max={0.95}
                step={0.05}
                value={settings.voice_interruption_sensitivity ?? 0.65}
                onChange={(e) =>
                  updateField('voice_interruption_sensitivity', Number(e.target.value))
                }
                className="w-full mt-2"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
            <div>
              <label className="block text-slate-400 mb-1">Wake-Word Engine</label>
              <select
                value={settings.voice_wake_engine || 'sherpa_onnx'}
                onChange={(e) => updateField('voice_wake_engine', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 font-mono"
              >
                <option value="sherpa_onnx">sherpa-onnx KWS (Offline Default)</option>
                <option value="porcupine">Picovoice Porcupine (Requires .ppn + Key)</option>
                <option value="openwakeword">openWakeWord (Requires .onnx Model)</option>
              </select>
            </div>

            <div>
              <label className="block text-slate-400 mb-1">
                Wake Phrase{' '}
                {settings.voice_wake_engine &&
                  settings.voice_wake_engine !== 'sherpa_onnx'
                  ? '(Fixed to custom model)'
                  : ''}
              </label>
              <input
                type="text"
                value={settings.voice_wake_phrase || 'Hey Baymax'}
                disabled={
                  Boolean(settings.voice_wake_engine) &&
                  settings.voice_wake_engine !== 'sherpa_onnx'
                }
                onChange={(e) => updateField('voice_wake_phrase', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 disabled:opacity-50"
              />
            </div>

            <div>
              <label className="block text-slate-400 mb-1">
                Detection Sensitivity ({Number(settings.voice_wake_sensitivity ?? 0.6).toFixed(2)})
              </label>
              <input
                type="range"
                min={0.15}
                max={0.95}
                step={0.05}
                value={settings.voice_wake_sensitivity ?? 0.6}
                onChange={(e) =>
                  updateField('voice_wake_sensitivity', Number(e.target.value))
                }
                className="w-full mt-2"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs items-end">
            <div>
              <label className="block text-slate-400 mb-1">
                Microphone Input Gain ({Number(settings.voice_mic_gain ?? 1.0).toFixed(2)}x)
              </label>
              <input
                type="range"
                min={0.5}
                max={2.5}
                step={0.1}
                value={settings.voice_mic_gain ?? 1.0}
                onChange={(e) =>
                  updateField('voice_mic_gain', Number(e.target.value))
                }
                className="w-full mt-2"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">Microphone Input Device</label>
              <div className="flex items-center gap-2">
                <select
                  value={settings.voice_microphone_device || 'default'}
                  onChange={(e) =>
                    updateField('voice_microphone_device', e.target.value)
                  }
                  className="flex-1 px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 font-mono"
                >
                  <option value="default">System Default Microphone</option>
                  {voiceDevices.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.label} ({d.default_samplerate} Hz)
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={async () => {
                    const res = await api.getVoiceDevices(true).catch(() => null);
                    if (res?.devices) setVoiceDevices(res.devices);
                  }}
                  className="px-3 py-2 rounded-lg os-btn text-xs"
                >
                  Refresh
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={wakeTestLoading}
                onClick={async () => {
                  setWakeTestLoading(true);
                  setWakeTestResult(null);
                  try {
                    const res = await api.testWakeWord(settings.voice_wake_phrase || 'Hey Baymax');
                    setWakeTestResult(res.message);
                  } catch (err: any) {
                    setWakeTestResult(err?.message || 'Wake-word self-test failed.');
                  } finally {
                    setWakeTestLoading(false);
                  }
                }}
                className="px-3 py-2 rounded-lg bg-emerald-600/25 border border-emerald-500/40 hover:bg-emerald-600/35 text-xs text-emerald-200"
              >
                {wakeTestLoading ? 'Testing Wake Word...' : 'Test Wake-Word Detection'}
              </button>
              <button
                type="button"
                disabled={calibratingMic}
                onClick={async () => {
                  setCalibratingMic(true);
                  setCalibrationResult(null);
                  try {
                    const cal = await api.calibrateVoice(1.2);
                    setCalibrationResult(
                      `Ambient: ${(cal.ambient_noise_rms * 100).toFixed(2)}% | Peak: ${(cal.peak_rms * 100).toFixed(2)}% | Recommended Gain: ${cal.recommended_mic_gain}x`
                    );
                  } catch (err: any) {
                    setCalibrationResult(err?.message || 'Calibration failed.');
                  } finally {
                    setCalibratingMic(false);
                  }
                }}
                className="px-3 py-2 rounded-lg os-btn text-xs"
              >
                {calibratingMic ? 'Calibrating...' : 'Calibrate Mic'}
              </button>
              {voiceStatus?.active_device_name && (
                <span className="text-[11px] font-mono text-slate-400 truncate max-w-xs">
                  Mic: {voiceStatus.active_device_name}
                </span>
              )}
            </div>
          </div>

          {/* Developer Voice Latency & Confidence Diagnostics */}
          {voiceStatus?.latency_metrics && (
            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] text-[11px] font-mono text-slate-300 space-y-1.5">
              <div className="text-slate-400 uppercase tracking-wider text-[10px]">
                Developer Latency & Calibration Diagnostics
              </div>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <span>KWS: {voiceStatus.latency_metrics.wake_detect_ms ?? '—'} ms</span>
                <span>VAD End: {voiceStatus.latency_metrics.vad_end_ms ?? 520} ms</span>
                <span>STT: {voiceStatus.latency_metrics.stt_ms ?? '—'} ms</span>
                <span>AI TTFT: {voiceStatus.latency_metrics.ai_ttft_ms ?? '—'} ms</span>
                <span>Tools: {voiceStatus.latency_metrics.tool_ms ?? '—'} ms</span>
                <span>TTS 1st Audio: {voiceStatus.latency_metrics.tts_first_audio_ms ?? '—'} ms</span>
                <span>Audio Buf: {voiceStatus.latency_metrics.audio_buffer_ms ?? 20} ms</span>
                <span>Barge-In: {voiceStatus.latency_metrics.barge_in_latency_ms ?? '—'} ms</span>
                <span>E2E: {voiceStatus.latency_metrics.last_e2e_ms ?? '—'} ms</span>
              </div>
              {voiceStatus.calibration && (
                <div className="text-slate-400">
                  Noise Floor: {(voiceStatus.calibration.ambient_noise_rms * 100).toFixed(2)}% · Peak Speech:{' '}
                  {(voiceStatus.calibration.peak_speech_rms * 100).toFixed(2)}% · Recent Detections:{' '}
                  {voiceStatus.calibration.recent_detections.length}
                </div>
              )}
              {calibrationResult && (
                <div className="text-emerald-300">{calibrationResult}</div>
              )}
            </div>
          )}

          {/* Engine Notes & Optional Model File Setup (Honest capabilities disclosure) */}
          {voiceStatus?.engines_catalog && (
            <div className="text-[11px] text-slate-400 border-t border-[#1c2942] pt-3 space-y-2">
              {voiceStatus.engines_catalog
                .filter((e) => e.id === (settings.voice_wake_engine || 'sherpa_onnx'))
                .map((e) => (
                  <div key={e.id} className="space-y-1">
                    <div className="text-slate-300 font-medium">
                      {e.name} — {e.license}
                    </div>
                    <div>{e.notes}</div>
                  </div>
                ))}

              {(settings.voice_wake_engine === 'porcupine' ||
                settings.voice_wake_engine === 'openwakeword') && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
                    <div>
                      <label className="block text-slate-400 mb-1">
                        Custom Wake Model File ({settings.voice_wake_engine === 'porcupine' ? '.ppn' : '.onnx'})
                      </label>
                      <input
                        type="text"
                        value={settings.voice_wake_model_path || ''}
                        placeholder={
                          settings.voice_wake_engine === 'porcupine'
                            ? 'C:\\Baymax\\data\\models\\wakeword\\hey-baymax.ppn'
                            : 'C:\\Baymax\\data\\models\\wakeword\\hey_baymax.onnx'
                        }
                        onChange={(e) => updateField('voice_wake_model_path', e.target.value)}
                        className="w-full px-3 py-1.5 rounded bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
                      />
                    </div>
                    {settings.voice_wake_engine === 'porcupine' && (
                      <div>
                        <label className="block text-slate-400 mb-1">
                          Picovoice AccessKey {settings.has_picovoice_access_key ? '(Configured)' : ''}
                        </label>
                        <input
                          type="password"
                          value={picovoiceKeyInput}
                          placeholder="Paste Picovoice AccessKey (stored in Credential Manager)"
                          onChange={(e) => setPicovoiceKeyInput(e.target.value)}
                          className="w-full px-3 py-1.5 rounded bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
                        />
                      </div>
                    )}
                  </div>
                )}

              {wakeTestResult && (
                <div className="text-emerald-300 font-mono">{wakeTestResult}</div>
              )}
              {voiceStatus.last_error && (
                <div className="text-amber-300 font-mono">{voiceStatus.last_error}</div>
              )}
            </div>
          )}
        </div>

        {/* Local Real-Time Neural TTS (Kokoro 82M + Piper Fallback) */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Volume2 className="w-4 h-4 text-emerald-400" />
              <span>Real-Time Neural TTS (Kokoro 82M & Piper Fallback — 24 kHz PCM16)</span>
            </div>
            <span className="text-[11px] font-mono text-slate-400">
              {ttsStatus
                ? `Loaded: ${ttsStatus.loaded_engine}${ttsStatus.fallback_active ? ' (Piper fallback)' : ''}`
                : 'Local CPU'}
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.tts_enabled !== false}
                onChange={(e) => updateField('tts_enabled', e.target.checked)}
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Enable Local Neural Text-to-Speech</span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.tts_auto_speak !== false}
                onChange={(e) => updateField('tts_auto_speak', e.target.checked)}
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Stream spoken audio live during assistant responses</span>
            </label>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-4 gap-3 text-xs">
            <div>
              <label className="block text-slate-400 mb-1">TTS Engine Mode</label>
              <select
                value={settings.tts_engine || 'auto'}
                onChange={(e) => updateField('tts_engine', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 font-mono"
              >
                <option value="auto">Auto (Kokoro 82M → Piper)</option>
                <option value="kokoro">Kokoro 82M (ONNX CPU)</option>
                <option value="piper">Piper (Lightweight Fallback)</option>
                <option value="browser">Browser SpeechSynthesis</option>
              </select>
            </div>

            <div>
              <label className="block text-slate-400 mb-1">Kokoro Voice (Feminine Recommended)</label>
              <select
                value={settings.tts_voice || 'af_nova'}
                onChange={(e) => updateField('tts_voice', e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-slate-200 font-mono"
              >
                {(ttsStatus?.voices && ttsStatus.voices.length > 0
                  ? ttsStatus.voices
                  : [
                    'af_nova',
                    'af_bella',
                    'af_heart',
                    'af_sarah',
                    'af_sky',
                    'af_alloy',
                    'af_nicole',
                    'bf_emma',
                    'am_michael',
                  ]
                ).map((v) => (
                  <option key={v} value={v}>
                    {v === 'af_nova'
                      ? 'af_nova (Soft Feminine Default)'
                      : v === 'af_bella'
                        ? 'af_bella (Warm Feminine)'
                        : v === 'af_heart'
                          ? 'af_heart (Gentle Expressive)'
                          : v === 'af_sky'
                            ? 'af_sky (Bright Feminine)'
                            : v === 'af_sarah'
                              ? 'af_sarah (Calm Feminine)'
                              : v}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-slate-400 mb-1">
                Speaking Speed ({Number(settings.tts_speed ?? 1.04).toFixed(2)}x)
              </label>
              <input
                type="range"
                min={0.75}
                max={1.35}
                step={0.05}
                value={settings.tts_speed ?? 1.04}
                onChange={(e) => updateField('tts_speed', parseFloat(e.target.value))}
                className="w-full mt-2"
              />
            </div>

            <div>
              <label className="block text-slate-400 mb-1">
                Expressiveness ({Number(settings.tts_expressiveness ?? 0.62).toFixed(2)})
              </label>
              <input
                type="range"
                min={0.0}
                max={1.0}
                step={0.05}
                value={settings.tts_expressiveness ?? 0.62}
                onChange={(e) => updateField('tts_expressiveness', parseFloat(e.target.value))}
                className="w-full mt-2"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-4 gap-3 text-xs items-end">
            <div>
              <label className="block text-slate-400 mb-1">
                Pitch / Timbre Warmth ({Number(settings.tts_pitch ?? 1.0).toFixed(2)})
              </label>
              <input
                type="range"
                min={0.88}
                max={1.15}
                step={0.02}
                value={settings.tts_pitch ?? 1.0}
                onChange={(e) => updateField('tts_pitch', parseFloat(e.target.value))}
                className="w-full mt-2"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">
                Output Volume ({Math.round(Number(settings.tts_volume ?? 1.0) * 100)}%)
              </label>
              <input
                type="range"
                min={0.1}
                max={1.5}
                step={0.05}
                value={settings.tts_volume ?? 1.0}
                onChange={(e) => updateField('tts_volume', parseFloat(e.target.value))}
                className="w-full mt-2"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">ONNX CPU Thread Cap (MC-safe)</label>
              <input
                type="number"
                min={1}
                max={8}
                value={settings.tts_cpu_threads ?? 4}
                onChange={(e) => updateField('tts_cpu_threads', Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] font-mono text-slate-200"
              />
            </div>
            <div>
              <label className="block text-slate-400 mb-1">Auto-Fallback RTF Limit</label>
              <input
                type="number"
                step={0.05}
                min={0.6}
                max={2.0}
                value={settings.tts_fallback_rtf_threshold ?? 1.15}
                onChange={(e) => updateField('tts_fallback_rtf_threshold', Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] font-mono text-slate-200"
              />
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={async () => {
                if (!previewPlayerRef.current) {
                  previewPlayerRef.current = new NeuralTtsPlayer();
                }
                const player = previewPlayerRef.current;
                player.setVolume(Number(settings.tts_volume ?? 1.0));
                await player.speakText(
                  "Everything looks stable. TPS is holding around 20, and I haven't noticed any major issues.",
                  {
                    voice: settings.tts_voice || 'af_nova',
                    speed: Number(settings.tts_speed ?? 1.04),
                    pitch: Number(settings.tts_pitch ?? 1.0),
                    expressiveness: Number(settings.tts_expressiveness ?? 0.62),
                    engine: settings.tts_engine || 'auto',
                  }
                );
              }}
              className="px-3 py-2 rounded-lg bg-emerald-600/20 border border-emerald-500/40 hover:bg-emerald-600/30 text-xs text-emerald-200"
            >
              Preview Voice
            </button>
            <button
              type="button"
              disabled={ttsWarmLoading}
              onClick={async () => {
                setTtsWarmLoading(true);
                try {
                  await api.warmupTts();
                  const s = await api.getTtsStatus();
                  setTtsStatus(s);
                } finally {
                  setTtsWarmLoading(false);
                }
              }}
              className="px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs text-slate-200"
            >
              {ttsWarmLoading ? 'Warming...' : 'Warm Up'}
            </button>
            <button
              type="button"
              disabled={ttsBenchLoading}
              onClick={async () => {
                setTtsBenchLoading(true);
                try {
                  await api.benchmarkTts();
                  const s = await api.getTtsStatus();
                  setTtsStatus(s);
                } finally {
                  setTtsBenchLoading(false);
                }
              }}
              className="px-3 py-2 rounded-lg bg-indigo-600/25 border border-indigo-500/40 hover:bg-indigo-600/35 text-xs text-indigo-200"
            >
              {ttsBenchLoading ? 'Benchmarking...' : 'Run Benchmark'}
            </button>
          </div>

          {ttsStatus?.benchmark && (
            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] text-[11px] font-mono text-slate-300 space-y-1">
              {ttsStatus.benchmark.kokoro && (
                <div>
                  Kokoro 82M ({ttsStatus.benchmark.kokoro.voice}): 1st phrase{' '}
                  {ttsStatus.benchmark.kokoro.first_audio_latency_ms} ms · warm{' '}
                  {ttsStatus.benchmark.kokoro.second_phrase_ms} ms · RTF{' '}
                  {ttsStatus.benchmark.kokoro.avg_rtf} · RAM {ttsStatus.benchmark.kokoro.ram_mb} MB · CPU{' '}
                  {ttsStatus.benchmark.kokoro.process_cpu_percent}%
                </div>
              )}
              {ttsStatus.benchmark.piper && (
                <div className="text-slate-400">
                  Piper ({ttsStatus.benchmark.piper.voice}): {ttsStatus.benchmark.piper.synth_ms} ms · RTF{' '}
                  {ttsStatus.benchmark.piper.rtf} · RAM {ttsStatus.benchmark.piper.ram_mb} MB
                </div>
              )}
            </div>
          )}
        </div>

        {/* Proactive Notifications & Quiet Hours */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Bell className="w-4 h-4 text-amber-400" />
            <span>Proactive Notifications & Quiet Hours</span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-slate-300">
            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={settings.notifications_enabled !== false}
                onChange={(e) =>
                  updateField('notifications_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Enable Notification Center alerts</span>
            </label>

            <div className="flex items-center justify-between gap-2 p-3 rounded-lg bg-[#090d16] border border-[#1a263e]">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(settings.notifications_browser_enabled)}
                  onChange={async (e) => {
                    const checked = e.target.checked;
                    if (
                      checked &&
                      typeof Notification !== 'undefined' &&
                      Notification.permission === 'default'
                    ) {
                      await Notification.requestPermission();
                    }
                    updateField('notifications_browser_enabled', checked);
                  }}
                  className="rounded bg-slate-900 border-slate-700"
                />
                <span>Browser OS popups</span>
              </label>
              <span className="text-[10px] font-mono text-slate-500">
                {typeof Notification !== 'undefined'
                  ? Notification.permission
                  : 'unsupported'}
              </span>
            </div>

            <label className="flex items-center gap-2.5 p-3 rounded-lg bg-[#090d16] border border-[#1a263e] cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(settings.notifications_quiet_hours_enabled)}
                onChange={(e) =>
                  updateField('notifications_quiet_hours_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Enable Quiet Hours (America/Detroit)</span>
            </label>

            <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] flex items-center gap-2">
              <span className="text-slate-400">Quiet Window:</span>
              <input
                type="time"
                value={settings.notifications_quiet_start || '22:00'}
                onChange={(e) =>
                  updateField('notifications_quiet_start', e.target.value)
                }
                className="bg-[#101827] border border-[#1e2b45] rounded px-2 py-0.5 text-xs text-slate-200"
              />
              <span>to</span>
              <input
                type="time"
                value={settings.notifications_quiet_end || '07:00'}
                onChange={(e) =>
                  updateField('notifications_quiet_end', e.target.value)
                }
                className="bg-[#101827] border border-[#1e2b45] rounded px-2 py-0.5 text-xs text-slate-200"
              />
            </div>
          </div>
        </div>

        {/* Workspace Layout & Telemetry Stream Settings */}
        <div className="p-5 rounded-xl bg-[#101827] border border-[#1c2942] space-y-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <LayoutGrid className="w-4 h-4 text-slate-300" />
            <span>Home Layout, Appearance & Refresh Rate</span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
            <div>
              <label className="block text-xs text-slate-400 mb-1">Theme</label>
              <select
                value={workspace.theme}
                onChange={(e) => setTheme(e.target.value as 'light' | 'dark')}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="light">Light Silver-Gray (Default)</option>
                <option value="dark">Minimalist Monochrome Dark</option>
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">Telemetry Interval</label>
              <select
                value={workspace.refreshIntervalMs}
                onChange={(e) => setRefreshIntervalMs(Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value={2000}>2 seconds</option>
                <option value={3000}>3 seconds (Recommended)</option>
                <option value={5000}>5 seconds</option>
                <option value={10000}>10 seconds</option>
                <option value={30000}>30 seconds</option>
              </select>
            </div>
            <div className="flex items-end gap-2">
              <button
                type="button"
                onClick={() => setEditMode(!editMode)}
                className="px-3 py-2 rounded-lg os-btn text-xs"
              >
                {editMode ? 'Exit Edit Layout' : 'Enable Edit Layout'}
              </button>
              <button
                type="button"
                onClick={resetHomeLayout}
                className="px-3 py-2 rounded-lg os-btn text-xs"
              >
                Reset Home Modules
              </button>
            </div>
          </div>
        </div>

        {/* Windows Startup, Minecraft Service & Crash Recovery */}
        <div className="pt-6 border-t border-[#1c2942] space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Server className="w-4 h-4 text-emerald-400" />
              <span>Windows Startup & Service Lifecycle</span>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <button
                type="button"
                disabled={startupBusy}
                onClick={async () => {
                  setStartupBusy(true);
                  setStartupBanner(null);
                  try {
                    const res = await api.validateStartupTasks();
                    setStartupValidation(res);
                    setStartupBanner(
                      res.valid
                        ? 'Startup paths and Task Scheduler XML definitions validated.'
                        : 'Validation detected missing paths or XML errors.'
                    );
                  } catch (err: any) {
                    setStartupBanner(err?.message || 'Validation failed.');
                  } finally {
                    setStartupBusy(false);
                  }
                }}
                className="px-3 py-1.5 rounded-lg os-btn text-xs"
              >
                Validate Startup Paths & Tasks
              </button>
              <button
                type="button"
                disabled={startupBusy}
                onClick={async () => {
                  setStartupBusy(true);
                  try {
                    const fresh = await api.getStartupStatus();
                    setStartupOverview(fresh);
                  } finally {
                    setStartupBusy(false);
                  }
                }}
                className="px-2.5 py-1.5 rounded-lg os-btn text-xs inline-flex items-center gap-1"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <span>Refresh</span>
              </button>
            </div>
          </div>

          {startupBanner && (
            <div className="text-xs text-slate-300 border-l-2 border-emerald-500/60 pl-3 py-1">
              {startupBanner}
            </div>
          )}

          {elevationCmd && (
            <div className="p-3 rounded-lg bg-[#090d16] border border-amber-500/30 text-xs text-amber-200 space-y-1.5">
              <div className="font-medium">
                Administrator approval required for boot-level Windows Task Scheduler registration:
              </div>
              <pre className="text-[11px] font-mono text-slate-300 overflow-x-auto select-all">
                {elevationCmd}
              </pre>
            </div>
          )}

          {confirmStartupAction && (
            <div className="p-3 rounded-lg bg-[#090d16] border border-sky-500/40 text-xs text-slate-200 flex flex-wrap items-center justify-between gap-3">
              <span>{confirmStartupAction.label}</span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={startupBusy}
                  onClick={async () => {
                    const pending = confirmStartupAction;
                    setStartupBusy(true);
                    setStartupBanner(null);
                    setElevationCmd(null);
                    try {
                      if (pending.kind === 'toggle') {
                        const res = await api.configureStartupTask(
                          pending.target,
                          Boolean(pending.enabled),
                          true
                        );
                        if (res.requires_elevation && res.elevated_command) {
                          setElevationCmd(res.elevated_command);
                          setStartupBanner(
                            'Windows boot task requires Administrator UAC elevation — run the command shown above.'
                          );
                        } else {
                          setStartupBanner(
                            `Updated ${pending.target} autostart (${pending.enabled ? 'enabled' : 'disabled'}).`
                          );
                        }
                      } else {
                        const res = await api.restartService(pending.target, true);
                        setStartupBanner(
                          res.message || `Service ${pending.target}: ${res.status}`
                        );
                      }
                      const fresh = await api.getStartupStatus().catch(() => null);
                      if (fresh) setStartupOverview(fresh);
                    } catch (err: any) {
                      setStartupBanner(err?.message || 'Service operation failed.');
                    } finally {
                      setConfirmStartupAction(null);
                      setStartupBusy(false);
                    }
                  }}
                  className="px-3 py-1 rounded bg-emerald-600/30 border border-emerald-500/40 text-emerald-200 hover:bg-emerald-600/40"
                >
                  Confirm
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmStartupAction(null)}
                  className="px-3 py-1 rounded os-btn"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}

          {/* Hairline summary row */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6 border-t border-b border-[#1c2942] py-4 text-xs">
            {/* Baymax Backend */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-slate-200">Baymax Backend</span>
                <span className="font-mono text-[11px] text-emerald-400">
                  {startupOverview?.services.baymax_backend.running
                    ? `PID ${startupOverview.services.baymax_backend.pid}`
                    : 'Stopped'}
                </span>
              </div>
              <div className="text-[11px] text-slate-400 font-mono">
                Task: {startupOverview?.services.baymax_backend.task_status.registered
                  ? startupOverview.services.baymax_backend.task_status.state
                  : 'Not Registered'}
                {' · '}
                Port {startupOverview?.services.baymax_backend.port ?? 8420}
              </div>
              <div className="flex items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() =>
                    setConfirmStartupAction({
                      kind: 'toggle',
                      target: 'baymax_backend',
                      enabled: !startupOverview?.preferences.autostart_baymax_enabled,
                      label: `${startupOverview?.preferences.autostart_baymax_enabled
                          ? 'Disable'
                          : 'Enable'
                        } Windows Task Scheduler boot startup for Baymax Backend?`,
                    })
                  }
                  className="px-2.5 py-1 rounded os-btn text-[11px] inline-flex items-center gap-1"
                >
                  <Power className="w-3 h-3" />
                  <span>
                    {startupOverview?.preferences.autostart_baymax_enabled
                      ? 'Disable Boot'
                      : 'Enable Boot'}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setConfirmStartupAction({
                      kind: 'restart',
                      target: 'baymax_backend',
                      label: 'Restart Baymax Backend process?',
                    })
                  }
                  className="px-2.5 py-1 rounded os-btn text-[11px]"
                >
                  Restart
                </button>
              </div>
            </div>

            {/* Minecraft Server */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-slate-200">Minecraft Server</span>
                <span
                  className={`font-mono text-[11px] ${startupOverview?.services.minecraft_server.running
                      ? 'text-emerald-400'
                      : 'text-slate-400'
                    }`}
                >
                  {startupOverview?.services.minecraft_server.running
                    ? `PID ${startupOverview.services.minecraft_server.pid}`
                    : startupOverview?.services.minecraft_server.intentionally_stopped
                      ? 'Stopped (Intentional)'
                      : 'Offline'}
                </span>
              </div>
              <div className="text-[11px] text-slate-400 font-mono">
                JVM: {startupOverview?.environment.minecraft_xms_mb ?? 4096}M–
                {startupOverview?.environment.minecraft_xmx_mb ?? 16384}M · Task:{' '}
                {startupOverview?.services.minecraft_server.task_status.registered
                  ? startupOverview.services.minecraft_server.task_status.state
                  : 'Not Registered'}
              </div>
              <div className="flex items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() =>
                    setConfirmStartupAction({
                      kind: 'toggle',
                      target: 'minecraft_server',
                      enabled: !startupOverview?.preferences.autostart_minecraft_enabled,
                      label: `${startupOverview?.preferences.autostart_minecraft_enabled
                          ? 'Disable'
                          : 'Enable'
                        } Windows Task Scheduler boot startup for C:\\MinecraftServer?`,
                    })
                  }
                  className="px-2.5 py-1 rounded os-btn text-[11px] inline-flex items-center gap-1"
                >
                  <Power className="w-3 h-3" />
                  <span>
                    {startupOverview?.preferences.autostart_minecraft_enabled
                      ? 'Disable Boot'
                      : 'Enable Boot'}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setConfirmStartupAction({
                      kind: 'restart',
                      target: 'minecraft_server',
                      label: 'Restart C:\\MinecraftServer (graceful stop + run.bat nogui)?',
                    })
                  }
                  className="px-2.5 py-1 rounded os-btn text-[11px]"
                >
                  Restart
                </button>
              </div>
            </div>

            {/* Baymax Desktop UI */}
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-slate-200">Baymax Desktop UI</span>
                <span className="font-mono text-[11px] text-slate-400">
                  Sys Uptime{' '}
                  {startupOverview
                    ? `${Math.floor(startupOverview.system_uptime_seconds / 3600)}h ${Math.floor(
                      (startupOverview.system_uptime_seconds % 3600) / 60
                    )}m`
                    : '—'}
                </span>
              </div>
              <div className="text-[11px] text-slate-400 font-mono">
                Task: {startupOverview?.services.baymax_frontend.task_status.registered
                  ? startupOverview.services.baymax_frontend.task_status.state
                  : 'Not Registered'}
                {' · '}
                {startupOverview?.services.baymax_frontend.running ? 'Window Active' : 'Headless'}
              </div>
              <div className="flex items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() =>
                    setConfirmStartupAction({
                      kind: 'toggle',
                      target: 'baymax_frontend',
                      enabled: !startupOverview?.preferences.autostart_ui_enabled,
                      label: `${startupOverview?.preferences.autostart_ui_enabled ? 'Disable' : 'Enable'
                        } automatic GUI launch on Windows user login?`,
                    })
                  }
                  className="px-2.5 py-1 rounded os-btn text-[11px] inline-flex items-center gap-1"
                >
                  <Power className="w-3 h-3" />
                  <span>
                    {startupOverview?.preferences.autostart_ui_enabled
                      ? 'Disable Login UI'
                      : 'Enable Login UI'}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={async () => {
                    const res = await api.restartService('baymax_frontend', true);
                    setStartupBanner(res.message || 'Launched Baymax Desktop UI.');
                  }}
                  className="px-2.5 py-1 rounded os-btn text-[11px]"
                >
                  Launch UI
                </button>
              </div>
            </div>
          </div>

          {/* Crash Recovery Policy */}
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4 items-end text-xs">
            <label className="flex items-center gap-2 py-2 cursor-pointer text-slate-300">
              <input
                type="checkbox"
                checked={settings.mc_auto_recovery_enabled !== false}
                onChange={(e) =>
                  updateField('mc_auto_recovery_enabled', e.target.checked)
                }
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Auto-Recover Minecraft Crashes</span>
            </label>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Max Restarts / {settings.mc_recovery_window_minutes ?? 30}m
              </label>
              <input
                type="number"
                min={1}
                max={20}
                value={settings.mc_recovery_max_attempts ?? 3}
                onChange={(e) =>
                  updateField('mc_recovery_max_attempts', Number(e.target.value))
                }
                className="w-full px-3 py-1.5 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Cooldown (Seconds)
              </label>
              <input
                type="number"
                min={10}
                max={600}
                value={settings.mc_recovery_cooldown_seconds ?? 60}
                onChange={(e) =>
                  updateField('mc_recovery_cooldown_seconds', Number(e.target.value))
                }
                className="w-full px-3 py-1.5 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
            <div>
              <button
                type="button"
                disabled={startupBusy}
                onClick={async () => {
                  setStartupBusy(true);
                  try {
                    const updated = await api.updateRecoverySettings({
                      mc_auto_recovery_enabled: settings.mc_auto_recovery_enabled !== false,
                      mc_recovery_max_attempts: Number(settings.mc_recovery_max_attempts ?? 3),
                      mc_recovery_cooldown_seconds: Number(
                        settings.mc_recovery_cooldown_seconds ?? 60
                      ),
                    });
                    setStartupOverview(updated);
                    setStartupBanner('Crash recovery policy saved.');
                  } finally {
                    setStartupBusy(false);
                  }
                }}
                className="px-3 py-1.5 rounded-lg os-btn text-xs"
              >
                Save Recovery Policy
              </button>
            </div>
          </div>

          {startupValidation && (
            <div className="text-[11px] font-mono text-slate-400 border-t border-[#1c2942] pt-3 space-y-1">
              {startupValidation.checks.map((c) => (
                <div key={c.name} className="flex items-center justify-between gap-2">
                  <span>
                    {c.ok ? '[OK]' : '[MISSING]'} {c.name}
                  </span>
                  <span className="truncate max-w-md text-slate-500">{c.path}</span>
                </div>
              ))}
            </div>
          )}

          {startupOverview && startupOverview.history.length > 0 && (
            <div className="border-t border-[#1c2942] pt-3 space-y-1.5">
              <div className="text-[11px] uppercase tracking-wider text-slate-500">
                Recent Startup & Recovery Events
              </div>
              <div className="max-h-40 overflow-y-auto space-y-1 text-[11px] font-mono">
                {startupOverview.history.slice(0, 12).map((evt) => (
                  <div
                    key={evt.id}
                    className="flex items-center justify-between gap-3 py-1 border-b border-[#1c2942]/40 text-slate-400"
                  >
                    <span className="truncate">
                      <span className="text-slate-300">{evt.service_name}</span> · {evt.event_type} ·{' '}
                      {evt.message}
                    </span>
                    <span className="shrink-0 text-slate-500">
                      {new Date(evt.created_at).toLocaleTimeString()}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </form>
    </div>
  );
};
