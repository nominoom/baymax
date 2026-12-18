import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  Bell,
  Box,
  Brain,
  CalendarClock,
  CheckCheck,
  Cpu,
  History,
  Home,
  MessageSquare,
  Moon,
  OctagonX,
  Pencil,
  Plug,
  Play,
  Settings,
  Sun,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { BaymaxFaceState, NavSection, NotificationEntry } from '../../types';
import { api } from '../../lib/api';
import { useTelemetry } from '../../context/TelemetryContext';

interface TopNavProps {
  activeSection: NavSection;
  onSelectSection: (section: NavSection) => void;
  backendReachable: boolean;
  ollamaConnected: boolean;
  selectedModel: string;
  faceState: BaymaxFaceState;
  pendingApprovalsCount: number;
  memoryCandidatesCount: number;
  unreadNotificationsCount: number;
  quietHoursActive: boolean;
  onNotificationsUpdated: () => void;
}

export const TopNav: React.FC<TopNavProps> = ({
  activeSection,
  onSelectSection,
  pendingApprovalsCount,
  memoryCandidatesCount,
  unreadNotificationsCount,
  quietHoursActive,
  onNotificationsUpdated,
}) => {
  const { workspace, setTheme, editMode, setEditMode, telemetry, refreshTelemetry } = useTelemetry();
  const popoverRef = useRef<HTMLDivElement>(null);
  const [notifOpen, setNotifOpen] = useState(false);
  const [notifications, setNotifications] = useState<NotificationEntry[]>([]);
  const [loadingNotif, setLoadingNotif] = useState(false);
  const [stopBusy, setStopBusy] = useState(false);

  const emergencyActive = Boolean(telemetry?.agent?.emergency_stop?.active);
  const activeAgentCount = telemetry?.agent?.active_count || 0;

  const handleToggleEmergencyStop = async () => {
    setStopBusy(true);
    try {
      if (emergencyActive) {
        await api.clearEmergencyStop();
      } else {
        await api.triggerEmergencyStop('User triggered Emergency STOP from navigation bar');
      }
      await refreshTelemetry();
    } catch {
      // ignore
    } finally {
      setStopBusy(false);
    }
  };

  const loadNotifications = async () => {
    setLoadingNotif(true);
    try {
      const data = await api.getNotifications();
      setNotifications(data.notifications);
    } catch {
      // ignore if backend down
    } finally {
      setLoadingNotif(false);
    }
  };

  useEffect(() => {
    if (notifOpen) loadNotifications();
  }, [notifOpen, unreadNotificationsCount]);

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (notifOpen && popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
        setNotifOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, [notifOpen]);

  const mcOnline = telemetry?.minecraft?.online;

  const navItems: {
    id: NavSection;
    label: string;
    icon: React.ReactNode;
    badge?: number;
    dot?: boolean;
  }[] = [
      { id: 'home', label: 'Home', icon: <Home className="w-3.5 h-3.5" /> },
      { id: 'chat', label: 'Chat', icon: <MessageSquare className="w-3.5 h-3.5" /> },
      { id: 'automations', label: 'Automations', icon: <CalendarClock className="w-3.5 h-3.5" /> },
      {
        id: 'memory',
        label: 'Memory',
        icon: <Brain className="w-3.5 h-3.5" />,
        badge: memoryCandidatesCount > 0 ? memoryCandidatesCount : undefined,
      },
      { id: 'activity', label: 'Activity', icon: <History className="w-3.5 h-3.5" /> },
      {
        id: 'integrations',
        label: 'Integrations',
        icon: <Plug className="w-3.5 h-3.5" />,
        badge: pendingApprovalsCount > 0 ? pendingApprovalsCount : undefined,
      },
      { id: 'modules', label: 'Modules', icon: <Box className="w-3.5 h-3.5" /> },
      { id: 'system', label: 'System', icon: <Cpu className="w-3.5 h-3.5" /> },
      {
        id: 'minecraft',
        label: 'Minecraft',
        icon: <Box className="w-3.5 h-3.5" />,
        dot: Boolean(mcOnline),
      },
      { id: 'console', label: 'Console Logs', icon: <Terminal className="w-3.5 h-3.5" /> },
      { id: 'settings', label: 'Settings', icon: <Settings className="w-3.5 h-3.5" /> },
    ];

  return (
    <div className="fixed top-3.5 left-1/2 -translate-x-1/2 z-50 max-w-[96vw]">
      <nav
        aria-label="Primary navigation"
        className="rounded-full px-2 py-1 border border-[var(--border-subtle)] bg-[var(--pill-bg)] backdrop-blur-md flex items-center gap-0.5"
      >
        {navItems.map((item) => {
          const active = activeSection === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectSection(item.id)}
              title={item.label}
              aria-label={item.label}
              aria-current={active ? 'page' : undefined}
              className={`group relative px-2.5 py-1.5 rounded-full flex items-center justify-center transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-[var(--text-primary)] ${active
                ? 'bg-[var(--accent)] text-[var(--accent-contrast)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-inset)]'
                }`}
            >
              {item.icon}
              {item.dot && !active && (
                <span
                  className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full"
                  style={{ backgroundColor: 'var(--status-ok)' }}
                />
              )}
              {item.badge !== undefined && (
                <span
                  className="absolute -top-0.5 -right-0.5 min-w-[13px] h-3.5 px-1 rounded-full text-[9px] os-mono flex items-center justify-center"
                  style={{ backgroundColor: 'var(--status-warn)', color: '#fff' }}
                >
                  {item.badge}
                </span>
              )}
              <span className="pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity absolute top-full mt-1.5 px-2 py-0.5 rounded bg-[var(--accent)] text-[var(--accent-contrast)] text-[10px] os-mono whitespace-nowrap">
                {item.label}
              </span>
            </button>
          );
        })}

        <span className="w-px h-4 bg-[var(--border-subtle)] mx-1" aria-hidden="true" />

        <button
          type="button"
          disabled={stopBusy}
          onClick={handleToggleEmergencyStop}
          title={emergencyActive ? 'Emergency STOP Active — Click to Resume Tools' : 'Emergency STOP — Halt all agent actions'}
          aria-label={emergencyActive ? 'Resume Agent Tools' : 'Emergency STOP'}
          className={`group relative px-2.5 py-1.5 rounded-full flex items-center gap-1 text-[10px] os-mono uppercase tracking-wider transition-colors ${
            emergencyActive
              ? 'bg-red-600 text-white'
              : activeAgentCount > 0
                ? 'text-red-500 hover:bg-red-500/10'
                : 'text-[var(--text-secondary)] hover:text-red-500 hover:bg-[var(--surface-inset)]'
          }`}
        >
          {emergencyActive ? <Play className="w-3 h-3" /> : <OctagonX className="w-3.5 h-3.5" />}
          <span className="hidden sm:inline">{emergencyActive ? 'Stopped' : 'STOP'}</span>
        </button>

        {activeSection === 'home' && (
          <button
            type="button"
            onClick={() => setEditMode(!editMode)}
            title={editMode ? 'Finish Editing Layout' : 'Edit Layout'}
            aria-label="Edit layout"
            className={`group relative px-2 py-1.5 rounded-full transition-colors ${editMode
              ? 'bg-[var(--accent)] text-[var(--accent-contrast)]'
              : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-inset)]'
              }`}
          >
            <Pencil className="w-3.5 h-3.5" />
            <span className="pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity absolute top-full mt-1.5 px-2 py-0.5 rounded bg-[var(--accent)] text-[var(--accent-contrast)] text-[10px] os-mono whitespace-nowrap">
              {editMode ? 'Done Editing' : 'Edit Layout'}
            </span>
          </button>
        )}

        <button
          type="button"
          onClick={() => setTheme(workspace.theme === 'light' ? 'dark' : 'light')}
          title={workspace.theme === 'light' ? 'Switch to Dark Theme' : 'Switch to Light Gray Theme'}
          aria-label="Toggle color theme"
          className="group relative px-2 py-1.5 rounded-full text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-inset)] transition-colors"
        >
          {workspace.theme === 'light' ? (
            <Moon className="w-3.5 h-3.5" />
          ) : (
            <Sun className="w-3.5 h-3.5" />
          )}
        </button>

        {/* Notifications trigger */}
        <div className="relative" ref={popoverRef}>
          <button
            type="button"
            onClick={() => setNotifOpen((prev) => !prev)}
            title="Notifications"
            aria-label="Notifications"
            className="relative px-2 py-1.5 rounded-full text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-inset)] transition-colors"
          >
            <Bell className="w-3.5 h-3.5" />
            {unreadNotificationsCount > 0 && (
              <span
                className="absolute top-1 right-1 w-1.5 h-1.5 rounded-full"
                style={{ backgroundColor: 'var(--status-warn)' }}
              />
            )}
          </button>

          {notifOpen && (
            <div className="absolute right-0 mt-2.5 w-80 sm:w-96 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-primary)] shadow-lg z-50 overflow-hidden">
              <div className="px-3 py-2 border-b border-[var(--border-subtle)] bg-[var(--bg-secondary)] flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="os-label">Notifications</span>
                  {quietHoursActive && (
                    <span className="text-[10px] os-mono text-[var(--text-muted)]">[Quiet]</span>
                  )}
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={async () => {
                      await api.markAllNotificationsRead();
                      loadNotifications();
                      onNotificationsUpdated();
                    }}
                    className="p-1 rounded hover:bg-[var(--surface-panel)] text-[var(--text-secondary)]"
                    title="Mark all read"
                  >
                    <CheckCheck className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      await api.clearNotifications();
                      setNotifications([]);
                      onNotificationsUpdated();
                    }}
                    className="p-1 rounded hover:bg-[var(--surface-panel)] text-[var(--text-secondary)]"
                    title="Clear all"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setNotifOpen(false)}
                    className="p-1 rounded hover:bg-[var(--surface-panel)] text-[var(--text-secondary)]"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>

              <div className="max-h-72 overflow-y-auto divide-y divide-[var(--border-subtle)]">
                {loadingNotif ? (
                  <div className="p-4 text-xs text-[var(--text-muted)] flex items-center gap-2">
                    <Activity className="w-3.5 h-3.5 animate-spin" /> Loading...
                  </div>
                ) : notifications.length === 0 ? (
                  <div className="p-6 text-center text-xs text-[var(--text-muted)]">
                    No active notifications.
                  </div>
                ) : (
                  notifications.map((n) => (
                    <div key={n.id} className={`p-3 text-xs space-y-1 ${n.read ? 'opacity-65' : ''}`}>
                      <div className="flex items-start justify-between gap-2">
                        <span className="font-medium text-[var(--text-primary)]">{n.title}</span>
                        <button
                          type="button"
                          onClick={async () => {
                            await api.dismissNotification(n.id);
                            loadNotifications();
                            onNotificationsUpdated();
                          }}
                          className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </div>
                      <p className="text-[11px] text-[var(--text-secondary)]">{n.message}</p>
                      <div className="text-[10px] os-mono text-[var(--text-muted)]">
                        {new Date(n.created_at).toLocaleString()}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      </nav>
    </div>
  );
};
