export type NavSection =
  | 'home'
  | 'chat'
  | 'minecraft'
  | 'console'
  | 'automations'
  | 'memory'
  | 'activity'
  | 'integrations'
  | 'modules'
  | 'system'
  | 'settings';

export type BaymaxFaceState =
  | 'idle'
  | 'wake_detected'
  | 'listening'
  | 'followup'
  | 'interrupted'
  | 'transcribing'
  | 'thinking'
  | 'responding'
  | 'speaking'
  | 'automation'
  | 'success'
  | 'error'
  | 'disconnected';

export interface VoiceEngineInfo {
  id: string;
  name: string;
  installed: boolean;
  model_ready: boolean;
  supports_arbitrary_phrase: boolean;
  requires_account: boolean;
  requires_custom_model_file: boolean;
  license: string;
  notes: string;
}

export interface VoiceDeviceInfo {
  id: string;
  index: number;
  name: string;
  hostapi: string;
  label: string;
  channels: number;
  default_samplerate: number;
  is_default: boolean;
}

export interface VoiceActivationStatus {
  state:
    | 'disabled'
    | 'muted'
    | 'standby'
    | 'wake_detected'
    | 'listening'
    | 'processing'
    | 'speaking'
    | 'followup'
    | 'error';
  voice_enabled: boolean;
  wake_word_enabled: boolean;
  muted: boolean;
  engine: string;
  wake_phrase: string;
  sensitivity: number;
  microphone_device: string;
  active_device_name: string | null;
  device_status: string;
  device_message: string | null;
  capture_owner: 'in_process' | 'user_session_worker' | 'none';
  interactive_session: boolean;
  continuous_mode: boolean;
  followup_seconds: number;
  followup_remaining_s: number;
  interruption_enabled: boolean;
  interruption_sensitivity?: number;
  echo_suppression: boolean;
  mic_gain?: number;
  noise_filter_enabled?: boolean;
  end_silence_ms?: number;
  response_detail?: string;
  speech_style?: string;
  stt_active: boolean;
  playback_active: boolean;
  live_rms: number;
  vad_active: boolean;
  last_wake_at: string | null;
  last_transcript: string;
  last_error: string | null;
  model_path: string;
  engines_catalog: VoiceEngineInfo[];
  connected_ui_clients: number;
  worker_connected: boolean;
  latency_metrics?: {
    wake_detect_ms?: number | null;
    vad_end_ms?: number | null;
    stt_ms?: number | null;
    ai_ttft_ms?: number | null;
    tool_ms?: number | null;
    tts_first_audio_ms?: number | null;
    audio_buffer_ms?: number | null;
    barge_in_latency_ms?: number | null;
    last_e2e_ms?: number | null;
  };
  calibration?: {
    ambient_noise_rms: number;
    peak_speech_rms: number;
    playback_noise_floor: number;
    recent_detections: {
      timestamp: string;
      phrase: string;
      engine: string;
      confidence: number;
      rms: number;
      ambient_rms: number;
    }[];
  };
}

export interface OllamaModelInfo {
  name: string;
  model: string;
  size_bytes: number;
  size_gb: number;
  family: string;
  parameter_size: string;
  quantization_level: string;
  modified_at: string;
}

export interface OllamaStatus {
  connected: boolean;
  base_url: string;
  latency_ms: number | null;
  models: OllamaModelInfo[];
  running_models: {
    name: string;
    size_vram: number;
    size_bytes: number;
    expires_at: string;
  }[];
  error: string | null;
  setup_instructions?: string;
}

export interface SystemMetrics {
  hostname: string;
  os: string;
  processor: string;
  cpu_cores_physical: number;
  cpu_cores_logical: number;
  cpu_usage_percent: number;
  per_core_cpu_percent?: number[];
  cpu_freq_mhz: number | null;
  cpu_temperature_c?: number | null;
  ram_total_gb: number;
  ram_used_gb: number;
  ram_available_gb: number;
  ram_usage_percent: number;
  gpu?: {
    available: boolean;
    name: string;
    utilization_percent: number | null;
    vram_used_mb: number | null;
    vram_total_mb: number | null;
    temperature_c: number | null;
    status: string;
  };
  disk_total_gb: number;
  disk_used_gb: number;
  disk_free_gb: number;
  disk_usage_percent: number;
  disk_read_kbps?: number;
  disk_write_kbps?: number;
  net_upload_kbps?: number;
  net_download_kbps?: number;
  backend_memory_mb: number;
  backend_cpu_percent?: number | null;
  ollama_process_running: boolean;
  ollama_memory_mb: number;
  database_size_kb: number;
  uptime_seconds: number;
  host_uptime_seconds?: number;
  top_processes?: {
    pid: number;
    name: string;
    memory_mb: number;
    cpu_percent: number;
  }[];
  budgets: {
    cpu_limit_percent: number;
    memory_limit_mb: number;
  };
}

