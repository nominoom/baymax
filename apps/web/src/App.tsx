import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { TopNav } from './components/layout/TopNav';
import { HomeView } from './components/home/HomeView';
import { ChatView } from './components/chat/ChatView';
import { MinecraftView } from './components/minecraft/MinecraftView';
import { UnifiedLogsView } from './components/console/UnifiedLogsView';
import { AutomationsView } from './components/automations/AutomationsView';
import { MemoryView } from './components/memory/MemoryView';
import { ActivityView } from './components/activity/ActivityView';
import { IntegrationsView } from './components/integrations/IntegrationsView';
import { ModulesView } from './components/modules/ModulesView';
import { SystemView } from './components/system/SystemView';
import { SettingsView } from './components/settings/SettingsView';
import { BaymaxFaceState, NavSection } from './types';
import { resolveBaymaxFaceState } from './lib/faceStateMachine';
import { TelemetryProvider, useTelemetry } from './context/TelemetryContext';

const BaymaxWorkspaceShell: React.FC = () => {
  const {
    telemetry,
    backendReachable,
    telemetryError,
    refreshTelemetry,
  } = useTelemetry();

  const [activeSection, setActiveSection] = useState<NavSection>('home');
  const [selectedModel, setSelectedModel] = useState('gpt-5.4-mini');
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);

  const [voicePhase, setVoicePhase] = useState<
    'idle' | 'wake_detected' | 'listening' | 'followup' | 'interrupted' | 'transcribing' | 'error'
  >('idle');
  const [chatPhase, setChatPhase] = useState<
    'idle' | 'thinking' | 'responding' | 'error'
  >('idle');
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [speakingLevel, setSpeakingLevel] = useState(0);
  const [transientSuccess, setTransientSuccess] = useState(false);
  const successTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (telemetry?.ai_engine?.selected_model) {
      setSelectedModel(telemetry.ai_engine.selected_model);
    }
  }, [telemetry?.ai_engine?.selected_model]);

  useEffect(() => {
    return () => {
      if (successTimerRef.current !== null) {
        window.clearTimeout(successTimerRef.current);
      }
    };
  }, []);

  const triggerTransientSuccess = useCallback(() => {
    if (successTimerRef.current !== null) {
      window.clearTimeout(successTimerRef.current);
    }
    setTransientSuccess(true);
    successTimerRef.current = window.setTimeout(() => {
      setTransientSuccess(false);
      successTimerRef.current = null;
    }, 2200);
  }, []);

  const faceState: BaymaxFaceState = useMemo(
    () =>
      resolveBaymaxFaceState({
        backendReachable,
        ollamaConnected: Boolean(telemetry?.ai_engine.connected),
        voicePhase,
        chatPhase,
        isSpeaking,
        transientSuccess,
        automationRunningCount: telemetry?.automations.running_count ?? 0,
        activeToolCount: telemetry?.tools?.active_count ?? 0,
      }),
    [
      backendReachable,
      telemetry,
      voicePhase,
      chatPhase,
      isSpeaking,
      transientSuccess,
    ]
  );

  const ollamaStatusForChat = useMemo(() => {
    if (!telemetry) return null;
    return {
      connected: telemetry.ai_engine.connected,
      base_url: telemetry.ai_engine.base_url,
      latency_ms: telemetry.ai_engine.latency_ms,
      models: telemetry.ai_engine.models,
      running_models: telemetry.ai_engine.running_models,
      error: telemetry.ai_engine.error,
    };
  }, [telemetry]);

  return (
    <div className="os-shell relative flex flex-col h-screen w-screen overflow-hidden">
      <TopNav
        activeSection={activeSection}
        onSelectSection={(sec) => {
          setActiveSection(sec);
          if (sec === 'home' || sec === 'system' || sec === 'minecraft') {
            refreshTelemetry();
          }
        }}
        backendReachable={backendReachable}
        ollamaConnected={Boolean(telemetry?.ai_engine.connected)}
        selectedModel={selectedModel}
        faceState={faceState}
        pendingApprovalsCount={telemetry?.ui.pending_approvals ?? 0}
        memoryCandidatesCount={telemetry?.ui.memories_candidates ?? 0}
        unreadNotificationsCount={telemetry?.ui.notifications_unread ?? 0}
        quietHoursActive={Boolean(telemetry?.ui.quiet_hours_active)}
        onNotificationsUpdated={refreshTelemetry}
      />

      <main className={`flex-1 h-full overflow-hidden ${activeSection === 'home' ? '' : 'pt-14'}`}>
        {activeSection === 'home' && (
          <HomeView
            telemetry={telemetry}
            backendReachable={backendReachable}
            telemetryError={telemetryError}
            faceState={faceState}
            speakingLevel={speakingLevel}
            selectedModel={selectedModel}
            activeConversationId={activeConversationId}
            onSelectConversation={setActiveConversationId}
            onModelChange={setSelectedModel}
            onNavigate={setActiveSection}
            onVoiceStateChange={setVoicePhase}
            onChatPhaseChange={setChatPhase}
            onTransientSuccess={triggerTransientSuccess}
            onSpeakingChange={(speaking, level = 0) => {
              setIsSpeaking(speaking);
              setSpeakingLevel(level);
            }}
            onRefreshTelemetry={refreshTelemetry}
          />
        )}

        {activeSection === 'chat' && (
          <ChatView
            ollamaStatus={ollamaStatusForChat}
            selectedModel={selectedModel}
            activeConversationId={activeConversationId}
            onActiveConversationChange={setActiveConversationId}
            onChatPhaseChange={setChatPhase}
            onTransientSuccess={triggerTransientSuccess}
            onModelChange={setSelectedModel}
            onMemoryCandidateCreated={refreshTelemetry}
          />
        )}

        {activeSection === 'minecraft' && <MinecraftView />}

        {activeSection === 'console' && <UnifiedLogsView />}

        {activeSection === 'automations' && (
          <AutomationsView onAutomationsChanged={refreshTelemetry} />
        )}

        {activeSection === 'memory' && (
          <MemoryView onMemoryChanged={refreshTelemetry} />
        )}

        {activeSection === 'activity' && <ActivityView />}

        {activeSection === 'integrations' && (
          <IntegrationsView onApprovalUpdated={refreshTelemetry} />
        )}

        {activeSection === 'modules' && <ModulesView />}

        {activeSection === 'system' && <SystemView />}

        {activeSection === 'settings' && (
          <SettingsView onSettingsSaved={refreshTelemetry} />
        )}
      </main>
    </div>
  );
};

class UIErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { error: Error | null }
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  render() {
    if (this.state.error) {
      return (
        <div className="h-screen w-screen flex flex-col items-center justify-center p-6 bg-[var(--bg-primary)] text-[var(--text-primary)] space-y-3">
          <div className="text-sm font-semibold">Baymax UI Recovered From a Render Error</div>
          <pre className="text-xs os-mono p-3 rounded border border-[var(--border-subtle)] max-w-xl overflow-x-auto">
            {this.state.error.message}
          </pre>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="px-3 py-1.5 text-xs os-btn rounded"
          >
            Reload Interface
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

export const App: React.FC = () => (
  <UIErrorBoundary>
    <TelemetryProvider>
      <BaymaxWorkspaceShell />
    </TelemetryProvider>
  </UIErrorBoundary>
);

export default App;
