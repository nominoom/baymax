import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Clock,
  Edit3,
  Plus,
  Search,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import { MemoryItem } from '../../types';
import { api } from '../../lib/api';

const CATEGORIES = [
  { id: 'all', label: 'All Categories' },
  { id: 'preferences', label: 'Personal Preferences' },
  { id: 'projects', label: 'Long-Term Projects' },
  { id: 'academic', label: 'Academic Information' },
  { id: 'dates', label: 'Important Dates' },
  { id: 'tasks', label: 'Ongoing Tasks' },
  { id: 'technical', label: 'Technical Environments' },
  { id: 'context', label: 'Conversation Context' },
  { id: 'custom', label: 'User-Defined Info' },
];

interface MemoryViewProps {
  onMemoryChanged?: () => void;
}

export const MemoryView: React.FC<MemoryViewProps> = ({ onMemoryChanged }) => {
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('all');
  const [showCreate, setShowCreate] = useState(false);

  const [newContent, setNewContent] = useState('');
  const [newCategory, setNewCategory] = useState('preferences');
  const [newRetention, setNewRetention] = useState('permanent');
  const [newImportance, setNewImportance] = useState(4);
  const [newIsCore, setNewIsCore] = useState(false);

  const [selectedInboxIds, setSelectedInboxIds] = useState<string[]>([]);
  const [autoApproveNonSensitive, setAutoApproveNonSensitive] = useState(false);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingContent, setEditingContent] = useState('');
  const [editingCategory, setEditingCategory] = useState('custom');
  const [editingRetention, setEditingRetention] = useState('permanent');

  const loadMemories = async () => {
    const list = await api.listMemories({
      q: searchQuery,
      category: selectedCategory,
    });
    setMemories(list);
  };

  useEffect(() => {
    const t = setTimeout(loadMemories, 150);
    return () => clearTimeout(t);
  }, [searchQuery, selectedCategory]);

  useEffect(() => {
    api
      .getSettings()
      .then((s) => setAutoApproveNonSensitive(Boolean(s.memory_auto_approve_non_sensitive)))
      .catch(() => {});
  }, []);

  const handleToggleAutoApprove = async (checked: boolean) => {
    setAutoApproveNonSensitive(checked);
    await api.updateSettings({ memory_auto_approve_non_sensitive: checked });
  };

  const handleBatchAction = async (action: 'approve' | 'reject') => {
    const targetIds = selectedInboxIds.length > 0 ? selectedInboxIds : candidates.map((c) => c.id);
    if (targetIds.length === 0) return;
    await api.batchDecideMemories(targetIds, action);
    setSelectedInboxIds([]);
    await loadMemories();
    onMemoryChanged?.();
  };

  const toggleInboxSelection = (id: string) => {
    setSelectedInboxIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newContent.trim()) return;
    await api.createMemory({
      content: newContent.trim(),
      category: newCategory,
      source: 'manual',
      retention: newRetention,
      importance: newImportance,
      approved: true,
      tags: newIsCore ? ['core'] : [],
    });
    setNewContent('');
    setNewIsCore(false);
    setShowCreate(false);
    await loadMemories();
    onMemoryChanged?.();
  };

  const handleApproveCandidate = async (id: string) => {
    await api.updateMemory(id, { approved: true });
    await loadMemories();
    onMemoryChanged?.();
  };

  const handleSaveEdit = async (id: string) => {
    if (!editingContent.trim()) return;
    await api.updateMemory(id, {
      content: editingContent.trim(),
      category: editingCategory,
      retention: editingRetention,
    });
    setEditingId(null);
    await loadMemories();
    onMemoryChanged?.();
  };

  const handleDelete = async (id: string) => {
    await api.deleteMemory(id);
    await loadMemories();
    onMemoryChanged?.();
  };

  const candidates = memories.filter((m) => !m.approved);
  const approvedList = memories.filter((m) => m.approved);

  return (
    <div className="h-full overflow-y-auto p-6 lg:p-8 space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#1a263e] pb-5">
        <div>
          <h1 className="text-2xl font-semibold text-slate-100">
            Persistent Memory Bank
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            FTS5-indexed long-term memory with contextual retrieval, retention policies, and explicit approval controls
          </p>
        </div>
        <button
          onClick={() => setShowCreate(!showCreate)}
          className="px-3.5 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium flex items-center gap-1.5 transition self-start"
        >
          <Plus className="w-4 h-4" />
          <span>Add Memory Fact</span>
        </button>
      </div>

      {/* Create Memory Panel */}
      {showCreate && (
        <form
          onSubmit={handleCreate}
          className="p-5 rounded-xl bg-[#101827] border border-blue-500/30 space-y-4"
        >
          <h3 className="text-sm font-semibold text-slate-200">
            Create Explicit Memory Record
          </h3>
          <div>
            <label className="block text-xs text-slate-400 mb-1">
              Fact, Preference, Project Configuration, or Important Date
            </label>
            <textarea
              rows={2}
              required
              value={newContent}
              onChange={(e) => setNewContent(e.target.value)}
              placeholder="e.g., My Operating Systems lecture starts at 9:00 AM every Tuesday and Thursday."
              className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
            />
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1">Category</label>
              <select
                value={newCategory}
                onChange={(e) => setNewCategory(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                {CATEGORIES.filter((c) => c.id !== 'all').map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Retention Policy
              </label>
              <select
                value={newRetention}
                onChange={(e) => setNewRetention(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="permanent">Permanent</option>
                <option value="30_days">30 Days</option>
                <option value="7_days">7 Days</option>
                <option value="session">Session</option>
              </select>
            </div>
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Priority Importance (1–5)
              </label>
              <input
                type="number"
                min={1}
                max={5}
                value={newImportance}
                onChange={(e) => setNewImportance(Number(e.target.value))}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
          </div>
          <div className="flex items-center justify-between gap-2">
            <label className="flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={newIsCore}
                onChange={(e) => setNewIsCore(e.target.checked)}
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Tag as Core Profile fact (always injected into Baymax&apos;s static profile)</span>
            </label>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowCreate(false)}
                className="px-3 py-1.5 rounded-lg bg-slate-800 text-xs text-slate-300"
              >
                Cancel
              </button>
              <button
                type="submit"
                className="px-4 py-1.5 rounded-lg bg-blue-600 text-xs text-white font-medium"
              >
                Save Memory
              </button>
            </div>
          </div>
        </form>
      )}

      {/* Search & Filter Controls */}
      <div className="flex flex-col sm:flex-row gap-3">
        <div className="relative flex-1">
          <Search className="w-4 h-4 text-slate-500 absolute left-3.5 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search saved memories by keyword, category, or source..."
            className="w-full pl-10 pr-4 py-2 rounded-xl bg-[#101827] border border-[#1c2942] text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500"
          />
        </div>
        <select
          value={selectedCategory}
          onChange={(e) => setSelectedCategory(e.target.value)}
          className="px-3.5 py-2 rounded-xl bg-[#101827] border border-[#1c2942] text-xs text-slate-200"
        >
          {CATEGORIES.map((c) => (
            <option key={c.id} value={c.id}>
              {c.label}
            </option>
          ))}
        </select>
      </div>

      {/* Memory Inbox Controls & Pending Candidates */}
      <div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-0.5">
            <span className="text-xs font-semibold text-amber-200 uppercase tracking-wider">
              Memory Inbox ({candidates.length} pending)
            </span>
            <label className="flex items-center gap-2 text-[11px] text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={autoApproveNonSensitive}
                onChange={(e) => handleToggleAutoApprove(e.target.checked)}
                className="rounded bg-slate-900 border-slate-700"
              />
              <span>Auto-approve non-sensitive categories (sensitive credentials/PII always require review)</span>
            </label>
          </div>
          {candidates.length > 0 && (
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() =>
                  setSelectedInboxIds(
                    selectedInboxIds.length === candidates.length ? [] : candidates.map((c) => c.id)
                  )
                }
                className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs"
              >
                {selectedInboxIds.length === candidates.length ? 'Clear Selection' : 'Select All'}
              </button>
              <button
                type="button"
                onClick={() => handleBatchAction('approve')}
                className="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-xs flex items-center gap-1"
              >
                <Check className="w-3 h-3" /> Approve ({selectedInboxIds.length || candidates.length})
              </button>
              <button
                type="button"
                onClick={() => handleBatchAction('reject')}
                className="px-2.5 py-1 rounded bg-rose-600/20 hover:bg-rose-600/30 text-rose-300 text-xs flex items-center gap-1"
              >
                <X className="w-3 h-3" /> Reject ({selectedInboxIds.length || candidates.length})
              </button>
            </div>
          )}
        </div>

        {candidates.length === 0 ? (
          <div className="text-xs text-slate-400">No pending memory suggestions in your inbox.</div>
        ) : (
          <div className="space-y-2">
            {candidates.map((cand) => (
              <div
                key={cand.id}
                className="p-3 rounded-lg bg-[#090d16] border border-amber-500/30 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
              >
                <div className="flex items-start gap-2.5">
                  <input
                    type="checkbox"
                    checked={selectedInboxIds.includes(cand.id)}
                    onChange={() => toggleInboxSelection(cand.id)}
                    className="mt-1 rounded bg-slate-900 border-slate-700"
                  />
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300">
                        {cand.category}
                      </span>
                      <span className="text-[10px] font-mono text-slate-400">
                        Importance {cand.importance}/5
                      </span>
                      {(cand as any).expires_at && (
                        <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-blue-500/15 text-blue-300">
                          Expires {new Date((cand as any).expires_at).toLocaleDateString()}
                        </span>
                      )}
                      {cand.sensitivity === 'sensitive' && (
                        <span className="inline-flex items-center gap-1 text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-300">
                          <AlertTriangle className="w-3 h-3" /> Sensitive Info Detected
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-200">{cand.content}</p>
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    onClick={() => handleApproveCandidate(cand.id)}
                    className="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-xs flex items-center gap-1"
                  >
                    <Check className="w-3 h-3" /> Approve
                  </button>
                  <button
                    onClick={() => handleDelete(cand.id)}
                    className="px-2.5 py-1 rounded bg-rose-600/20 hover:bg-rose-600/30 text-rose-300 text-xs flex items-center gap-1"
                  >
                    <X className="w-3 h-3" /> Dismiss
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Approved Memories List */}
      <div className="space-y-2.5">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 text-emerald-400" />
          <span>Approved Long-Term Memory ({approvedList.length})</span>
        </h2>

        {approvedList.length === 0 ? (
          <div className="p-8 rounded-xl bg-[#101827] border border-[#1c2942] text-center text-xs text-slate-500">
            No approved memory records match your filter. Add a fact above or tell Baymax "Remember that..." in Chat.
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3">
            {approvedList.map((mem) => (
              <div
                key={mem.id}
                className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] flex flex-col sm:flex-row sm:items-center justify-between gap-4"
              >
                <div className="space-y-1.5 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="px-2 py-0.5 rounded bg-blue-500/15 text-blue-300 border border-blue-500/30 text-[10px] font-mono uppercase">
                      {mem.category}
                    </span>
                    <span className="text-[11px] font-mono text-slate-400">
                      Source: {mem.source}
                    </span>
                    <span className="text-[11px] font-mono text-slate-500">
                      Retention: {mem.retention}
                    </span>
                    <span className="text-[11px] font-mono text-amber-400/90">
                      Priority: {mem.importance}/5
                    </span>
                    {mem.last_accessed_at && (
                      <span className="inline-flex items-center gap-1 text-[10px] font-mono text-emerald-400/80">
                        <Clock className="w-3 h-3" /> Accessed:{' '}
                        {new Date(mem.last_accessed_at).toLocaleTimeString()}
                      </span>
                    )}
                  </div>

                  {editingId === mem.id ? (
                    <div className="space-y-2 pt-1">
                      <input
                        type="text"
                        value={editingContent}
                        onChange={(e) => setEditingContent(e.target.value)}
                        className="w-full px-3 py-1.5 rounded bg-[#090d16] border border-blue-500 text-xs text-slate-100"
                      />
                      <div className="flex flex-wrap items-center gap-2">
                        <select
                          value={editingCategory}
                          onChange={(e) => setEditingCategory(e.target.value)}
                          className="px-2.5 py-1 rounded bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
                        >
                          {CATEGORIES.filter((c) => c.id !== 'all').map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.label}
                            </option>
                          ))}
                        </select>
                        <select
                          value={editingRetention}
                          onChange={(e) => setEditingRetention(e.target.value)}
                          className="px-2.5 py-1 rounded bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
                        >
                          <option value="permanent">Permanent</option>
                          <option value="30_days">30 Days</option>
                          <option value="7_days">7 Days</option>
                          <option value="session">Session</option>
                        </select>
                        <button
                          onClick={() => handleSaveEdit(mem.id)}
                          className="px-3 py-1 rounded bg-blue-600 text-white text-xs"
                        >
                          Save
                        </button>
                        <button
                          onClick={() => setEditingId(null)}
                          className="px-2.5 py-1 rounded bg-slate-800 text-slate-300 text-xs"
                        >
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="text-sm text-slate-100 leading-relaxed">
                      {mem.content}
                    </p>
                  )}

                  <div className="text-[10px] text-slate-500 font-mono">
                    Updated: {new Date(mem.updated_at).toLocaleString()} • ID:{' '}
                    {mem.id.slice(0, 8)}
                  </div>
                </div>

                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    onClick={() => {
                      setEditingId(mem.id);
                      setEditingContent(mem.content);
                      setEditingCategory(mem.category);
                      setEditingRetention(mem.retention);
                    }}
                    className="p-2 rounded-lg hover:bg-slate-800 text-slate-400 hover:text-slate-200 transition"
                    title="Edit Memory"
                  >
                    <Edit3 className="w-4 h-4" />
                  </button>
                  <button
                    onClick={() => handleDelete(mem.id)}
                    className="p-2 rounded-lg hover:bg-rose-500/20 text-slate-400 hover:text-rose-400 transition"
                    title="Delete Memory"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