export interface LastInferenceMetrics {
  model: string | null;
  ttft_ms: number | null;
  duration_ms: number | null;
  tokens_per_second: number | null;
  token_count: number | null;
  status: string | null;
  error: string | null;
  timestamp: string | null;
}

export interface SttStatus {
  enabled: boolean;
  available: boolean;
  engine: string;
  configured_model: string;
  loaded: boolean;
  loaded_model: string | null;
  last_error: string | null;
}

export interface ActivityLogItem {
  id: string;
  event_type: string;
  severity: 'info' | 'warning' | 'error' | 'success';
  title: string;
  details?: string | null;
  source_event?: string | null;
  status?: string;
  error_details?: string | null;
  related_task_id?: string | null;
  related_conversation_id?: string | null;
  created_at: string;
}

export interface TtsStatus {
  enabled: boolean;
  configured_engine: string;
  auto_speak: boolean;
  sample_rate: number;
  sample_format: string;
  channels: number;
  kokoro_available: boolean;
  kokoro_cached: boolean;
  kokoro_loaded: boolean;
  kokoro_warmed: boolean;
  piper_available: boolean;
  piper_cached: boolean;
  piper_loaded: boolean;
  loaded_engine: string;
  fallback_active: boolean;
  fallback_reason?: string | null;
  voice: string;
  piper_voice: string;
  speed: number;
  pitch?: number;
  expressiveness: number;
  volume?: number;
  cpu_threads: number;
  voices: string[];
  piper_voices: string[];
  active_sessions: number;
  last_metrics?: {
    engine?: string;
    voice?: string;
    sample_rate?: number;
    duration_s?: number;
    synth_ms?: number;
    rtf?: number;
    cpu_percent?: number;
    ram_mb?: number;
    gpu_percent?: number | null;
  };
  benchmark?: Record<string, any> | null;
}

export interface NotificationEntry {
  id: string;
  category: string;
  severity: 'info' | 'success' | 'warning' | 'error';
  title: string;
  message: string;
  read: boolean;
  dismissed: boolean;
  dedupe_key?: string | null;
  source_type?: string | null;
  source_id?: string | null;
  created_at: string;
}

export interface BudgetSummary {
  provider?: string;
  model: string;
  api_key_configured?: boolean;
  monthly_budget_usd: number;
  warning_threshold_usd: number;
  hard_cutoff_enabled: boolean;
  monthly_spent_usd: number;
  daily_spent_usd?: number;
  remaining_usd: number;
  percent_used: number;
  warning_reached: boolean;
  cutoff_reached: boolean;
  request_count: number;
  avg_request_cost_usd?: number;
  cache_hit_rate_percent?: number;
  tokens?: {
    input: number;
    output: number;
    cache_read: number;
    cache_write: number;
  };
  by_provider?: Record<string, number>;
  disclaimer: string;
}

export interface OpenAIStatus {
  default_model: string;
  models: string[];
  api_key_configured: boolean;
  connected: boolean;
  verified: boolean;
  latency_ms?: number | null;
  checked_at?: string | null;
  active_streams: number;
  error?: string | null;
  last_inference?: LastInferenceMetrics;
  budget: BudgetSummary;
}

export interface ApiUsageEntry {
  id: string;
  model: string;
  task_id?: string | null;
  conversation_id?: string | null;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  estimated_cost_usd: number;
  prompt_tier: string;
  duration_ms?: number | null;
  status: string;
  created_at?: string | null;
}

export interface AnthropicStatus {
  model: string;
  api_key_configured: boolean;
  connected: boolean;
  verified: boolean;
  latency_ms?: number | null;
  checked_at?: string | null;
  active_streams: number;
  error?: string | null;
  last_inference?: LastInferenceMetrics;
  budget: BudgetSummary;
}

export interface AgentTaskStep {
  step: number;
  tool_id: string;
  tier: string;
  status: string;
  summary: string;
  duration_ms?: number;
  approval_id?: string;
  timestamp: string;
}

