import {
  ActivityLogItem,
  AgentTaskItem,
  ApiUsageEntry,
  AttachmentItem,
  BudgetSummary,
  Conversation,
  DashboardData,
  EmergencyStopState,
  IntegrationItem,
  LiveTelemetry,
  MemoryItem,
  NotificationEntry,
  OllamaStatus,
  ScheduledTaskItem,
  SttStatus,
  TaskExecutionItem,
} from '../types';

const API_BASE = '/api';

async function fetchJson<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${url}`, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(options?.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    let errText = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (data.detail) errText = data.detail;
    } catch {
      // ignore
    }
    throw new Error(errText);
  }
  return res.json();
}

export const api = {
  getHealth: () =>
    fetchJson<{
      status: string;
      selected_model: string;
      ollama: OllamaStatus;
      system: DashboardData['system'];
    }>('/health'),

  getDashboard: () => fetchJson<DashboardData>('/dashboard'),

  getTelemetry: () => fetchJson<LiveTelemetry>('/telemetry'),

  getSttStatus: () => fetchJson<SttStatus>('/stt/status'),

  transcribeAudio: async (blob: Blob, filename = 'recording.webm') => {
    const form = new FormData();
    form.append('file', blob, filename);
    const res = await fetch(`${API_BASE}/stt/transcribe`, {
      method: 'POST',
      credentials: 'same-origin',
      body: form,
    });
    if (!res.ok) {
      let errText = `HTTP ${res.status}`;
      try {
        const data = await res.json();
        if (data.detail) errText = data.detail;
      } catch {
        // ignore
      }
      throw new Error(errText);
    }
    return res.json() as Promise<{
      text: string;
      language: string;
      language_probability: number;
      audio_duration_s: number;
      transcription_duration_ms: number;
      model: string;
      engine: string;
    }>;
  },

  getModels: () =>
    fetchJson<{ selected_model: string; ollama: OllamaStatus }>('/models'),

  selectModel: (model: string) =>
    fetchJson<{ selected_model: string }>('/models/select', {
      method: 'POST',
      body: JSON.stringify({ model }),
    }),

  listConversations: (query?: string) =>
    fetchJson<Conversation[]>(
      `/conversations${query ? `?q=${encodeURIComponent(query)}` : ''}`
    ),

  createConversation: (title?: string, model?: string) =>
    fetchJson<Conversation>('/conversations', {
      method: 'POST',
      body: JSON.stringify({ title, model }),
    }),

  getConversation: (id: string) =>
    fetchJson<Conversation>(`/conversations/${id}`),

  updateConversation: (
    id: string,
    payload: { title?: string; model?: string; pinned?: boolean; archived?: boolean }
  ) =>
    fetchJson<Conversation>(`/conversations/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteConversation: (id: string) =>
    fetchJson<{ deleted: boolean }>(`/conversations/${id}`, {
      method: 'DELETE',
    }),

  stopGeneration: (conversationId: string) =>
    fetchJson<{ cancelled: boolean }>(`/conversations/${conversationId}/stop`, {
      method: 'POST',
    }),

  listMemories: (params?: { q?: string; category?: string; approved?: boolean }) => {
    const search = new URLSearchParams();
    if (params?.q) search.set('q', params.q);
    if (params?.category && params.category !== 'all') search.set('category', params.category);
    if (params?.approved !== undefined) search.set('approved', String(params.approved));
    const qs = search.toString();
    return fetchJson<MemoryItem[]>(`/memories${qs ? `?${qs}` : ''}`);
  },

  createMemory: (payload: {
    content: string;
    category: string;
    source?: string;
    retention?: string;
    importance?: number;
    approved?: boolean;
    tags?: string[];
  }) =>
    fetchJson<MemoryItem>('/memories', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateMemory: (
    id: string,
    payload: Partial<{
      content: string;
      category: string;
      retention: string;
      importance: number;
      approved: boolean;
    }>
  ) =>
    fetchJson<MemoryItem>(`/memories/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteMemory: (id: string) =>
    fetchJson<{ deleted: boolean }>(`/memories/${id}`, {
      method: 'DELETE',
    }),

  batchDecideMemories: (ids: string[], action: 'approve' | 'reject') =>
    fetchJson<{ action: string; processed: number }>('/memories/batch', {
      method: 'POST',
      body: JSON.stringify({ ids, action }),
    }),

  getAutomations: () =>
    fetchJson<{
      tasks: ScheduledTaskItem[];
      executions: TaskExecutionItem[];
      paused?: boolean;
    }>('/automations'),

  createAutomation: (payload: {
    name: string;
    description: string;
    routine_key: string;
    schedule_type?: string;
    cron_expression: string;
    run_at?: string | null;
    interval_seconds?: number | null;
    timezone?: string;
    enabled?: boolean;
    max_retries?: number;
    timeout_seconds?: number;
  }) =>
    fetchJson<ScheduledTaskItem>('/automations', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  approveAutomation: (id: string, approve: boolean) =>
    fetchJson<ScheduledTaskItem>(`/automations/${id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ approve }),
    }),

  pauseAllAutomations: () =>
    fetchJson<{ paused: boolean }>('/automations/pause-all', {
      method: 'POST',
    }),

  resumeAllAutomations: () =>
    fetchJson<{ paused: boolean }>('/automations/resume-all', {
      method: 'POST',
    }),

  updateAutomation: (
    id: string,
    payload: Partial<{
      name: string;
      description: string;
      schedule_type: string;
      cron_expression: string;
      enabled: boolean;
      notify_on_completion: boolean;
      notify_on_failure: boolean;
      max_retries: number;
      timeout_seconds: number;
    }>
  ) =>
    fetchJson<ScheduledTaskItem>(`/automations/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  getNotifications: () =>
    fetchJson<{
      unread_count: number;
      quiet_hours_active: boolean;
      notifications: NotificationEntry[];
    }>('/notifications'),

  markNotificationRead: (id: string) =>
    fetchJson<NotificationEntry>(`/notifications/${id}/read`, {
      method: 'POST',
    }),

  markAllNotificationsRead: () =>
    fetchJson<{ ok: boolean }>('/notifications/read-all', {
      method: 'POST',
    }),

  dismissNotification: (id: string) =>
    fetchJson<{ dismissed: boolean }>(`/notifications/${id}/dismiss`, {
      method: 'POST',
    }),

  clearNotifications: () =>
    fetchJson<{ cleared: boolean }>('/notifications/clear', {
      method: 'DELETE',
    }),

  getActivityTimeline: (params?: {
    event_type?: string;
    status?: string;
    q?: string;
    limit?: number;
  }) => {
    const search = new URLSearchParams();
    if (params?.event_type && params.event_type !== 'all')
      search.set('event_type', params.event_type);
    if (params?.status && params.status !== 'all')
      search.set('status', params.status);
    if (params?.q) search.set('q', params.q);
    if (params?.limit) search.set('limit', String(params.limit));
    const qs = search.toString();
    return fetchJson<ActivityLogItem[]>(`/activity${qs ? `?${qs}` : ''}`);
  },

  deleteAutomation: (id: string) =>
    fetchJson<{ deleted: boolean }>(`/automations/${id}`, {
      method: 'DELETE',
    }),

  runAutomationNow: (id: string) =>
    fetchJson<{
      status: string;
      execution_id?: string;
      output_summary?: string;
      error?: string;
      duration_ms?: number;
    }>(`/automations/${id}/run`, {
      method: 'POST',
    }),

  getToolsAndApprovals: () =>
    fetchJson<{
      tools: import('../types').ToolRegistryItem[];
      approvals: import('../types').ToolApprovalItem[];
      external_tools_enabled: boolean;
      active_tools: { tool_id: string; started_at: string }[];
    }>('/tools'),

  invokeTool: (payload: {
    tool_id: string;
    parameters: Record<string, any>;
    reason: string;
  }) =>
    fetchJson<any>('/tools/invoke', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  decideToolApproval: (approvalId: string, approve: boolean) =>
    fetchJson<any>(`/tools/approvals/${approvalId}/decide`, {
      method: 'POST',
      body: JSON.stringify({ approve }),
    }),

  toggleExternalTools: (enabled: boolean) =>
    fetchJson<{ external_tools_enabled: boolean }>('/tools/global-toggle', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),

  clearToolHistory: () =>
    fetchJson<{ deleted: number }>('/tools/history', {
      method: 'DELETE',
    }),

  getIntegrations: () => fetchJson<IntegrationItem[]>('/integrations'),

  configureIntegration: (
    id: string,
    payload: {
      config: Record<string, any>;
      secret_token?: string;
      enabled?: boolean;
    }
  ) =>
    fetchJson<any>(`/integrations/${id}/configure`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  syncCanvas: () =>
    fetchJson<{
      synced_at: string;
      courses_count: number;
      assignments_count: number;
      announcements_count: number;
      changes_detected: Record<string, any>[];
    }>('/integrations/canvas_lms/sync', {
      method: 'POST',
    }),

  getCanvasOverview: () =>
    fetchJson<import('../types').CanvasOverview>('/integrations/canvas_lms/overview'),

  saveGoogleClient: (clientId: string, clientSecret?: string) =>
    fetchJson<{ saved: boolean; redirect_uri: string }>('/integrations/google/client', {
      method: 'POST',
      body: JSON.stringify({
        client_id: clientId,
        client_secret: clientSecret || undefined,
      }),
    }),

  startGoogleOAuth: (services: string[], includeWriteScopes = false) =>
    fetchJson<{
      authorization_url: string;
      state: string;
      redirect_uri: string;
      scopes: string[];
    }>('/integrations/google/start-oauth', {
      method: 'POST',
      body: JSON.stringify({
        services,
        include_write_scopes: includeWriteScopes,
      }),
    }),

  disconnectIntegration: (id: string) =>
    fetchJson<{ disconnected: boolean; id: string }>(`/integrations/${id}/disconnect`, {
      method: 'POST',
    }),

  getSystemDetails: () =>
    fetchJson<{
      metrics: DashboardData['system'];
      ollama: OllamaStatus;
      logs: string[];
      activities: DashboardData['recent_activity'];
    }>('/system'),

  reloadScheduler: () =>
    fetchJson<{ reloaded: boolean }>('/system/reload-scheduler', {
      method: 'POST',
    }),

  getSettings: () => fetchJson<Record<string, any>>('/settings'),

  updateSettings: (updates: Record<string, any>, cloudApiKey?: string) =>
    fetchJson<Record<string, any>>('/settings', {
      method: 'PUT',
      body: JSON.stringify({ updates, cloud_api_key: cloudApiKey }),
    }),

  getMinecraftStatus: (includeLogs = true) =>
    fetchJson<import('../types').MinecraftTelemetry>(
      `/minecraft?include_logs=${includeLogs ? 'true' : 'false'}`
    ),

  discoverMinecraft: () =>
    fetchJson<{
      found: boolean;
      server_dir: string;
      pid: number | null;
      loader_hint: string;
      port: number;
      rcon_enabled_in_properties: boolean;
      rcon_port: number;
      launch_script: string;
    }>('/minecraft/discover'),

  updateMinecraftConfig: (
    payload: Partial<import('../types').MinecraftConfig> & { rcon_password?: string }
  ) =>
    fetchJson<import('../types').MinecraftConfig>('/minecraft/config', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  controlMinecraft: (action: 'start' | 'stop' | 'restart', confirm: boolean) =>
    fetchJson<{ action: string; status: string; message: string }>('/minecraft/control', {
      method: 'POST',
      body: JSON.stringify({ action, confirm }),
    }),

  runMinecraftCommand: (command: string) =>
    fetchJson<{ command: string; output: string }>('/minecraft/command', {
      method: 'POST',
      body: JSON.stringify({ command }),
    }),

  getUnifiedLogs: (params?: {
    sources?: string[];
    severity?: string;
    q?: string;
    since_minutes?: number;
    include_mc_history?: boolean;
    limit?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.sources && params.sources.length > 0) {
      sp.set('sources', params.sources.join(','));
    }
    if (params?.severity && params.severity !== 'all') {
      sp.set('severity', params.severity);
    }
    if (params?.q) sp.set('q', params.q);
    if (params?.since_minutes) sp.set('since_minutes', String(params.since_minutes));
    if (params?.include_mc_history) sp.set('include_mc_history', 'true');
    if (params?.limit) sp.set('limit', String(params.limit));
    const qs = sp.toString();
    return fetchJson<{
      total: number;
      entries: import('../types').UnifiedLogEntry[];
    }>(`/logs/unified${qs ? `?${qs}` : ''}`);
  },

  getWorkspace: () =>
    fetchJson<{ workspace: import('../types').WorkspaceState | null }>('/workspace'),

  saveWorkspace: (workspace: import('../types').WorkspaceState) =>
    fetchJson<{ saved: boolean; workspace: import('../types').WorkspaceState }>('/workspace', {
      method: 'PUT',
      body: JSON.stringify({ workspace }),
    }),

  saveOpenAIKey: (apiKey: string) =>
    fetchJson<{ saved: boolean; api_key_configured: boolean; models: string[] }>('/ai/openai/key', {
      method: 'POST',
      body: JSON.stringify({ api_key: apiKey }),
    }),

  testOpenAIConnection: (model?: string) =>
    fetchJson<{
      connected: boolean;
      model: string;
      latency_ms: number | null;
      error: string | null;
      api_key_configured: boolean;
      budget?: BudgetSummary;
    }>('/ai/openai/test', {
      method: 'POST',
      body: JSON.stringify({ model: model || null }),
    }),

  getBudgetSummary: (limit = 25) =>
    fetchJson<{ summary: BudgetSummary; recent_usage: ApiUsageEntry[] }>(`/ai/budget?limit=${limit}`),

  getAgentTasks: (limit = 25) =>
    fetchJson<{ tasks: AgentTaskItem[]; emergency_stop: EmergencyStopState }>(`/agent/tasks?limit=${limit}`),

  runAgentTask: (goal: string, conversationId?: string, desktopMode = false) =>
    fetchJson<{
      task: AgentTaskItem | null;
      response: string;
      pending_approval: any;
      error: string | null;
      budget: BudgetSummary;
    }>('/agent/tasks', {
      method: 'POST',
      body: JSON.stringify({ goal, conversation_id: conversationId || null, desktop_mode: desktopMode }),
    }),

  cancelAgentTask: (taskId: string) =>
    fetchJson<{ cancelled: boolean; task: AgentTaskItem }>(`/agent/tasks/${taskId}/cancel`, {
      method: 'POST',
    }),

  triggerEmergencyStop: (reason = 'User triggered Emergency STOP') =>
    fetchJson<{ emergency_stop: EmergencyStopState; cancelled_tasks: number }>('/agent/emergency-stop', {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  clearEmergencyStop: () =>
    fetchJson<{ emergency_stop: EmergencyStopState }>('/agent/resume', { method: 'POST' }),

  captureScreen: (monitorIndex = 1) =>
    fetchJson<any>(`/computer/screenshot?monitor_index=${monitorIndex}`, { method: 'POST' }),

  getTtsStatus: () => fetchJson<import('../types').TtsStatus>('/tts/status'),

  warmupTts: () =>
    fetchJson<{ loaded_engine: string; warmup_ms: number; voices: string[] }>('/tts/warmup', {
      method: 'POST',
    }),

  benchmarkTts: () => fetchJson<Record<string, any>>('/tts/benchmark', { method: 'POST' }),

  cancelTts: (utteranceId?: string) =>
    fetchJson<{ cancelled: number }>(
      `/tts/cancel${utteranceId ? `?utterance_id=${encodeURIComponent(utteranceId)}` : ''}`,
      { method: 'POST' }
    ),

  getStartupStatus: () =>
    fetchJson<import('../types').StartupOverview>('/services/startup'),

  validateStartupTasks: () =>
    fetchJson<import('../types').StartupValidationResult>('/services/startup/validate', {
      method: 'POST',
    }),

  configureStartupTask: (
    target: 'baymax_backend' | 'minecraft_server' | 'baymax_frontend' | 'all',
    enabled: boolean,
    confirm: boolean
  ) =>
    fetchJson<{
      target: string;
      enabled: boolean;
      results: any[];
      requires_elevation: boolean;
      elevated_command: string | null;
      tasks_status: Record<string, import('../types').ScheduledTaskStatus>;
    }>('/services/startup/configure', {
      method: 'POST',
      body: JSON.stringify({ target, enabled, confirm }),
    }),

  updateRecoverySettings: (updates: {
    mc_auto_recovery_enabled?: boolean;
    mc_recovery_max_attempts?: number;
    mc_recovery_window_minutes?: number;
    mc_recovery_cooldown_seconds?: number;
    backend_recovery_max_attempts?: number;
    backend_recovery_cooldown_seconds?: number;
  }) =>
    fetchJson<import('../types').StartupOverview>('/services/recovery', {
      method: 'PUT',
      body: JSON.stringify(updates),
    }),

  restartService: (
    serviceName: 'minecraft_server' | 'baymax_frontend' | 'baymax_backend',
    confirm: boolean
  ) =>
    fetchJson<{ status: string; message?: string; pid?: number }>(
      `/services/${serviceName}/restart`,
      {
        method: 'POST',
        body: JSON.stringify({ confirm }),
      }
    ),

  getVoiceStatus: () =>
    fetchJson<import('../types').VoiceActivationStatus>('/voice/status'),

  getVoiceDevices: (refresh = false) =>
    fetchJson<{ devices: import('../types').VoiceDeviceInfo[] }>(
      `/voice/devices?refresh=${refresh ? 'true' : 'false'}`
    ),

  setVoiceMuted: (muted: boolean) =>
    fetchJson<import('../types').VoiceActivationStatus>('/voice/mute', {
      method: 'POST',
      body: JSON.stringify({ muted }),
    }),

  triggerVoiceListen: () =>
    fetchJson<{ status: string; owner: string }>('/voice/trigger', {
      method: 'POST',
    }),

  interruptVoice: () =>
    fetchJson<import('../types').VoiceActivationStatus>('/voice/interrupt', {
      method: 'POST',
    }),

  testWakeWord: (phrase?: string) =>
    fetchJson<{
      ok: boolean;
      engine: string;
      tested_phrase: string;
      detected_keyword: string | null;
      confidence: number;
      latency_ms: number;
      live_rms: number;
      message: string;
    }>('/voice/test', {
      method: 'POST',
      body: JSON.stringify({ phrase: phrase || null }),
    }),

  calibrateVoice: (seconds = 1.2) =>
    fetchJson<{
      ambient_noise_rms: number;
      peak_rms: number;
      recommended_mic_gain: number;
      current_sensitivity: number;
      device: string;
    }>(`/voice/calibrate?seconds=${seconds}`, { method: 'POST' }),

  savePicovoiceKey: (accessKey: string) =>
    fetchJson<{ configured: boolean }>('/voice/picovoice-key', {
      method: 'POST',
      body: JSON.stringify({ access_key: accessKey }),
    }),
};

export async function streamChatMessage(params: {
  conversationId: string;
  content: string;
  model?: string;
  attachments?: AttachmentItem[];
  think?: boolean;
  retryMessageId?: string;
  desktopMode?: boolean;
  onEvent: (event: Record<string, any>) => void;
}): Promise<void> {
  const response = await fetch(
    `${API_BASE}/conversations/${params.conversationId}/messages/stream`,
    {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        content: params.content,
        model: params.model,
        attachments: params.attachments || [],
        think: params.think || false,
        retry_message_id: params.retryMessageId || null,
        desktop_mode: params.desktopMode || false,
      }),
    }
  );

  if (!response.ok || !response.body) {
    let errText = `HTTP ${response.status}`;
    try {
      const errJson = await response.json();
      if (errJson.detail) errText = errJson.detail;
    } catch {
      // ignore
    }
    throw new Error(errText);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const parts = buffer.split('\n\n');
    buffer = parts.pop() || '';

    for (const part of parts) {
      const line = part.trim();
      if (!line.startsWith('data:')) continue;
      const jsonStr = line.replace(/^data:\s*/, '');
      try {
        const parsed = JSON.parse(jsonStr);
        params.onEvent(parsed);
      } catch {
        // ignore partial frame
      }
    }
  }
}
