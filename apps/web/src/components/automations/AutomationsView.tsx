import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CalendarClock,
  Check,
  CheckCircle2,
  Clock,
  PauseOctagon,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Trash2,
  X,
} from 'lucide-react';
import { ScheduledTaskItem, TaskExecutionItem } from '../../types';
import { api } from '../../lib/api';

interface AutomationsViewProps {
  onAutomationsChanged?: () => void;
}

export const AutomationsView: React.FC<AutomationsViewProps> = ({
  onAutomationsChanged,
}) => {
  const [tasks, setTasks] = useState<ScheduledTaskItem[]>([]);
  const [executions, setExecutions] = useState<TaskExecutionItem[]>([]);
  const [globallyPaused, setGloballyPaused] = useState(false);
  const [loading, setLoading] = useState(true);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const [showCreate, setShowCreate] = useState(false);
  const [newName, setNewName] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [newScheduleType, setNewScheduleType] = useState<'cron' | 'interval' | 'once'>('cron');
  const [newCron, setNewCron] = useState('0 9 * * *');
  const [newIntervalMinutes, setNewIntervalMinutes] = useState(60);
  const [newRunAt, setNewRunAt] = useState('');
  const [newRoutineKey, setNewRoutineKey] = useState('custom_prompt');

  const [editingCronId, setEditingCronId] = useState<string | null>(null);
  const [editingCronVal, setEditingCronVal] = useState('');

  const loadData = async () => {
    setLoading(true);
    try {
      const data = await api.getAutomations();
      setTasks(data.tasks);
      setExecutions(data.executions);
      setGloballyPaused(Boolean(data.paused));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, []);

  const handleTogglePauseAll = async () => {
    setErrorBanner(null);
    if (globallyPaused) {
      await api.resumeAllAutomations();
    } else {
      await api.pauseAllAutomations();
    }
    await loadData();
    onAutomationsChanged?.();
  };

  const handleApproveProposal = async (taskId: string, approve: boolean) => {
    setErrorBanner(null);
    try {
      await api.approveAutomation(taskId, approve);
      await loadData();
      onAutomationsChanged?.();
    } catch (err: any) {
      setErrorBanner(err.message || 'Failed to approve automation');
    }
  };

  const handleToggleTask = async (task: ScheduledTaskItem) => {
    setErrorBanner(null);
    try {
      await api.updateAutomation(task.id, { enabled: !task.enabled });
      await loadData();
      onAutomationsChanged?.();
    } catch (err: any) {
      setErrorBanner(err.message);
    }
  };

  const handleToggleNotify = async (task: ScheduledTaskItem) => {
    await api.updateAutomation(task.id, {
      notify_on_completion: !task.notify_on_completion,
    });
    loadData();
  };

  const handleSaveCron = async (taskId: string) => {
    if (!editingCronVal.trim()) return;
    await api.updateAutomation(taskId, { cron_expression: editingCronVal.trim() });
    setEditingCronId(null);
    loadData();
  };

  const handleRunNow = async (taskId: string) => {
    setRunningId(taskId);
    setErrorBanner(null);
    try {
      await api.runAutomationNow(taskId);
      await loadData();
      onAutomationsChanged?.();
    } catch (err: any) {
      setErrorBanner(err.message);
    } finally {
      setRunningId(null);
    }
  };

  const handleCreateTask = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) return;
    setErrorBanner(null);
    try {
      await api.createAutomation({
        name: newName.trim(),
        description: newDesc.trim() || 'Autonomous scheduled routine',
        routine_key: newRoutineKey,
        schedule_type: newScheduleType,
        cron_expression: newScheduleType === 'cron' ? newCron.trim() : '0 * * * *',
        interval_seconds: newScheduleType === 'interval' ? newIntervalMinutes * 60 : null,
        run_at: newScheduleType === 'once' && newRunAt ? new Date(newRunAt).toISOString() : null,
        timezone: 'America/Detroit',
        enabled: true,
      });
      setNewName('');
      setNewDesc('');
      setShowCreate(false);
      await loadData();
      onAutomationsChanged?.();
    } catch (err: any) {
      setErrorBanner(err.message);
    }
  };

  const handleDeleteTask = async (id: string) => {
    await api.deleteAutomation(id);
    await loadData();
    onAutomationsChanged?.();
  };

  const pendingProposals = tasks.filter((t) => t.approval_status === 'pending_approval');
  const activeOrConfigured = tasks.filter((t) => t.approval_status !== 'pending_approval');

  return (
    <div className="h-full overflow-y-auto p-6 lg:p-8 space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-[#1a263e] pb-5">
        <div>
          <h1 className="text-2xl font-semibold text-slate-100">
            Autonomous Task Engine
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            Durable APScheduler routines (America/Detroit) with idempotency keys, timeouts, retries & emergency controls
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            onClick={handleTogglePauseAll}
            className={`px-3.5 py-2 rounded-lg text-xs font-medium flex items-center gap-1.5 border transition ${
              globallyPaused
                ? 'bg-emerald-600/20 hover:bg-emerald-600/30 text-emerald-300 border-emerald-500/30'
                : 'bg-amber-500/15 hover:bg-amber-500/25 text-amber-300 border-amber-500/30'
            }`}
          >
            <PauseOctagon className="w-4 h-4" />
            <span>
              {globallyPaused ? 'Resume All Automations' : 'Pause All Automations'}
            </span>
          </button>

          <button
            onClick={() => setShowCreate(!showCreate)}
            className="px-3.5 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium flex items-center gap-1.5 transition"
          >
            <Plus className="w-4 h-4" />
            <span>Create Scheduled Task</span>
          </button>
          <button
            onClick={loadData}
            className="p-2 rounded-lg bg-[#131c2e] hover:bg-[#1b2740] text-slate-300 border border-[#1e2b45]"
            title="Refresh"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {globallyPaused && (
        <div className="p-3.5 rounded-xl bg-amber-500/15 border border-amber-500/35 text-xs text-amber-200 flex items-center gap-2.5">
          <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
          <span>
            <strong>Emergency Pause Active:</strong> All scheduled background automations are paused until you click "Resume All Automations".
          </span>
        </div>
      )}

      {errorBanner && (
        <div className="p-3.5 rounded-xl bg-rose-500/15 border border-rose-500/35 text-xs text-rose-200 flex items-center justify-between gap-2">
          <span>{errorBanner}</span>
          <button onClick={() => setErrorBanner(null)}>
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Pending Natural-Language Proposals */}
      {pendingProposals.length > 0 && (
        <div className="p-4 rounded-xl bg-blue-500/10 border border-blue-500/30 space-y-3">
          <div className="text-xs font-semibold text-blue-200 uppercase tracking-wider">
            Proposed Automations Awaiting Approval ({pendingProposals.length})
          </div>
          <div className="space-y-2.5">
            {pendingProposals.map((p) => (
              <div
                key={p.id}
                className="p-3.5 rounded-lg bg-[#090d16] border border-blue-500/30 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
              >
                <div className="space-y-1">
                  <div className="text-sm font-semibold text-slate-100">{p.name}</div>
                  <p className="text-xs text-blue-200">
                    {p.natural_language_summary || p.description}
                  </p>
                  <div className="text-[11px] font-mono text-slate-400">
                    Type: {p.schedule_type} •{' '}
                    {p.schedule_type === 'once' && p.run_at
                      ? `Run at: ${new Date(p.run_at).toLocaleString()}`
                      : `Cron: ${p.cron_expression}`}{' '}
                    ({p.timezone})
                  </div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    onClick={() => handleApproveProposal(p.id, true)}
                    className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium flex items-center gap-1"
                  >
                    <Check className="w-3.5 h-3.5" /> Approve & Activate
                  </button>
                  <button
                    onClick={() => handleApproveProposal(p.id, false)}
                    className="px-3 py-1.5 rounded-lg bg-rose-600/20 hover:bg-rose-600/30 text-rose-300 text-xs flex items-center gap-1"
                  >
                    <X className="w-3.5 h-3.5" /> Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Create Task Form */}
      {showCreate && (
        <form
          onSubmit={handleCreateTask}
          className="p-5 rounded-xl bg-[#101827] border border-blue-500/30 space-y-4"
        >
          <h3 className="text-sm font-semibold text-slate-200">
            New Scheduled Automation
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label className="block text-xs text-slate-400 mb-1">Task Name</label>
              <input
                type="text"
                required
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="e.g., Weekly Coursework Digest"
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>

            <div>
              <label className="block text-xs text-slate-400 mb-1">Schedule Mode</label>
              <select
                value={newScheduleType}
                onChange={(e) => setNewScheduleType(e.target.value as any)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="cron">Recurring (Cron)</option>
                <option value="interval">Interval (Every N minutes)</option>
                <option value="once">One-Time Date/Time</option>
              </select>
            </div>

            <div>
              <label className="block text-xs text-slate-400 mb-1">Routine Type</label>
              <select
                value={newRoutineKey}
                onChange={(e) => setNewRoutineKey(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              >
                <option value="morning_briefing">Morning Briefing</option>
                <option value="evening_review">Evening Review</option>
                <option value="project_reminder">Project Reminder</option>
                <option value="system_health">System Health Check</option>
                <option value="custom_prompt">Custom AI Summary Routine</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {newScheduleType === 'cron' && (
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  Cron Expression (min hr dom mon dow)
                </label>
                <input
                  type="text"
                  required
                  value={newCron}
                  onChange={(e) => setNewCron(e.target.value)}
                  placeholder="0 9 * * *"
                  className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
                />
              </div>
            )}
            {newScheduleType === 'interval' && (
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  Interval (Minutes)
                </label>
                <input
                  type="number"
                  min={5}
                  max={1440}
                  value={newIntervalMinutes}
                  onChange={(e) => setNewIntervalMinutes(Number(e.target.value))}
                  className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
                />
              </div>
            )}
            {newScheduleType === 'once' && (
              <div>
                <label className="block text-xs text-slate-400 mb-1">
                  Target Date & Time
                </label>
                <input
                  type="datetime-local"
                  required
                  value={newRunAt}
                  onChange={(e) => setNewRunAt(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs font-mono text-slate-200"
                />
              </div>
            )}
            <div>
              <label className="block text-xs text-slate-400 mb-1">Description</label>
              <input
                type="text"
                value={newDesc}
                onChange={(e) => setNewDesc(e.target.value)}
                placeholder="Describe what this routine checks or summarizes..."
                className="w-full px-3 py-2 rounded-lg bg-[#090d16] border border-[#1e2b45] text-xs text-slate-200"
              />
            </div>
          </div>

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
              Save Schedule
            </button>
          </div>
        </form>
      )}

      {/* Scheduled Tasks List */}
      <div className="space-y-3">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
          <CalendarClock className="w-4 h-4 text-blue-400" />
          <span>Configured Routines ({activeOrConfigured.length})</span>
        </h2>

        <div className="grid grid-cols-1 gap-3">
          {activeOrConfigured.map((task) => (
            <div
              key={task.id}
              className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] flex flex-col lg:flex-row lg:items-center justify-between gap-4"
            >
              <div className="space-y-1.5 flex-1">
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="text-sm font-semibold text-slate-100">
                    {task.name}
                  </span>
                  {editingCronId === task.id ? (
                    <div className="flex items-center gap-1.5">
                      <input
                        type="text"
                        value={editingCronVal}
                        onChange={(e) => setEditingCronVal(e.target.value)}
                        className="px-2 py-0.5 rounded bg-[#090d16] border border-blue-500 text-xs font-mono text-slate-200 w-28"
                      />
                      <button
                        onClick={() => handleSaveCron(task.id)}
                        className="text-xs px-2 py-0.5 rounded bg-blue-600 text-white"
                      >
                        Save
                      </button>
                    </div>
                  ) : (
                    <button
                      onClick={() => {
                        setEditingCronId(task.id);
                        setEditingCronVal(task.cron_expression);
                      }}
                      className="text-xs font-mono px-2 py-0.5 rounded bg-[#0a101d] hover:bg-slate-800 text-blue-300 border border-[#1e2b45]"
                      title="Click to modify schedule cron"
                    >
                      {task.schedule_type === 'once' && task.run_at
                        ? `once: ${new Date(task.run_at).toLocaleString()}`
                        : task.schedule_type === 'interval' && task.interval_seconds
                        ? `every ${Math.round(task.interval_seconds / 60)}m`
                        : `cron: ${task.cron_expression}`}{' '}
                      ({task.timezone})
                    </button>
                  )}

                  <span
                    className={`text-[11px] px-2 py-0.5 rounded-full font-medium ${
                      task.enabled && !globallyPaused
                        ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
                        : 'bg-slate-800 text-slate-400'
                    }`}
                  >
                    {task.approval_status === 'rejected'
                      ? 'Rejected'
                      : globallyPaused
                      ? 'Paused (Global)'
                      : task.enabled
                      ? 'Active'
                      : 'Disabled'}
                  </span>
                </div>

                <p className="text-xs text-slate-400">{task.description}</p>

                <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-500 pt-1">
                  <span>
                    Next Execution:{' '}
                    <strong className="text-slate-300 font-mono">
                      {task.next_run_at
                        ? new Date(task.next_run_at).toLocaleString()
                        : 'Not scheduled'}
                    </strong>
                  </span>
                  <span>
                    Last Run:{' '}
                    {task.last_run_at
                      ? new Date(task.last_run_at).toLocaleString()
                      : 'Never'}
                  </span>
                  <span className="font-mono">
                    Retries: {task.max_retries} • Timeout: {task.timeout_seconds || 120}s
                  </span>
                  <label className="flex items-center gap-1.5 cursor-pointer text-slate-400">
                    <input
                      type="checkbox"
                      checked={task.notify_on_completion}
                      onChange={() => handleToggleNotify(task)}
                      className="rounded bg-slate-900 border-slate-700"
                    />
                    <span>Notify on completion</span>
                  </label>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <button
                  onClick={() => handleRunNow(task.id)}
                  disabled={runningId === task.id || task.approval_status === 'rejected'}
                  className="px-3 py-1.5 rounded-lg bg-blue-600/20 hover:bg-blue-600/30 text-blue-300 border border-blue-500/30 text-xs font-medium flex items-center gap-1.5 transition"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>
                    {runningId === task.id ? 'Executing...' : 'Execute Now'}
                  </span>
                </button>

                <button
                  onClick={() => handleToggleTask(task)}
                  className="px-3 py-1.5 rounded-lg bg-[#141e33] hover:bg-[#1c2a46] text-slate-300 border border-[#243556] text-xs transition"
                >
                  {task.enabled ? 'Pause' : 'Enable'}
                </button>

                <button
                  onClick={() => handleDeleteTask(task.id)}
                  className="p-1.5 rounded-lg hover:bg-rose-500/20 text-slate-400 hover:text-rose-400 transition"
                  title="Delete Routine"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Execution History & Failure Inspection */}
      <div className="space-y-3 pt-2">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
          <Clock className="w-4 h-4 text-indigo-400" />
          <span>Execution History & Output Logs ({executions.length})</span>
        </h2>

        {executions.length === 0 ? (
          <div className="p-6 rounded-xl bg-[#101827] border border-[#1c2942] text-xs text-slate-500 text-center">
            No task executions recorded yet. Click "Execute Now" on any routine above to test.
          </div>
        ) : (
          <div className="space-y-2.5">
            {executions.map((exec) => {
              const isFailed = exec.status === 'failed' || exec.status === 'timeout';
              return (
                <div
                  key={exec.id}
                  className="p-4 rounded-xl bg-[#101827] border border-[#1c2942] space-y-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      {isFailed ? (
                        <AlertCircle className="w-4 h-4 text-rose-400" />
                      ) : (
                        <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                      )}
                      <span className="text-xs font-semibold text-slate-200">
                        {exec.task_name}
                      </span>
                      <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                        {exec.trigger_type}
                      </span>
                      {exec.duration_ms !== null && (
                        <span className="text-[11px] font-mono text-slate-500">
                          {exec.duration_ms} ms
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-3">
                      <span className="text-[11px] font-mono text-slate-500">
                        {new Date(exec.started_at).toLocaleString()}
                      </span>
                      {isFailed && (
                        <button
                          onClick={() => handleRunNow(exec.task_id)}
                          className="text-xs text-amber-300 hover:underline flex items-center gap-1"
                        >
                          <RotateCcw className="w-3 h-3" /> Retry
                        </button>
                      )}
                    </div>
                  </div>

                  {exec.output_summary && (
                    <div className="p-3 rounded-lg bg-[#090d16] border border-[#1a263e] text-xs text-slate-300 whitespace-pre-wrap font-mono leading-relaxed">
                      {exec.output_summary}
                    </div>
                  )}

                  {exec.error_details && (
                    <div className="p-3 rounded-lg bg-rose-950/30 border border-rose-500/30 text-xs text-rose-300 font-mono">
                      Failure Diagnostic: {exec.error_details}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