export interface AgentTaskItem {
  id: string;
  goal: string;
  conversation_id?: string | null;
  status: 'queued' | 'running' | 'awaiting_approval' | 'completed' | 'failed' | 'cancelled';
  steps: AgentTaskStep[];
  pending_approval_id?: string | null;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_usd: number;
  error_message?: string | null;
  max_steps: number;
  result_summary?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  completed_at?: string | null;
}

export interface EmergencyStopState {
  active: boolean;
  triggered_at?: string | null;
  reason?: string;
}

export interface LiveTelemetry {
  status: string;
  system: SystemMetrics;
  system_history?: {
    ts: number;
    cpu: number;
    ram: number;
    gpu?: number | null;
    net_down: number;
    net_up: number;
    disk_rw: number;
  }[];
  ai_engine: {
    connected: boolean;
    provider?: string;
    ollama_connected?: boolean;
    base_url: string;
    latency_ms: number | null;
    selected_model: string;
    active_inferences: number;
    models: OllamaModelInfo[];
    running_models: OllamaStatus['running_models'];
    error: string | null;
    last_inference: LastInferenceMetrics;
    history?: {
      ts: number;
      model: string | null;
      status: string;
      ttft_ms: number | null;
      duration_ms: number | null;
      tokens_per_second: number | null;
      token_count: number | null;
      error: string | null;
    }[];
  };
  openai?: OpenAIStatus;
  agent?: {
    emergency_stop: EmergencyStopState;
    active_count: number;
    active_tasks: AgentTaskItem[];
    recent_tasks: AgentTaskItem[];
  };
  minecraft?: MinecraftTelemetry;
  automations: {
    running_count: number;
    enabled_count: number;
    pending_approval_count?: number;
    paused?: boolean;
    last_successful_execution: TaskExecutionItem | null;
    upcoming_tasks: ScheduledTaskItem[];
    recent_executions: TaskExecutionItem[];
  };
  tools?: {
    active_count: number;
    active_tools: { tool_id: string; started_at: string }[];
    pending_approvals: number;
    external_tools_enabled: boolean;
  };
  integrations_summary?: {
    connected_count: number;
    last_sync_at: string | null;
    canvas_status?: string;
    calendar_status?: string;
    next_canvas_deadline: {
      title: string;
      course: string;
      due_at: string;
    } | null;
    upcoming_assignments?: {
      id?: number;
      title: string;
      course: string;
      due_at: string;
      workflow_state?: string;
    }[];
    upcoming_events?: {
      id: string;
      summary: string;
      start: string | null;
      end: string | null;
      location?: string;
      all_day?: boolean;
    }[];
  };
  stt: SttStatus;
  tts?: TtsStatus;
  voice?: VoiceActivationStatus;
  ui: {
    home_greeting: string;
    pending_approvals: number;
    memories_candidates: number;
    memories_approved?: number;
    notifications_unread?: number;
    recent_notifications?: NotificationEntry[];
    quiet_hours_active?: boolean;
    recent_activity?: ActivityLogItem[];
  };
}

export interface AttachmentItem {
  name: string;
  content: string;
  size_bytes: number;
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  thinking?: string | null;
  model?: string | null;
  status: 'streaming' | 'completed' | 'cancelled' | 'error';
  error_message?: string | null;
  attachments: AttachmentItem[];
  token_count?: number | null;
  duration_ms?: number | null;
  ttft_ms?: number | null;
  tokens_per_second?: number | null;
  created_at?: string;
}

export interface Conversation {
  id: string;
  title: string;
  model: string;
  system_prompt?: string | null;
  pinned: boolean;
  archived: boolean;
  created_at: string;
  updated_at: string;
  message_count: number;
  messages?: ChatMessage[];
}

