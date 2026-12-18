import type {
  GraphTimeWindow,
  HomeMetricModuleConfig,
  NavSection,
  PadConfig,
  WorkspacePresetId,
  WorkspaceState,
} from '../types';

export interface MetricDescriptor {
  id: string;
  label: string;
  description: string;
}

export interface MonitoringModuleDef {
  id: string;
  name: string;
  category: 'system' | 'ai' | 'minecraft' | 'automations' | 'integrations' | 'logs';
  dataSource: string;
  description: string;
  metrics: MetricDescriptor[];
  visualizations: ('compact' | 'standard' | 'expanded')[];
  defaultColSpan: number;
  defaultRowSpan: number;
  detailSection?: NavSection;
}

export const MONITORING_MODULES: Record<string, MonitoringModuleDef> = {
  system_cpu: {
    id: 'system_cpu',
    name: 'Processor Compute',
    category: 'system',
    dataSource: 'psutil.cpu',
    description: 'Total CPU load, per-core bars, clock frequency, temperature, and recent trend.',
    metrics: [
      { id: 'total_percent', label: 'Total Utilization', description: 'Aggregate CPU %' },
      { id: 'per_core', label: 'Per-Core Load', description: 'Logical thread utilization bars' },
      { id: 'frequency', label: 'Clock Frequency', description: 'MHz clock speed' },
      { id: 'temperature', label: 'Temperature', description: 'Package sensor if available' },
      { id: 'sparkline', label: 'Load Graph', description: 'Recent CPU history line' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'system',
  },
  system_memory: {
    id: 'system_memory',
    name: 'System Memory',
    category: 'system',
    dataSource: 'psutil.virtual_memory',
    description: 'Physical RAM used/available, process breakdown (Baymax, Ollama), and timeline.',
    metrics: [
      { id: 'ram_summary', label: 'RAM Allocation', description: 'Used / Available / Total GB' },
      { id: 'baymax_rss', label: 'Baymax Footprint', description: 'Backend RAM + CPU %' },
      { id: 'ollama_rss', label: 'Ollama Footprint', description: 'AI runtime RAM MB' },
      { id: 'sparkline', label: 'RAM Trend', description: 'Memory utilization history' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'system',
  },
  system_io_gpu: {
    id: 'system_io_gpu',
    name: 'GPU, Storage & Network',
    category: 'system',
    dataSource: 'psutil.io + gpu',
    description: 'GPU/VRAM telemetry (when exposed), disk throughput, and network transfer rates.',
    metrics: [
      { id: 'gpu', label: 'GPU & VRAM', description: 'Utilization, VRAM, temperature' },
      { id: 'disk_usage', label: 'Storage Capacity', description: 'Disk used/free GB' },
      { id: 'disk_io', label: 'Disk Read/Write', description: 'Real-time KB/s I/O' },
      { id: 'network_io', label: 'Network Up/Down', description: 'Upload & download KB/s' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'system',
  },
  system_gpu: {
    id: 'system_gpu',
    name: 'Graphics Unit (GPU)',
    category: 'system',
    dataSource: 'gpu.counters',
    description: 'GPU utilization, VRAM allocation, and temperature when supported.',
    metrics: [
      { id: 'utilization', label: 'Utilization %', description: 'GPU core load' },
      { id: 'vram', label: 'VRAM & Temp', description: 'Dedicated memory & temperature' },
      { id: 'sparkline', label: 'GPU Graph', description: 'Recent GPU history' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'system',
  },
  system_storage_net: {
    id: 'system_storage_net',
    name: 'Disk, Network & Baymax',
    category: 'system',
    dataSource: 'psutil.io',
    description: 'Disk utilization, network upload/download, and Baymax process footprint.',
    metrics: [
      { id: 'disk', label: 'Disk Usage & I/O', description: 'Capacity & R/W KB/s' },
      { id: 'network', label: 'Network Activity', description: 'Down/Up KB/s + graph' },
      { id: 'baymax_proc', label: 'Baymax Process', description: 'CPU % & RSS RAM' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'system',
  },
  academic_overview: {
    id: 'academic_overview',
    name: 'Classes & Schedule',
    category: 'integrations',
    dataSource: 'canvas + google_calendar',
    description: 'Today’s classes, next event, and upcoming Canvas deadlines.',
    metrics: [
      { id: 'calendar', label: 'Classes & Events', description: 'Upcoming calendar blocks' },
      { id: 'canvas', label: 'Assignments', description: 'Upcoming Canvas due dates' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'integrations',
  },
  system_processes: {
    id: 'system_processes',
    name: 'Host Processes',
    category: 'system',
    dataSource: 'psutil.process_iter',
    description: 'Top resident memory processes running on the Windows host.',
    metrics: [
      { id: 'top_list', label: 'Process Table', description: 'PID, name, RAM MB, CPU %' },
      { id: 'uptime', label: 'System & Baymax Uptime', description: 'Boot and backend runtime uptime' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 6,
    defaultRowSpan: 2,
    detailSection: 'system',
  },
  ai_runtime: {
    id: 'ai_runtime',
    name: 'AI Runtime & Inference',
    category: 'ai',
    dataSource: 'ollama.engine',
    description: 'Loaded model, provider status, TTFT, tokens/sec, latency, and active inferences.',
    metrics: [
      { id: 'connection', label: 'Runtime Status', description: 'Ollama reachability & API RTT' },
      { id: 'model_select', label: 'Active Model', description: 'Selected model & switcher' },
      { id: 'speed_stats', label: 'TTFT & Token Speed', description: 'TTFT ms, tok/s, response time' },
      { id: 'active_runs', label: 'Inference Activity', description: 'Active queue & loaded VRAM' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'chat',
  },
  ai_latency_history: {
    id: 'ai_latency_history',
    name: 'Inference Latency History',
    category: 'ai',
    dataSource: 'sqlite.messages',
    description: 'Historical TTFT & tokens/sec graphs plus recent inference error logs.',
    metrics: [
      { id: 'ttft_graph', label: 'TTFT Graph', description: 'Time-to-first-token history' },
      { id: 'tok_graph', label: 'Throughput Graph', description: 'Tokens/sec over recent runs' },
      { id: 'recent_runs', label: 'Recent Completions', description: 'Last inference durations & errors' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 6,
    defaultRowSpan: 2,
    detailSection: 'chat',
  },
  minecraft_health: {
    id: 'minecraft_health',
    name: 'Minecraft Server Health',
    category: 'minecraft',
    dataSource: 'minecraft.slp + psutil',
    description: 'NeoForge server status, TPS/MSPT (when Spark+RCON enabled), CPU, RAM/JVM, and lag alerts.',
    metrics: [
      { id: 'status', label: 'Online & Version', description: 'Server reachability & SLP RTT' },
      { id: 'tps_mspt', label: 'TPS & MSPT', description: 'Tick rate & tick duration' },
      { id: 'jvm_ram', label: 'JVM Process & Heap', description: 'Java PID, CPU %, RSS vs -Xmx' },
      { id: 'storage', label: 'World & Backups Size', description: 'Disk usage for world & backups' },
      { id: 'overload', label: 'Lag Warnings', description: 'Ticks behind overload warnings' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'minecraft',
  },
  minecraft_players: {
    id: 'minecraft_players',
    name: 'Minecraft Player Activity',
    category: 'minecraft',
    dataSource: 'minecraft.slp + logs',
    description: 'Connected players, peak count, recent joins/leaves, session start, and death logs.',
    metrics: [
      { id: 'counts', label: 'Player Count & Peak', description: 'Online / max / session peak' },
      { id: 'online_list', label: 'Active Players', description: 'Connected player sessions' },
      { id: 'recent_events', label: 'Join / Leave / Deaths', description: 'Chronological player events' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'minecraft',
  },
  minecraft_console_mini: {
    id: 'minecraft_console_mini',
    name: 'Minecraft Console Stream',
    category: 'minecraft',
    dataSource: 'minecraft.logs',
    description: 'Live tail of NeoForge latest.log with WARN/ERROR and player event highlights.',
    metrics: [
      { id: 'tail', label: 'Log Tail', description: 'Latest timestamped server entries' },
      { id: 'warnings_only', label: 'Overload & Warn Count', description: 'Server overload indicator' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 6,
    defaultRowSpan: 2,
    detailSection: 'minecraft',
  },
  automations_summary: {
    id: 'automations_summary',
    name: 'Autonomous Tasks',
    category: 'automations',
    dataSource: 'apscheduler',
    description: 'Scheduler active/paused state, last run result, and upcoming jobs.',
    metrics: [
      { id: 'counts', label: 'Scheduler State', description: 'Running / enabled / paused' },
      { id: 'last_run', label: 'Last Run', description: 'Latest completed task outcome' },
      { id: 'upcoming', label: 'Upcoming Tasks', description: 'Next scheduled executions' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'automations',
  },
  integrations_canvas: {
    id: 'integrations_canvas',
    name: 'Integrations & Canvas LMS',
    category: 'integrations',
    dataSource: 'integrations + snapshots',
    description: 'Connected services, Canvas upcoming deadline, and pending Level 2 approvals.',
    metrics: [
      { id: 'connected', label: 'Connected Count', description: 'Verified integrations & last sync' },
      { id: 'canvas_deadline', label: 'Next Canvas Deadline', description: 'Upcoming course assignment' },
      { id: 'approvals', label: 'Pending Approvals', description: 'Queued Level 2 tool actions' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'integrations',
  },
  notifications_summary: {
    id: 'notifications_summary',
    name: 'Alerts & Notifications',
    category: 'logs',
    dataSource: 'sqlite.notifications',
    description: 'Unread notifications, quiet hours state, and recent activity feed.',
    metrics: [
      { id: 'unread', label: 'Unread Alerts', description: 'Notification count & items' },
      { id: 'activity', label: 'Recent Activity', description: 'Latest recorded system events' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 4,
    defaultRowSpan: 1,
    detailSection: 'activity',
  },
  unified_logs_mini: {
    id: 'unified_logs_mini',
    name: 'Unified System Logs',
    category: 'logs',
    dataSource: 'unified_logs',
    description: 'Compact multi-source event stream across Baymax, AI, Minecraft, and System.',
    metrics: [
      { id: 'entries', label: 'Combined Log Tail', description: 'Multi-source log entries' },
    ],
    visualizations: ['compact', 'standard', 'expanded'],
    defaultColSpan: 6,
    defaultRowSpan: 2,
    detailSection: 'console',
  },
};

export const PRESET_LABELS: Record<WorkspacePresetId, string> = {
  overview: 'Overview',
  ai_monitoring: 'AI Monitoring',
  system_monitoring: 'System Monitoring',
  minecraft_server: 'Minecraft Server',
  automations: 'Automations',
  custom: 'Custom',
};

export function createDefaultPresets(): Record<WorkspacePresetId, PadConfig[]> {
  return {
    overview: [
      { id: 'ov-cpu', moduleId: 'system_cpu', colSpan: 4, rowSpan: 1, density: 'compact', collapsed: false, hiddenMetrics: ['per_core'], refreshBehavior: 'stream' },
      { id: 'ov-ai', moduleId: 'ai_runtime', colSpan: 4, rowSpan: 1, density: 'compact', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'ov-mc', moduleId: 'minecraft_health', colSpan: 4, rowSpan: 1, density: 'compact', collapsed: false, hiddenMetrics: ['storage'], refreshBehavior: 'stream' },
      { id: 'ov-auto', moduleId: 'automations_summary', colSpan: 4, rowSpan: 1, density: 'compact', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'ov-int', moduleId: 'integrations_canvas', colSpan: 4, rowSpan: 1, density: 'compact', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'ov-notif', moduleId: 'notifications_summary', colSpan: 4, rowSpan: 1, density: 'compact', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
    ],
    ai_monitoring: [
      { id: 'ai-run', moduleId: 'ai_runtime', colSpan: 6, rowSpan: 1, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'ai-mem', moduleId: 'system_memory', colSpan: 6, rowSpan: 1, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'ai-hist', moduleId: 'ai_latency_history', colSpan: 8, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'ai-logs', moduleId: 'unified_logs_mini', colSpan: 4, rowSpan: 2, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
    ],
    system_monitoring: [
      { id: 'sys-cpu', moduleId: 'system_cpu', colSpan: 4, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'sys-mem', moduleId: 'system_memory', colSpan: 4, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'sys-io', moduleId: 'system_io_gpu', colSpan: 4, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'sys-proc', moduleId: 'system_processes', colSpan: 6, rowSpan: 2, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'sys-logs', moduleId: 'unified_logs_mini', colSpan: 6, rowSpan: 2, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
    ],
    minecraft_server: [
      { id: 'mc-hlth', moduleId: 'minecraft_health', colSpan: 6, rowSpan: 1, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'mc-ply', moduleId: 'minecraft_players', colSpan: 6, rowSpan: 1, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'mc-con', moduleId: 'minecraft_console_mini', colSpan: 8, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'mc-sys', moduleId: 'system_cpu', colSpan: 4, rowSpan: 2, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
    ],
    automations: [
      { id: 'aut-sum', moduleId: 'automations_summary', colSpan: 6, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'aut-int', moduleId: 'integrations_canvas', colSpan: 6, rowSpan: 2, density: 'expanded', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'aut-notif', moduleId: 'notifications_summary', colSpan: 6, rowSpan: 1, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'aut-logs', moduleId: 'unified_logs_mini', colSpan: 6, rowSpan: 1, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
    ],
    custom: [
      { id: 'cus-cpu', moduleId: 'system_cpu', colSpan: 4, rowSpan: 1, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'cus-ai', moduleId: 'ai_runtime', colSpan: 4, rowSpan: 1, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
      { id: 'cus-mc', moduleId: 'minecraft_health', colSpan: 4, rowSpan: 1, density: 'standard', collapsed: false, hiddenMetrics: [], refreshBehavior: 'stream' },
    ],
  };
}

export function createDefaultHomeLayout(): {
  left: HomeMetricModuleConfig[];
  right: HomeMetricModuleConfig[];
  timeWindow: GraphTimeWindow;
} {
  return {
    timeWindow: '5m',
    left: [
      { id: 'hl-cpu', moduleId: 'system_cpu', zone: 'left', showGraph: true, hiddenMetrics: ['per_core'], timeWindow: '5m' },
      { id: 'hl-gpu', moduleId: 'system_gpu', zone: 'left', showGraph: true, hiddenMetrics: [], timeWindow: '5m' },
      { id: 'hl-ram', moduleId: 'system_memory', zone: 'left', showGraph: true, hiddenMetrics: [], timeWindow: '5m' },
      { id: 'hl-ionet', moduleId: 'system_storage_net', zone: 'left', showGraph: true, hiddenMetrics: [], timeWindow: '5m' },
      { id: 'hl-mc', moduleId: 'minecraft_health', zone: 'left', showGraph: true, hiddenMetrics: ['storage'], timeWindow: '5m' },
      { id: 'hl-mc-ply', moduleId: 'minecraft_players', zone: 'left', showGraph: false, hiddenMetrics: [], timeWindow: '5m' },
    ],
    right: [
      { id: 'hr-acad', moduleId: 'academic_overview', zone: 'right', showGraph: false, hiddenMetrics: [], timeWindow: '5m' },
      { id: 'hr-ai', moduleId: 'ai_runtime', zone: 'right', showGraph: true, hiddenMetrics: [], timeWindow: '5m' },
      { id: 'hr-ai-hist', moduleId: 'ai_latency_history', zone: 'right', showGraph: true, hiddenMetrics: ['recent_runs'], timeWindow: '15m' },
      { id: 'hr-auto', moduleId: 'automations_summary', zone: 'right', showGraph: false, hiddenMetrics: [], timeWindow: '5m' },
    ],
  };
}

export function createDefaultWorkspace(): WorkspaceState {
  return {
    theme: 'light',
    activePreset: 'overview',
    presets: createDefaultPresets(),
    refreshIntervalMs: 3000,
    homeLayout: createDefaultHomeLayout(),
  };
}
