import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react';
import { api } from '../lib/api';
import { createDefaultHomeLayout, createDefaultWorkspace } from '../lib/modules';
import type {
  GraphTimeWindow,
  HomeMetricModuleConfig,
  LiveTelemetry,
  PadConfig,
  UnifiedLogEntry,
  WorkspacePresetId,
  WorkspaceState,
} from '../types';

const LOCAL_STORAGE_KEY = 'baymax_os_workspace_v2';

interface TelemetryContextValue {
  telemetry: LiveTelemetry | null;
  backendReachable: boolean;
  telemetryError: string | null;
  wsConnected: boolean;
  isPageVisible: boolean;
  recentLogs: UnifiedLogEntry[];
  refreshTelemetry: () => Promise<void>;
  workspace: WorkspaceState;
  editMode: boolean;
  setEditMode: (editing: boolean) => void;
  setTheme: (theme: 'light' | 'dark') => void;
  setRefreshIntervalMs: (ms: number) => void;
  selectPreset: (preset: WorkspacePresetId) => void;
  updateActivePads: (updater: (pads: PadConfig[]) => PadConfig[]) => void;
  resetPreset: (preset?: WorkspacePresetId) => void;
  detailPadId: string | null;
  setDetailPadId: (padId: string | null) => void;
  updateHomeModule: (zone: 'left' | 'right', id: string, patch: Partial<HomeMetricModuleConfig>) => void;
  reorderHomeZone: (zone: 'left' | 'right', fromId: string, toId: string) => void;
  addHomeModule: (zone: 'left' | 'right', moduleId: string) => void;
  removeHomeModule: (zone: 'left' | 'right', id: string) => void;
  setHomeTimeWindow: (tw: GraphTimeWindow) => void;
  resetHomeLayout: () => void;
}

const TelemetryContext = createContext<TelemetryContextValue | null>(null);

function loadInitialWorkspace(): WorkspaceState {
  const def = createDefaultWorkspace();
  try {
    const raw = window.localStorage.getItem(LOCAL_STORAGE_KEY);
    if (!raw) return def;
    const parsed = JSON.parse(raw) as Partial<WorkspaceState>;
    return {
      theme: parsed.theme === 'dark' ? 'dark' : 'light',
      activePreset: parsed.activePreset || 'overview',
      presets: { ...def.presets, ...(parsed.presets || {}) },
      refreshIntervalMs:
        typeof parsed.refreshIntervalMs === 'number'
          ? Math.max(1500, Math.min(30000, parsed.refreshIntervalMs))
          : 3000,
      homeLayout: parsed.homeLayout
        ? {
            timeWindow: parsed.homeLayout.timeWindow || '5m',
            left: parsed.homeLayout.left || def.homeLayout!.left,
            right: parsed.homeLayout.right || def.homeLayout!.right,
          }
        : def.homeLayout,
    };
  } catch {
    return def;
  }
}