export interface MemoryItem {
  id: string;
  content: string;
  category: string;
  source: string;
  source_conversation_id?: string | null;
  retention: string;
  approved: boolean;
  sensitivity?: string;
  importance: number;
  tags: string[];
  last_accessed_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScheduledTaskItem {
  id: string;
  name: string;
  description: string;
  task_type: string;
  routine_key: string;
  schedule_type?: string;
  cron_expression: string;
  run_at?: string | null;
  interval_seconds?: number | null;
  timezone: string;
  prompt_or_config: Record<string, any>;
  natural_language_summary?: string | null;
  approval_status?: string;
  source_conversation_id?: string | null;
  enabled: boolean;
  notify_on_completion: boolean;
  notify_on_failure: boolean;
  max_retries: number;
  timeout_seconds?: number;
  last_run_at: string | null;
  next_run_at: string | null;
  last_status: string | null;
  created_at: string;
}

export interface TaskExecutionItem {
  id: string;
  task_id: string;
  task_name: string;
  status: string;
  trigger_type: string;
  output_summary: string | null;
  error_details: string | null;
  retry_count: number;
  duration_ms: number | null;
  started_at: string;
  completed_at: string | null;
}

export interface IntegrationItem {
  id: string;
  name: string;
  category: string;
  enabled: boolean;
  status: string;
  permissions_scope: string;
  account_identifier?: string | null;
  granted_scopes?: string[];
  config?: Record<string, any>;
  has_stored_credential?: boolean;
  oauth_client_configured?: boolean | null;
  oauth_redirect_uri?: string | null;
  last_verified_at: string | null;
  last_synced_at?: string | null;
  last_error?: string | null;
}

export interface CanvasOverview {
  status: string;
  account_identifier?: string | null;
  last_synced_at?: string | null;
  courses: {
    id: number;
    name: string;
    course_code?: string;
    current_score?: number | null;
    current_grade?: string | null;
  }[];
  upcoming_assignments: {
    id: number;
    course_name: string;
    name: string;
    due_at: string;
    points_possible?: number | null;
    html_url?: string;
    workflow_state?: string;
  }[];
  overdue_assignments: {
    id: number;
    course_name: string;
    name: string;
    due_at: string;
    points_possible?: number | null;
    html_url?: string;
    workflow_state?: string;
  }[];
  announcements: {
    id?: number;
    title: string;
    course_name?: string;
    posted_at?: string;
    message?: string;
  }[];
}

export interface ToolRegistryItem {
  id: string;
  name: string;
  description: string;
  integration?: string | null;
  permission_level: 'level_1_read' | 'level_2_approval' | 'level_3_restricted' | string;
  side_effect_classification?: string;
  timeout_seconds?: number;
  retry_eligible?: boolean;
  requires_auth?: boolean;
  parameters_schema: Record<string, any>;
}

export interface ToolApprovalItem {
  id: string;
  tool_id: string;
  tool_name: string;
  permission_level: string;
  permission_decision?: string;
  trigger_source?: string;
  parameters: Record<string, any>;
  reason: string;
  status: string;
  summary?: string | null;
  duration_ms?: number | null;
  result?: Record<string, any> | null;
  error_message?: string | null;
  expires_at?: string | null;
  created_at: string;
  decided_at?: string | null;
}

export interface DashboardData {
  ai_engine: {
    status: 'online' | 'disconnected';
    selected_model: string;
    ollama: OllamaStatus;
  };
  system: SystemMetrics;
  counts: {
    conversations: number;
    memories_approved: number;
    memories_candidates: number;
    active_automations: number;
    pending_approvals: number;
  };
  upcoming_tasks: ScheduledTaskItem[];
  integrations: IntegrationItem[];
  recent_activity: ActivityLogItem[];
}

export interface MinecraftConfig {
  server_dir: string;
  host: string;
  port: number;
  rcon_enabled: boolean;
  rcon_host: string;
  rcon_port: number;
  launch_script: string;
  allow_commands: boolean;
  has_rcon_password?: boolean;
}

export interface UnifiedLogEntry {
  id?: string;
  timestamp: string;
  source:
    | 'baymax_backend'
    | 'ai_runtime'
    | 'minecraft_console'
    | 'automation_events'
    | 'integration_errors'
    | 'system_monitoring'
    | string;
  severity: 'INFO' | 'WARN' | 'ERROR' | 'DEBUG' | string;
  logger?: string;
  thread?: string;
  message: string;
  highlight?: boolean;
}

export interface MinecraftTelemetry {
  configured: boolean;
  status: string;
  online: boolean;
  loader?: string;
  version?: string | null;
  motd?: string | null;
  mod_count?: number;
  spark_installed?: boolean;
  tps?: number | null;
  mspt?: number | null;
  tps_status?: string;
  latency_ms?: number | null;
  process?: {
    running: boolean;
    pid: number | null;
    cpu_percent: number | null;
    ram_mb: number | null;
    threads?: number;
    uptime_seconds: number | null;
  };
  jvm?: {
    xms_mb: number | null;
    xmx_mb: number | null;
    jmx_enabled: boolean;
  };
  players?: {
    online: number | null;
    max: number | null;
    peak: number;
    sample: string[];
    sessions: { name: string; joined_at: string }[];
    recent_events: { player: string; event: string; timestamp: string; detail: string }[];
    deaths: { player: string; timestamp: string; message: string }[];
  };
  storage?: {
    world_mb: number | null;
    backups_mb: number | null;
  };
  overload?: {
    warning_count: number;
    latest: {
      timestamp: string;
      behind_ms: number;
      behind_ticks: number;
      message: string;
    } | null;
  };
  logs?: UnifiedLogEntry[];
  history?: {
    ts: number;
    players: number;
    cpu: number;
    ram_mb: number;
    latency_ms: number | null;
    tps: number | null;
  }[];
  config: MinecraftConfig;
  capabilities: {
    process: boolean;
    slp: boolean;
    logs: boolean;
    rcon: boolean;
    rcon_enabled_in_properties?: boolean;
    spark_mod: boolean;
    tps_source: string;
  };
}

export type PadDensity = 'compact' | 'standard' | 'expanded';

export interface PadConfig {
  id: string;
  moduleId: string;
  title?: string;
  colSpan: number; // 3..12 on 12-col grid
  rowSpan: number; // 1..3
  density: PadDensity;
  collapsed: boolean;
  hiddenMetrics: string[];
  refreshBehavior: 'stream' | 'paused';
}

export type WorkspacePresetId =
  | 'overview'
  | 'ai_monitoring'
  | 'system_monitoring'
  | 'minecraft_server'
  | 'automations'
  | 'custom';

export type GraphTimeWindow = '1m' | '5m' | '15m' | '1h';

export interface HomeMetricModuleConfig {
  id: string;
  moduleId: string;
  zone: 'left' | 'right';
  showGraph: boolean;
  hiddenMetrics: string[];
  timeWindow: GraphTimeWindow;
}

export interface WorkspaceState {
  theme: 'light' | 'dark';
  activePreset: WorkspacePresetId;
  presets: Record<WorkspacePresetId, PadConfig[]>;
  refreshIntervalMs: number;
  homeLayout?: {
    left: HomeMetricModuleConfig[];
    right: HomeMetricModuleConfig[];
    timeWindow: GraphTimeWindow;
  };
}

export interface ScheduledTaskStatus {
  registered: boolean;
  state: string;
  enabled: boolean;
  last_run: string | null;
  last_result: number | null;
}

export interface ServiceStartupEventItem {
  id: number;
  service_name: string;
  event_type: string;
  status: string;
  pid: number | null;
  exit_code: number | null;
  message: string;
  details: Record<string, any>;
  created_at: string;
}

export interface StartupOverview {
  system_uptime_seconds: number;
  boot_time: string;
  environment: {
    username: string;
    computername: string;
    is_admin: boolean;
    baymax_dir: string;
    python_exe: string;
    pythonw_exe: string;
    run_server_py: string;
    web_dist_ready: boolean;
    ui_launcher_browser: string | null;
    java_exe: string | null;
    minecraft_dir: string;
    minecraft_script: string;
    minecraft_xms_mb: number | null;
    minecraft_xmx_mb: number | null;
    scripts: Record<string, { path: string; exists: boolean }>;
  };
  preferences: {
    autostart_baymax_enabled: boolean;
    autostart_minecraft_enabled: boolean;
    autostart_ui_enabled: boolean;
  };
  recovery: {
    mc_auto_recovery_enabled: boolean;
    mc_recovery_max_attempts: number;
    mc_recovery_window_minutes: number;
    mc_recovery_cooldown_seconds: number;
    backend_recovery_max_attempts: number;
    backend_recovery_cooldown_seconds: number;
    mc_recent_attempts: number;
    mc_paused_exhausted: boolean;
    mc_intentionally_stopped: boolean;
    mc_last_error: string | null;
  };
  services: {
    baymax_backend: {
      running: boolean;
      pid: number;
      uptime_seconds: number;
      port: number;
      task_name: string;
      task_status: ScheduledTaskStatus;
    };
    minecraft_server: {
      running: boolean;
      pid: number | null;
      duplicate_count: number;
      all_pids: number[];
      uptime_seconds: number | null;
      intentionally_stopped: boolean;
      task_name: string;
      task_status: ScheduledTaskStatus;
    };
    baymax_frontend: {
      running: boolean;
      pids: number[];
      task_name: string;
      task_status: ScheduledTaskStatus;
    };
  };
  history: ServiceStartupEventItem[];
}

export interface StartupValidationResult {
  valid: boolean;
  checks: { name: string; ok: boolean; path: string }[];
  xml_errors: string[];
  xml_dir: string;
  tasks: Record<string, any>;
  elevated_install_command: string;
}
