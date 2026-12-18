import React, { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  AlertCircle,
  Bot,
  Brain,
  CalendarClock,
  ChevronDown,
  ChevronRight,
  Copy,
  Check,
  FileText,
  MessageSquarePlus,
  PanelLeft,
  Paperclip,
  Pin,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  Sparkles,
  Square,
  Trash2,
  User,
  Volume2,
  VolumeX,
  Wrench,
  X,
} from 'lucide-react';
import {
  AttachmentItem,
  ChatMessage,
  Conversation,
  OllamaStatus,
  ScheduledTaskItem,
} from '../../types';
import { api, streamChatMessage } from '../../lib/api';
import { NeuralTtsPlayer } from '../../lib/neuralTtsPlayer';

interface ChatViewProps {
  ollamaStatus: OllamaStatus | null;
  selectedModel: string;
  activeConversationId?: string | null;
  onActiveConversationChange?: (id: string | null) => void;
  onChatPhaseChange?: (phase: 'idle' | 'thinking' | 'responding' | 'error') => void;
  onTransientSuccess?: () => void;
  onModelChange: (model: string) => void;
  onMemoryCandidateCreated: () => void;
}

export const ChatView: React.FC<ChatViewProps> = ({
  ollamaStatus,
  selectedModel,
  activeConversationId: externalConvId,
  onActiveConversationChange,
  onChatPhaseChange,
  onTransientSuccess,
  onModelChange,
  onMemoryCandidateCreated,
}) => {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(externalConvId ?? null);
  const [showSidebarMobile, setShowSidebarMobile] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [inputText, setInputText] = useState('');
  const [attachments, setAttachments] = useState<AttachmentItem[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [enableThinking, setEnableThinking] = useState(false);
  const [desktopMode, setDesktopMode] = useState(false);
  const [lastTurnCostUsd, setLastTurnCostUsd] = useState<number | null>(null);
  const [speakingMsgId, setSpeakingMsgId] = useState<string | null>(null);
  const ttsPlayerRef = useRef<NeuralTtsPlayer | null>(null);
  const [expandedThinking, setExpandedThinking] = useState<Record<string, boolean>>({});
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [memoryToast, setMemoryToast] = useState<string | null>(null);
  const [pendingAutomation, setPendingAutomation] = useState<ScheduledTaskItem | null>(null);
  const [pendingForgetMemories, setPendingForgetMemories] = useState<
    { id: string; content: string; category: string }[]
  >([]);
  const [pendingMemoryCandidates, setPendingMemoryCandidates] = useState<
    { id: string; content: string; category: string; sensitivity?: string }[]
  >([]);
  const [recentToolEvents, setRecentToolEvents] = useState<
    { tool_id: string; status: string; summary?: string; error?: string }[]
  >([]);
  const [pendingToolApprovals, setPendingToolApprovals] = useState<
    { id: string; tool_id: string; tool_name: string; parameters: Record<string, any>; reason: string }[]
  >([]);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (externalConvId && externalConvId !== activeConvId) {
      setActiveConvId(externalConvId);
    }
  }, [externalConvId]);

  const selectConv = (id: string | null) => {
    setActiveConvId(id);
    onActiveConversationChange?.(id);
    setShowSidebarMobile(false);
  };

  const loadConversations = async (query?: string) => {
    try {
      const list = await api.listConversations(query);
      setConversations(list);
      if (!activeConvId && !externalConvId && list.length > 0) {
        selectConv(list[0].id);
      }
    } catch (err: any) {
      setErrorBanner(err.message || 'Failed to load conversations');
    }
  };

  useEffect(() => {
    loadConversations();
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => {
      loadConversations(searchQuery);
    }, 200);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  useEffect(() => {
    if (!activeConvId) {
      setMessages([]);
      return;
    }
    api
      .getConversation(activeConvId)
      .then((conv) => {
        setMessages(conv.messages || []);
      })
      .catch((err) => {
        setErrorBanner(err.message);
      });
  }, [activeConvId]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isStreaming]);

  useEffect(() => {
    const player = new NeuralTtsPlayer({
      onSpeakingChange: (speaking) => {
        if (!speaking) setSpeakingMsgId(null);
      },
    });
    ttsPlayerRef.current = player;
    api
      .getTtsStatus()
      .then((status) => {
        if (typeof status?.volume === 'number') {
          player.setVolume(status.volume);
        }
      })
      .catch(() => {
        // ignore status fetch error
      });
    return () => {
      player.dispose();
      ttsPlayerRef.current = null;
    };
  }, []);

  const handleCreateConversation = async () => {
    try {
      const created = await api.createConversation('New Conversation', selectedModel);
      setConversations((prev) => [created, ...prev]);
      selectConv(created.id);
      setMessages([]);
      setErrorBanner(null);
    } catch (err: any) {
      setErrorBanner(err.message);
    }
  };

  const handleDeleteConversation = async (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    try {
      await api.deleteConversation(id);
      const updated = conversations.filter((c) => c.id !== id);
      setConversations(updated);
      if (activeConvId === id) {
        selectConv(updated.length > 0 ? updated[0].id : null);
      }
    } catch (err: any) {
      setErrorBanner(err.message);
    }
  };

  const handleTogglePin = async (conv: Conversation, e: React.MouseEvent) => {
    e.stopPropagation();
    try {
      const updated = await api.updateConversation(conv.id, { pinned: !conv.pinned });
      setConversations((prev) =>
        prev
          .map((c) => (c.id === conv.id ? updated : c))
          .sort((a, b) => Number(b.pinned) - Number(a.pinned))
      );
    } catch (err: any) {
      setErrorBanner(err.message);
    }
  };

  const handleFileAttach = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files || files.length === 0) return;

    const newItems: AttachmentItem[] = [];
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      try {
        const text = await f.text();
        newItems.push({
          name: f.name,
          content: text.slice(0, 12000),
          size_bytes: f.size,
        });
      } catch {
        // ignore binary
      }
    }
    setAttachments((prev) => [...prev, ...newItems]);
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const handleSendMessage = async (retryMsgId?: string) => {
    if (isStreaming) return;
    const textToSend = inputText.trim();
    if (!retryMsgId && !textToSend && attachments.length === 0) return;

    setErrorBanner(null);
    let targetConvId = activeConvId;

    try {
      if (!targetConvId) {
        const created = await api.createConversation('New Conversation', selectedModel);
        setConversations((prev) => [created, ...prev]);
        targetConvId = created.id;
        selectConv(created.id);
      }

      const currentAttachments = [...attachments];
      if (!retryMsgId) {
        setInputText('');
        setAttachments([]);
      }

      setIsStreaming(true);
      onChatPhaseChange?.('thinking');
      let gotFirstToken = false;
      let tempAssistantId = `streaming-${Date.now()}`;

      await streamChatMessage({
        conversationId: targetConvId,
        content: retryMsgId ? '' : textToSend,
        model: selectedModel,
        attachments: currentAttachments,
        think: enableThinking,
        retryMessageId: retryMsgId,
        desktopMode,
        onEvent: (ev) => {
          if (ev.type === 'tool_event' && ev.event) {
            setRecentToolEvents((prev) => [...prev, ev.event]);
          } else if (ev.type === 'tool_approval_required' && ev.approval) {
            setPendingToolApprovals((prev) => {
              const seen = new Set(prev.map((x) => x.id));
              return seen.has(ev.approval.id) ? prev : [...prev, ev.approval];
            });
            onMemoryCandidateCreated();
          } else if (ev.type === 'meta') {
            tempAssistantId = ev.assistant_message_id;
            if (ev.memory_candidates && ev.memory_candidates.length > 0) {
              setPendingMemoryCandidates(ev.memory_candidates);
              setMemoryToast(
                `Detected ${ev.memory_candidates.length} memory candidate(s) for review`
              );
              onMemoryCandidateCreated();
              setTimeout(() => setMemoryToast(null), 5000);
            }
            if (ev.forget_candidates && ev.forget_candidates.length > 0) {
              setPendingForgetMemories(ev.forget_candidates);
            }
            if (ev.automation_proposal) {
              setPendingAutomation(ev.automation_proposal);
              onMemoryCandidateCreated();
            }
            if (ev.tool_events && ev.tool_events.length > 0) {
              setRecentToolEvents(ev.tool_events);
            } else if (!retryMsgId) {
              setRecentToolEvents([]);
            }
            if (ev.tool_approvals && ev.tool_approvals.length > 0) {
              setPendingToolApprovals((prev) => {
                const seen = new Set(prev.map((x) => x.id));
                return [...prev, ...ev.tool_approvals.filter((x: any) => !seen.has(x.id))];
              });
              onMemoryCandidateCreated();
            }
            setMessages((prev) => {
              const filtered = retryMsgId
                ? prev.filter((m) => m.id !== retryMsgId)
                : prev;
              const nextList = [...filtered];
              if (!retryMsgId && ev.user_message) {
                nextList.push(ev.user_message);
              }
              nextList.push({
                id: tempAssistantId,
                conversation_id: targetConvId!,
                role: 'assistant',
                content: '',
                thinking: '',
                model: selectedModel,
                status: 'streaming',
                attachments: [],
              });
              return nextList;
            });
            if (ev.conversation_title) {
              setConversations((prev) =>
                prev.map((c) =>
                  c.id === targetConvId ? { ...c, title: ev.conversation_title } : c
                )
              );
            }
          } else if (ev.type === 'token') {
            if (!gotFirstToken) {
              gotFirstToken = true;
              onChatPhaseChange?.('responding');
            }
            setMessages((prev) =>
              prev.map((m) =>
                m.id === tempAssistantId
                  ? { ...m, content: m.content + ev.delta }
                  : m
              )
            );
          } else if (ev.type === 'thinking') {
            if (!gotFirstToken) {
              gotFirstToken = true;
              onChatPhaseChange?.('responding');
            }
            setMessages((prev) =>
              prev.map((m) =>
                m.id === tempAssistantId
                  ? { ...m, thinking: (m.thinking || '') + ev.delta }
                  : m
              )
            );
          } else if (ev.type === 'error') {
            onChatPhaseChange?.('error');
            setErrorBanner(ev.error || 'Inference error occurred.');
            setMessages((prev) =>
              prev.map((m) =>
                m.id === tempAssistantId
                  ? { ...m, status: 'error', error_message: ev.error }
                  : m
              )
            );
          } else if (ev.type === 'cancelled') {
            onChatPhaseChange?.('idle');
            setMessages((prev) =>
              prev.map((m) =>
                m.id === tempAssistantId ? { ...m, status: 'cancelled' } : m
              )
            );
          } else if (ev.type === 'done' && ev.message) {
            onChatPhaseChange?.('idle');
            if (typeof ev.estimated_cost_usd === 'number') {
              setLastTurnCostUsd(ev.estimated_cost_usd);
            }
            setMessages((prev) =>
              prev.map((m) => (m.id === tempAssistantId ? ev.message : m))
            );
            loadConversations(searchQuery);
          }
        },
      });
    } catch (err: any) {
      onChatPhaseChange?.('error');
      setErrorBanner(err.message || 'Failed to stream response');
    } finally {
      setIsStreaming(false);
    }
  };

  const handleStopGeneration = async () => {
    if (!activeConvId) return;
    try {
      await api.stopGeneration(activeConvId);
    } catch {
      // ignore
    }
  };

  const handleSaveMessageToMemory = async (msg: ChatMessage) => {
    try {
      await api.createMemory({
        content: msg.content.slice(0, 500),
        category: 'note',
        source: 'chat_message',
        retention: 'permanent',
        importance: 3,
        approved: true,
      });
      setMemoryToast('Saved message snippet to persistent memory');
      setTimeout(() => setMemoryToast(null), 4000);
    } catch (err: any) {
      setErrorBanner(err.message);
    }
  };

  const handleCopyMessage = (msg: ChatMessage) => {
    navigator.clipboard.writeText(msg.content);
    setCopiedMsgId(msg.id);
    setTimeout(() => setCopiedMsgId(null), 2000);
  };

  const availableModels = Array.from(
    new Set([
      'gpt-5.4-mini',
      'gpt-5.4-nano',
      'gpt-5.4',
      'gpt-5.5',
      'gpt-4.1-mini',
      'gpt-4.1',
      'gpt-4o-mini',
      'gpt-4o',
      selectedModel,
      ...(ollamaStatus?.models ? ollamaStatus.models.map((m) => m.name) : []),
    ].filter((m) => Boolean(m) && !m.toLowerCase().startsWith('claude-')))
  );

  return (
    <div className="relative flex h-full overflow-hidden">
      {/* Left Conversation History Panel */}
      <div
        className={`${
          showSidebarMobile ? 'flex absolute inset-y-0 left-0 z-20' : 'hidden md:flex'
        } w-72 bg-[#0c1322] border-r border-[#1a263e] flex-col shrink-0`}
      >
        <div className="p-3.5 border-b border-[#1a263e] space-y-2.5">
          <button
            onClick={handleCreateConversation}
            className="w-full py-2 px-3 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium flex items-center justify-center gap-2 transition shadow-sm"
          >
            <MessageSquarePlus className="w-4 h-4" />
            <span>New Conversation</span>
          </button>

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search conversations..."
              className="w-full pl-8 pr-3 py-1.5 rounded-lg bg-[#080d17] border border-[#1a263e] text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500/60"
            />
          </div>
        </div>

        {/* Conversation List */}
        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {conversations.length === 0 ? (
            <div className="p-6 text-center text-xs text-slate-500">
              No conversations found. Start a new chat above.
            </div>
          ) : (
            conversations.map((conv) => {
              const isActive = conv.id === activeConvId;
              return (
                <div
                  key={conv.id}
                  onClick={() => selectConv(conv.id)}
                  className={`group px-3 py-2.5 rounded-lg cursor-pointer transition flex items-start justify-between gap-2 ${
                    isActive
                      ? 'bg-blue-600/15 border border-blue-500/30 text-slate-100'
                      : 'hover:bg-slate-800/40 text-slate-300 border border-transparent'
                  }`}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      {conv.pinned && (
                        <Pin className="w-3 h-3 text-blue-400 shrink-0" />
                      )}
                      <div className="text-xs font-medium truncate">
                        {conv.title}
                      </div>
                    </div>
                    <div className="text-[10px] text-slate-500 font-mono mt-0.5 flex items-center gap-2">
                      <span>{conv.model}</span>
                      <span>•</span>
                      <span>
                        {new Date(conv.updated_at).toLocaleDateString()}
                      </span>
                    </div>
                  </div>

                  <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition shrink-0">
                    <button
                      onClick={(e) => handleTogglePin(conv, e)}
                      className="p-1 rounded hover:bg-slate-700/60 text-slate-400 hover:text-blue-300"
                      title={conv.pinned ? 'Unpin' : 'Pin'}
                    >
                      <Pin className="w-3 h-3" />
                    </button>
                    <button
                      onClick={(e) => handleDeleteConversation(conv.id, e)}
                      className="p-1 rounded hover:bg-rose-500/20 text-slate-400 hover:text-rose-400"
                      title="Delete Conversation"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Main Chat Area */}
      <div className="flex-1 flex flex-col h-full bg-[#090d16] min-w-0">
        {/* Top Chat Bar */}
        <div className="px-4 sm:px-6 py-3.5 border-b border-[#1a263e] bg-[#0c121e]/80 flex items-center justify-between gap-4">
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setShowSidebarMobile((prev) => !prev)}
              className="md:hidden p-1.5 rounded-lg bg-[#11192a] border border-[#1e2b45] text-slate-300"
              title="Toggle Conversations"
              aria-label="Toggle Conversations"
            >
              <PanelLeft className="w-4 h-4" />
            </button>
            <h2 className="text-sm font-semibold text-slate-100 truncate">
              {conversations.find((c) => c.id === activeConvId)?.title ||
                'Baymax Assistant'}
            </h2>
            {ollamaStatus &&
              !ollamaStatus.connected &&
              !/^(gpt-|chatgpt-|o1|o3|o4)/i.test(selectedModel || '') && (
                <span className="px-2 py-0.5 text-[11px] rounded bg-rose-500/15 text-rose-300 border border-rose-500/30">
                  Ollama Disconnected
                </span>
              )}
            {lastTurnCostUsd !== null &&
              /^(gpt-|chatgpt-|o1|o3|o4)/i.test(selectedModel || '') && (
                <span className="px-2 py-0.5 text-[10px] font-mono rounded bg-emerald-500/10 text-emerald-300 border border-emerald-500/30">
                  Last turn: ${lastTurnCostUsd.toFixed(5)}
                </span>
              )}
          </div>

          <div className="flex items-center gap-3">
            {/* Desktop GUI Control Toggle */}
            <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer select-none" title="Allow ChatGPT to inspect and click Windows GUI elements directly">
              <input
                type="checkbox"
                checked={desktopMode}
                onChange={(e) => setDesktopMode(e.target.checked)}
                className="rounded border-slate-700 bg-slate-900 text-emerald-500 focus:ring-0"
              />
              <span>Desktop GUI</span>
            </label>

            {/* Thinking Mode Toggle */}
            <label className="flex items-center gap-2 text-xs text-slate-400 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={enableThinking}
                onChange={(e) => setEnableThinking(e.target.checked)}
                className="rounded border-slate-700 bg-slate-900 text-blue-500 focus:ring-0"
              />
              <span>Deep Reasoning (Think)</span>
            </label>

            {/* Model Selector */}
            <div className="flex items-center gap-2">
              <span className="text-xs text-slate-400">Model:</span>
              <select
                value={selectedModel}
                onChange={(e) => {
                  onModelChange(e.target.value);
                  api.selectModel(e.target.value).catch(() => {});
                }}
                className="bg-[#11192a] border border-[#1e2b45] rounded-lg px-2.5 py-1 text-xs font-mono text-slate-200 focus:outline-none focus:border-blue-500"
              >
                {availableModels.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>
          </div>
        </div>

        {/* Notifications / Banners */}
        {errorBanner && (
          <div className="mx-6 mt-3 p-3 rounded-lg bg-rose-500/15 border border-rose-500/30 flex items-center justify-between text-xs text-rose-200">
            <div className="flex items-center gap-2">
              <AlertCircle className="w-4 h-4 text-rose-400 shrink-0" />
              <span>{errorBanner}</span>
            </div>
            <button onClick={() => setErrorBanner(null)}>
              <X className="w-4 h-4 text-rose-300" />
            </button>
          </div>
        )}

        {memoryToast && (
          <div className="mx-6 mt-3 p-2.5 rounded-lg bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-between text-xs text-emerald-200">
            <div className="flex items-center gap-2">
              <Brain className="w-4 h-4 text-emerald-400 shrink-0" />
              <span>{memoryToast}</span>
            </div>
            <button onClick={() => setMemoryToast(null)}>
              <X className="w-3.5 h-3.5 text-emerald-300" />
            </button>
          </div>
        )}

        {/* Inline Natural-Language Automation Proposal Approval Card */}
        {pendingAutomation && (
          <div className="mx-6 mt-3 p-3.5 rounded-xl bg-blue-500/10 border border-blue-500/35 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
            <div className="space-y-1">
              <div className="flex items-center gap-2 font-semibold text-blue-200">
                <CalendarClock className="w-4 h-4 text-blue-400 shrink-0" />
                <span>Proposed Automation: {pendingAutomation.name}</span>
              </div>
              <p className="text-slate-200">
                {pendingAutomation.natural_language_summary || pendingAutomation.description}
              </p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                onClick={async () => {
                  await api.approveAutomation(pendingAutomation.id, true);
                  setPendingAutomation(null);
                  setMemoryToast(`Activated automation: ${pendingAutomation.name}`);
                  onTransientSuccess?.();
                  onMemoryCandidateCreated();
                }}
                className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium flex items-center gap-1"
              >
                <Check className="w-3.5 h-3.5" /> Approve & Activate
              </button>
              <button
                onClick={async () => {
                  await api.approveAutomation(pendingAutomation.id, false);
                  setPendingAutomation(null);
                  onMemoryCandidateCreated();
                }}
                className="px-2.5 py-1.5 rounded-lg bg-rose-600/20 hover:bg-rose-600/30 text-rose-300 flex items-center gap-1"
              >
                <X className="w-3.5 h-3.5" /> Reject
              </button>
            </div>
          </div>
        )}

        {/* Inline Memory Candidate Approval Card */}
        {pendingMemoryCandidates.length > 0 && (
          <div className="mx-6 mt-3 p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 space-y-2 text-xs">
            <div className="font-semibold text-amber-200">
              Approve Memory Suggestion?
            </div>
            {pendingMemoryCandidates.map((cand) => (
              <div key={cand.id} className="flex items-center justify-between gap-3">
                <span className="text-slate-200">
                  <span className="font-mono text-[10px] uppercase px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 mr-2">
                    {cand.category}
                  </span>
                  {cand.content}
                </span>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    onClick={async () => {
                      await api.updateMemory(cand.id, { approved: true });
                      setPendingMemoryCandidates((prev) =>
                        prev.filter((c) => c.id !== cand.id)
                      );
                      onTransientSuccess?.();
                      onMemoryCandidateCreated();
                    }}
                    className="px-2.5 py-1 rounded bg-emerald-600 text-white"
                  >
                    Approve
                  </button>
                  <button
                    onClick={async () => {
                      await api.deleteMemory(cand.id);
                      setPendingMemoryCandidates((prev) =>
                        prev.filter((c) => c.id !== cand.id)
                      );
                      onMemoryCandidateCreated();
                    }}
                    className="px-2.5 py-1 rounded bg-slate-800 text-slate-300"
                  >
                    Dismiss
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Inline Forget Memory Confirmation Card */}
        {pendingForgetMemories.length > 0 && (
          <div className="mx-6 mt-3 p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 space-y-2 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-rose-200">
                Confirm Memory Deletion ({pendingForgetMemories.length} match)
              </span>
              <button
                onClick={() => setPendingForgetMemories([])}
                className="text-slate-400 hover:text-slate-200"
              >
                Keep All
              </button>
            </div>
            {pendingForgetMemories.map((fm) => (
              <div key={fm.id} className="flex items-center justify-between gap-3">
                <span className="text-slate-200">{fm.content}</span>
                <button
                  onClick={async () => {
                    await api.deleteMemory(fm.id);
                    setPendingForgetMemories((prev) =>
                      prev.filter((x) => x.id !== fm.id)
                    );
                    onTransientSuccess?.();
                    onMemoryCandidateCreated();
                  }}
                  className="px-2.5 py-1 rounded bg-rose-600 text-white shrink-0"
                >
                  Forget
                </button>
              </div>
            ))}
          </div>
        )}

        {/* Phase 04 Tool Execution Status Strip */}
        {recentToolEvents.length > 0 && (
          <div className="mx-6 mt-3 px-3 py-2 rounded-xl bg-[#0e1525] border border-[#1d2b45] flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Wrench className="w-3.5 h-3.5 text-sky-400 shrink-0" />
              {recentToolEvents.map((te, idx) => (
                <span
                  key={`${te.tool_id}-${idx}`}
                  className={`px-2 py-0.5 rounded-md border text-[11px] ${
                    te.status === 'executed'
                      ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                      : te.status === 'pending_approval'
                      ? 'bg-amber-500/10 border-amber-500/30 text-amber-300'
                      : 'bg-rose-500/10 border-rose-500/30 text-rose-300'
                  }`}
                >
                  {te.tool_id}: {te.summary || te.error || te.status}
                </span>
              ))}
            </div>
            <button
              onClick={() => setRecentToolEvents([])}
              className="text-slate-400 hover:text-slate-200"
              aria-label="Dismiss tool status"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Inline Level 2 Tool Approval Cards */}
        {pendingToolApprovals.length > 0 && (
          <div className="mx-6 mt-3 p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 space-y-2.5 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-amber-200 flex items-center gap-1.5">
                <ShieldAlert className="w-4 h-4 text-amber-400" />
                External Write Action Requires Approval ({pendingToolApprovals.length})
              </span>
              <button
                onClick={() => setPendingToolApprovals([])}
                className="text-slate-400 hover:text-slate-200"
              >
                Dismiss
              </button>
            </div>
            {pendingToolApprovals.map((appItem) => (
              <div
                key={appItem.id}
                className="p-2.5 rounded-lg bg-[#090d16] border border-[#1d2b45] space-y-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-slate-100">
                    {appItem.tool_name} ({appItem.tool_id})
                  </span>
                  {(appItem.taint_escalated ||
                    (typeof appItem.reason === 'string' &&
                      appItem.reason.toLowerCase().includes('prompt-injection guard'))) && (
                    <span className="text-[10px] px-2 py-0.5 rounded-full bg-amber-500/20 border border-amber-500/40 text-amber-300 font-medium">
                      Taint Escalated
                    </span>
                  )}
                </div>
                {appItem.reason && (
                  <div className="text-[11px] text-amber-200/90 bg-amber-500/10 border border-amber-500/25 rounded px-2 py-1">
                    {appItem.reason}
                  </div>
                )}
                <pre className="text-[11px] font-mono text-slate-300 bg-[#05080f] rounded p-2 overflow-x-auto">
                  {JSON.stringify(appItem.parameters, null, 2)}
                </pre>
                <div className="flex items-center gap-2">
                  <button
                    onClick={async () => {
                      const res: any = await api.decideToolApproval(appItem.id, true);
                      setPendingToolApprovals((prev) =>
                        prev.filter((x) => x.id !== appItem.id)
                      );
                      setRecentToolEvents((prev) => [
                        ...prev,
                        {
                          tool_id: appItem.tool_id,
                          status: res.status || 'executed',
                          summary: 'Approved & executed from chat',
                        },
                      ]);
                      if (res?.agent_resume?.response && activeConvId) {
                        const conv = await api.getConversation(activeConvId);
                        setMessages(conv.messages || []);
                      }
                      onTransientSuccess?.();
                      onMemoryCandidateCreated();
                    }}
                    className="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
                  >
                    Approve & Execute
                  </button>
                  <button
                    onClick={async () => {
                      await api.decideToolApproval(appItem.id, false);
                      setPendingToolApprovals((prev) =>
                        prev.filter((x) => x.id !== appItem.id)
                      );
                      onMemoryCandidateCreated();
                    }}
                    className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300"
                  >
                    Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Messages Scroll Area */}
        <div className="flex-1 overflow-y-auto px-6 py-6 space-y-5">
          {messages.length === 0 ? (
            <div className="h-full flex flex-col items-center justify-center max-w-xl mx-auto text-center space-y-5">
              <div className="w-14 h-14 rounded-2xl bg-gradient-to-br from-blue-500/20 to-indigo-600/20 border border-blue-400/30 flex items-center justify-center">
                <Bot className="w-7 h-7 text-blue-400" />
              </div>
              <div className="space-y-1.5">
                <h3 className="text-lg font-semibold text-slate-100">
                  Hello, I am Baymax.
                </h3>
                <p className="text-xs text-slate-400 leading-relaxed">
                  Your persistent local AI assistant powered by{' '}
                  <span className="font-mono text-blue-300">{selectedModel}</span>.
                  Ask questions, organize university coursework, attach code or
                  notes, or tell me facts to remember.
                </p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 w-full text-left">
                {[
                  'Remember that my Operating Systems exam is next Friday at 10 AM.',
                  'Create a structured study plan for algorithms and data structures.',
                  'Explain how virtual memory page tables work on x86-64.',
                  'Summarize my current priorities and active automations.',
                ].map((prompt, idx) => (
                  <button
                    key={idx}
                    onClick={() => setInputText(prompt)}
                    className="p-3 rounded-xl bg-[#101827] hover:bg-[#152036] border border-[#1c2942] text-xs text-slate-300 transition flex items-start gap-2"
                  >
                    <Sparkles className="w-3.5 h-3.5 text-blue-400 shrink-0 mt-0.5" />
                    <span>{prompt}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => {
              const isUser = msg.role === 'user';
              const showThinking = expandedThinking[msg.id];
              return (
                <div
                  key={msg.id}
                  className={`flex gap-3.5 max-w-4xl mx-auto ${
                    isUser ? 'justify-end' : 'justify-start'
                  }`}
                >
                  {!isUser && (
                    <div className="w-8 h-8 rounded-lg bg-blue-500/15 border border-blue-500/30 flex items-center justify-center shrink-0 mt-0.5">
                      <Bot className="w-4 h-4 text-blue-400" />
                    </div>
                  )}

                  <div
                    className={`max-w-[82%] rounded-2xl px-4 py-3 text-sm ${
                      isUser
                        ? 'bg-blue-600 text-white rounded-br-sm'
                        : 'bg-[#101827] border border-[#1c2942] text-slate-200 rounded-bl-sm'
                    }`}
                  >
                    {/* Attached files display */}
                    {msg.attachments && msg.attachments.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 mb-2">
                        {msg.attachments.map((att, idx) => (
                          <span
                            key={idx}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-black/25 text-xs font-mono"
                          >
                            <FileText className="w-3 h-3" />
                            {att.name}
                          </span>
                        ))}
                      </div>
                    )}

                    {/* Collapsible Thinking Trace if present */}
                    {!isUser && msg.thinking && (
                      <div className="mb-2.5">
                        <button
                          onClick={() =>
                            setExpandedThinking((prev) => ({
                              ...prev,
                              [msg.id]: !prev[msg.id],
                            }))
                          }
                          className="flex items-center gap-1 text-[11px] font-mono text-slate-400 hover:text-slate-200"
                        >
                          {showThinking ? (
                            <ChevronDown className="w-3 h-3" />
                          ) : (
                            <ChevronRight className="w-3 h-3" />
                          )}
                          <span>Reasoning Trace</span>
                        </button>
                        {showThinking && (
                          <div className="mt-1.5 p-2.5 rounded-lg bg-[#080c14] border border-[#1a263e] text-xs text-slate-400 font-mono whitespace-pre-wrap">
                            {msg.thinking}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Message Content */}
                    {isUser ? (
                      <div className="whitespace-pre-wrap leading-relaxed">
                        {msg.content}
                      </div>
                    ) : (
                      <div className="markdown-prose text-sm">
                        {msg.content ? (
                          <ReactMarkdown remarkPlugins={[remarkGfm]}>
                            {msg.content}
                          </ReactMarkdown>
                        ) : msg.status === 'streaming' ? (
                          <span className="inline-flex items-center gap-2 text-xs text-blue-300 font-mono">
                            <span className="w-2 h-2 rounded-full bg-blue-400 animate-ping" />
                            Generating response...
                          </span>
                        ) : null}
                      </div>
                    )}

                    {/* Error / Cancelled Badge */}
                    {msg.status === 'error' && (
                      <div className="mt-2 text-xs text-rose-400">
                        Error: {msg.error_message || 'Generation failed'}
                      </div>
                    )}
                    {msg.status === 'cancelled' && (
                      <div className="mt-2 text-[11px] font-mono text-amber-400">
                        [Generation stopped by user]
                      </div>
                    )}

                    {/* Assistant Message Footer Actions */}
                    {!isUser && msg.status !== 'streaming' && (
                      <div className="mt-2.5 pt-2 border-t border-[#1a263e]/80 flex items-center justify-between gap-4 text-[11px] text-slate-500">
                        <div className="flex flex-wrap items-center gap-2 font-mono">
                          <span>{msg.model || selectedModel}</span>
                          {msg.ttft_ms != null && (
                            <span>• TTFT {msg.ttft_ms}ms</span>
                          )}
                          {msg.duration_ms != null && (
                            <span>• {(msg.duration_ms / 1000).toFixed(1)}s</span>
                          )}
                          {msg.tokens_per_second != null && (
                            <span>• {msg.tokens_per_second} tok/s</span>
                          )}
                          {msg.token_count != null && <span>• {msg.token_count} tok</span>}
                        </div>

                        <div className="flex items-center gap-2">
                          <button
                            onClick={async () => {
                              if (speakingMsgId === msg.id) {
                                ttsPlayerRef.current?.interrupt();
                                setSpeakingMsgId(null);
                              } else {
                                setSpeakingMsgId(msg.id);
                                try {
                                  const ttsCfg = await api.getTtsStatus().catch(() => null);
                                  if (ttsCfg && typeof ttsCfg.volume === 'number') {
                                    ttsPlayerRef.current?.setVolume(ttsCfg.volume);
                                  }
                                  await ttsPlayerRef.current?.speakText(msg.content);
                                } catch {
                                  setSpeakingMsgId(null);
                                }
                              }
                            }}
                            className="hover:text-emerald-300 flex items-center gap-1 transition"
                            title={speakingMsgId === msg.id ? 'Stop speaking' : 'Speak response'}
                          >
                            {speakingMsgId === msg.id ? (
                              <VolumeX className="w-3 h-3 text-emerald-400" />
                            ) : (
                              <Volume2 className="w-3 h-3" />
                            )}
                          </button>
                          <button
                            onClick={() => handleCopyMessage(msg)}
                            className="hover:text-slate-200 flex items-center gap-1 transition"
                            title="Copy response"
                          >
                            {copiedMsgId === msg.id ? (
                              <Check className="w-3 h-3 text-emerald-400" />
                            ) : (
                              <Copy className="w-3 h-3" />
                            )}
                          </button>
                          <button
                            onClick={() => handleSaveMessageToMemory(msg)}
                            className="hover:text-blue-300 flex items-center gap-1 transition"
                            title="Save to Memory"
                          >
                            <Brain className="w-3 h-3" />
                          </button>
                          <button
                            onClick={() => handleSendMessage(msg.id)}
                            className="hover:text-blue-300 flex items-center gap-1 transition"
                            title="Retry generation"
                          >
                            <RotateCcw className="w-3 h-3" />
                          </button>
                        </div>
                      </div>
                    )}
                  </div>

                  {isUser && (
                    <div className="w-8 h-8 rounded-lg bg-slate-800 border border-slate-700 flex items-center justify-center shrink-0 mt-0.5">
                      <User className="w-4 h-4 text-slate-300" />
                    </div>
                  )}
                </div>
              );
            })
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Bottom Composer */}
        <div className="p-4 border-t border-[#1a263e] bg-[#0c121e]/90">
          <div className="max-w-4xl mx-auto space-y-2">
            {/* Attached file pills */}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {attachments.map((att, idx) => (
                  <div
                    key={idx}
                    className="flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-[#141e33] border border-[#243556] text-xs text-slate-200"
                  >
                    <FileText className="w-3.5 h-3.5 text-blue-400" />
                    <span className="truncate max-w-[180px]">{att.name}</span>
                    <button
                      onClick={() =>
                        setAttachments((prev) => prev.filter((_, i) => i !== idx))
                      }
                      className="text-slate-400 hover:text-rose-400"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            <div className="flex items-end gap-2.5 bg-[#090e18] border border-[#1e2b45] focus-within:border-blue-500/60 rounded-xl p-2.5">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept=".txt,.md,.py,.ts,.tsx,.js,.json,.csv,.log"
                onChange={handleFileAttach}
                className="hidden"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="p-2 rounded-lg text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 transition"
                title="Attach text or code file"
              >
                <Paperclip className="w-4 h-4" />
              </button>

              <textarea
                rows={2}
                value={inputText}
                onChange={(e) => setInputText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    handleSendMessage();
                  }
                }}
                placeholder="Ask Baymax anything, attach notes, or type 'Remember that...' (Enter to send, Shift+Enter for newline)"
                className="flex-1 bg-transparent text-sm text-slate-100 placeholder-slate-500 focus:outline-none resize-none max-h-40"
              />

              {isStreaming ? (
                <button
                  onClick={handleStopGeneration}
                  className="px-3.5 py-2 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-medium flex items-center gap-1.5 transition shrink-0"
                >
                  <Square className="w-3.5 h-3.5 fill-current" />
                  <span>Stop</span>
                </button>
              ) : (
                <button
                  onClick={() => handleSendMessage()}
                  disabled={!inputText.trim() && attachments.length === 0}
                  className="px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white text-xs font-medium flex items-center gap-1.5 transition shrink-0"
                >
                  <Send className="w-3.5 h-3.5" />
                  <span>Send</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