export const TelemetryProvider: React.FC<{ children: React.ReactNode }> = ({
  children,
}) => {
  const [telemetry, setTelemetry] = useState<LiveTelemetry | null>(null);
  const [backendReachable, setBackendReachable] = useState(true);
  const [telemetryError, setTelemetryError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [isPageVisible, setIsPageVisible] = useState(
    typeof document !== 'undefined' ? !document.hidden : true
  );
  const [recentLogs, setRecentLogs] = useState<UnifiedLogEntry[]>([]);
  const [workspace, setWorkspace] = useState<WorkspaceState>(loadInitialWorkspace);
  const [editMode, setEditMode] = useState(false);
  const [detailPadId, setDetailPadId] = useState<string | null>(null);

  const inFlightRef = useRef(false);
  const wsRef = useRef<WebSocket | null>(null);
  const saveTimerRef = useRef<number | null>(null);

  // Sync HTML data-theme attribute cleanly
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', workspace.theme);
  }, [workspace.theme]);

  // Hydrate persistent SQLite workspace settings once at boot
  useEffect(() => {
    api
      .getWorkspace()
      .then((res) => {
        if (res.workspace) {
          const def = createDefaultWorkspace();
          const merged: WorkspaceState = {
            theme: res.workspace.theme === 'dark' ? 'dark' : 'light',
            activePreset: res.workspace.activePreset || 'overview',
            presets: { ...def.presets, ...(res.workspace.presets || {}) },
            refreshIntervalMs: res.workspace.refreshIntervalMs || 3000,
            homeLayout: res.workspace.homeLayout
              ? {
                  timeWindow: res.workspace.homeLayout.timeWindow || '5m',
                  left: res.workspace.homeLayout.left || def.homeLayout!.left,
                  right: res.workspace.homeLayout.right || def.homeLayout!.right,
                }
              : def.homeLayout,
          };
          setWorkspace(merged);
          window.localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(merged));
        }
      })
      .catch(() => {
        // Offline or uninitialized -> keep local cache
      });
  }, []);

  const persistWorkspace = useCallback((next: WorkspaceState) => {
    try {
      window.localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(next));
    } catch {
      // ignore storage quota
    }
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current);
    }
    saveTimerRef.current = window.setTimeout(() => {
      api.saveWorkspace(next).catch(() => {
        // retry on next edit if offline
      });
    }, 280);
  }, []);

  const updateWorkspace = useCallback(
    (updater: (prev: WorkspaceState) => WorkspaceState) => {
      setWorkspace((prev) => {
        const next = updater(prev);
        persistWorkspace(next);
        return next;
      });
    },
    [persistWorkspace]
  );

  const setTheme = useCallback(
    (theme: 'light' | 'dark') => {
      updateWorkspace((prev) => ({ ...prev, theme }));
    },
    [updateWorkspace]
  );

  const setRefreshIntervalMs = useCallback(
    (ms: number) => {
      const clamped = Math.max(1500, Math.min(30000, ms));
      updateWorkspace((prev) => ({ ...prev, refreshIntervalMs: clamped }));
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ interval_ms: clamped }));
      }
    },
    [updateWorkspace]
  );

  const selectPreset = useCallback(
    (preset: WorkspacePresetId) => {
      updateWorkspace((prev) => ({ ...prev, activePreset: preset }));
    },
    [updateWorkspace]
  );

  const updateActivePads = useCallback(
    (updater: (pads: PadConfig[]) => PadConfig[]) => {
      updateWorkspace((prev) => {
        const currentPads = prev.presets[prev.activePreset] || [];
        return {
          ...prev,
          presets: {
            ...prev.presets,
            [prev.activePreset]: updater(currentPads),
          },
        };
      });
    },
    [updateWorkspace]
  );

  const resetPreset = useCallback(
    (preset?: WorkspacePresetId) => {
      const def = createDefaultWorkspace();
      updateWorkspace((prev) => {
        const target = preset || prev.activePreset;
        return {
          ...prev,
          presets: {
            ...prev.presets,
            [target]: def.presets[target],
          },
        };
      });
    },
    [updateWorkspace]
  );

  const updateHomeModule = useCallback(
    (zone: 'left' | 'right', id: string, patch: Partial<HomeMetricModuleConfig>) => {
      updateWorkspace((prev) => {
        const layout = prev.homeLayout || createDefaultHomeLayout();
        return {
          ...prev,
          homeLayout: {
            ...layout,
            [zone]: layout[zone].map((item) =>
              item.id === id ? { ...item, ...patch } : item
            ),
          },
        };
      });
    },
    [updateWorkspace]
  );

  const reorderHomeZone = useCallback(
    (zone: 'left' | 'right', fromId: string, toId: string) => {
      if (fromId === toId) return;
      updateWorkspace((prev) => {
        const layout = prev.homeLayout || createDefaultHomeLayout();
        const list = [...layout[zone]];
        const fromIdx = list.findIndex((i) => i.id === fromId);
        const toIdx = list.findIndex((i) => i.id === toId);
        if (fromIdx < 0 || toIdx < 0) return prev;
        const [moved] = list.splice(fromIdx, 1);
        list.splice(toIdx, 0, moved);
        return { ...prev, homeLayout: { ...layout, [zone]: list } };
      });
    },
    [updateWorkspace]
  );

  const addHomeModule = useCallback(
    (zone: 'left' | 'right', moduleId: string) => {
      updateWorkspace((prev) => {
        const layout = prev.homeLayout || createDefaultHomeLayout();
        const newItem: HomeMetricModuleConfig = {
          id: `hm-${Date.now().toString(36)}`,
          moduleId,
          zone,
          showGraph: true,
          hiddenMetrics: [],
          timeWindow: layout.timeWindow || '5m',
        };
        return {
          ...prev,
          homeLayout: { ...layout, [zone]: [...layout[zone], newItem] },
        };
      });
    },
    [updateWorkspace]
  );

  const removeHomeModule = useCallback(
    (zone: 'left' | 'right', id: string) => {
      updateWorkspace((prev) => {
        const layout = prev.homeLayout || createDefaultHomeLayout();
        return {
          ...prev,
          homeLayout: {
            ...layout,
            [zone]: layout[zone].filter((item) => item.id !== id),
          },
        };
      });
    },
    [updateWorkspace]
  );

  const setHomeTimeWindow = useCallback(
    (tw: GraphTimeWindow) => {
      updateWorkspace((prev) => {
        const layout = prev.homeLayout || createDefaultHomeLayout();
        return { ...prev, homeLayout: { ...layout, timeWindow: tw } };
      });
    },
    [updateWorkspace]
  );

  const resetHomeLayout = useCallback(() => {
    updateWorkspace((prev) => ({
      ...prev,
      homeLayout: createDefaultHomeLayout(),
    }));
  }, [updateWorkspace]);

  const refreshTelemetry = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      const data = await api.getTelemetry();
      setTelemetry(data);
      setBackendReachable(true);
      setTelemetryError(null);
    } catch (err: any) {
      setBackendReachable(false);
      setTelemetryError(err?.message || 'Unable to reach Baymax backend on port 8420.');
    } finally {
      inFlightRef.current = false;
    }
  }, []);

  // Track Page Visibility to pause heavy visuals & avoid unnecessary polling when hidden
  useEffect(() => {
    const onVis = () => setIsPageVisible(!document.hidden);
    document.addEventListener('visibilitychange', onVis);
    return () => document.removeEventListener('visibilitychange', onVis);
  }, []);

  // Centralized WebSocket stream with automatic REST polling fallback
  useEffect(() => {
    if (!isPageVisible) return;

    let cancelled = false;
    let pollTimer: number | null = null;
    let reconnectTimer: number | null = null;

    const startRestFallback = () => {
      if (pollTimer !== null) return;
      refreshTelemetry();
      pollTimer = window.setInterval(refreshTelemetry, workspace.refreshIntervalMs);
    };

    const stopRestFallback = () => {
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
    };

    const connectWs = () => {
      if (cancelled) return;
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = `${proto}//${window.location.host}/ws/telemetry`;
      try {
        const ws = new WebSocket(wsUrl);
        wsRef.current = ws;

        ws.onopen = () => {
          if (cancelled) return;
          setWsConnected(true);
          setBackendReachable(true);
          setTelemetryError(null);
          stopRestFallback();
          ws.send(JSON.stringify({ interval_ms: workspace.refreshIntervalMs }));
        };

        ws.onmessage = (ev) => {
          if (cancelled) return;
          try {
            const payload = JSON.parse(ev.data) as LiveTelemetry;
            setTelemetry(payload);
            setBackendReachable(true);
            setTelemetryError(null);
          } catch {
            // ignore malformed frame
          }
        };

        ws.onerror = () => {
          setWsConnected(false);
        };

        ws.onclose = () => {
          setWsConnected(false);
          wsRef.current = null;
          if (!cancelled) {
            startRestFallback();
            reconnectTimer = window.setTimeout(connectWs, 5000);
          }
        };
      } catch {
        startRestFallback();
      }
    };

    refreshTelemetry();
    connectWs();

    return () => {
      cancelled = true;
      stopRestFallback();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [isPageVisible, workspace.refreshIntervalMs, refreshTelemetry]);

  // Lightweight tail fetch for unified logs mini pad (only when visible)
  useEffect(() => {
    if (!isPageVisible) return;
    let active = true;
    const fetchTail = () => {
      api
        .getUnifiedLogs({ limit: 35 })
        .then((res) => {
          if (active) setRecentLogs(res.entries);
        })
        .catch(() => {});
    };
    fetchTail();
    const timer = window.setInterval(fetchTail, Math.max(4000, workspace.refreshIntervalMs));
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [isPageVisible, workspace.refreshIntervalMs]);

  return (
    <TelemetryContext.Provider
      value={{
        telemetry,
        backendReachable,
        telemetryError,
        wsConnected,
        isPageVisible,
        recentLogs,
        refreshTelemetry,
        workspace,
        editMode,
        setEditMode,
        setTheme,
        setRefreshIntervalMs,
        selectPreset,
        updateActivePads,
        resetPreset,
        detailPadId,
        setDetailPadId,
        updateHomeModule,
        reorderHomeZone,
        addHomeModule,
        removeHomeModule,
        setHomeTimeWindow,
        resetHomeLayout,
      }}
    >
      {children}
    </TelemetryContext.Provider>
  );
};

export function useTelemetry(): TelemetryContextValue {
  const ctx = useContext(TelemetryContext);
  if (!ctx) throw new Error('useTelemetry must be used inside TelemetryProvider');
  return ctx;
}
