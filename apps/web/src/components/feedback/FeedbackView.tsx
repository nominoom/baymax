import React, { useEffect, useState } from 'react';
import { ThumbsDown, ThumbsUp, PlusCircle, CheckCircle2, RefreshCw } from 'lucide-react';

interface FeedbackItem {
  id: string;
  message_id?: string | null;
  conversation_id?: string | null;
  rating: 'up' | 'down';
  tags: string[];
  comment?: string | null;
  prompt_text?: string | null;
  response_text?: string | null;
  trace?: Record<string, any> | null;
  added_to_eval: boolean;
  created_at?: string | null;
}

export const FeedbackView: React.FC = () => {
  const [items, setItems] = useState<FeedbackItem[]>([]);
  const [filter, setFilter] = useState<'down' | 'all'>('down');
  const [loading, setLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const qs = filter === 'down' ? '?rating=down&limit=50' : '?limit=50';
      const resp = await fetch(`/api/feedback${qs}`, { credentials: 'same-origin' });
      if (resp.ok) {
        const data = await resp.json();
        setItems(data.feedback || []);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [filter]);

  const addToEval = async (id: string) => {
    const resp = await fetch(`/api/feedback/${id}/add-to-eval`, {
      method: 'POST',
      credentials: 'same-origin',
    });
    if (resp.ok) {
      setItems((prev) =>
        prev.map((it) => (it.id === id ? { ...it, added_to_eval: true } : it))
      );
    }
  };

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">Feedback &amp; Eval Queue</h2>
          <p className="text-xs text-slate-400">
            Review recent thumbs-down responses and promote regressions into the eval suite with one click.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setFilter(filter === 'down' ? 'all' : 'down')}
            className="px-3 py-1.5 rounded-lg bg-[#101827] border border-[#1e2b45] text-xs text-slate-200"
          >
            {filter === 'down' ? 'Showing: Thumbs Down' : 'Showing: All'}
          </button>
          <button
            onClick={() => void load()}
            className="px-3 py-1.5 rounded-lg bg-[#101827] border border-[#1e2b45] text-xs text-slate-200 flex items-center gap-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {items.length === 0 ? (
        <div className="p-8 rounded-xl bg-[#0b1120] border border-[#1a263e] text-center text-xs text-slate-400">
          No feedback entries recorded yet. Use thumbs up/down on chat replies or say &ldquo;that was wrong&rdquo; / &ldquo;good answer&rdquo; by voice.
        </div>
      ) : (
        <div className="space-y-3">
          {items.map((item) => (
            <div
              key={item.id}
              className="p-4 rounded-xl bg-[#0b1120] border border-[#1a263e] space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  {item.rating === 'down' ? (
                    <ThumbsDown className="w-4 h-4 text-rose-400" />
                  ) : (
                    <ThumbsUp className="w-4 h-4 text-emerald-400" />
                  )}
                  <div className="flex flex-wrap gap-1.5">
                    {(item.tags || []).map((t) => (
                      <span
                        key={t}
                        className="px-2 py-0.5 rounded bg-slate-800 text-[11px] text-slate-300"
                      >
                        {t}
                      </span>
                    ))}
                  </div>
                </div>
                {item.rating === 'down' && (
                  <button
                    disabled={item.added_to_eval}
                    onClick={() => void addToEval(item.id)}
                    className={`px-3 py-1 rounded-lg text-xs flex items-center gap-1.5 ${
                      item.added_to_eval
                        ? 'bg-emerald-950/50 text-emerald-300 border border-emerald-800/50'
                        : 'bg-sky-600/20 hover:bg-sky-600/30 text-sky-300 border border-sky-500/40'
                    }`}
                  >
                    {item.added_to_eval ? (
                      <>
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        Added to eval set
                      </>
                    ) : (
                      <>
                        <PlusCircle className="w-3.5 h-3.5" />
                        Add to eval set
                      </>
                    )}
                  </button>
                )}
              </div>

              {item.prompt_text && (
                <div className="text-xs text-slate-300">
                  <span className="text-slate-500 font-semibold">Prompt: </span>
                  {item.prompt_text}
                </div>
              )}
              {item.response_text && (
                <div className="text-xs text-slate-400 line-clamp-3">
                  <span className="text-slate-500 font-semibold">Reply: </span>
                  {item.response_text}
                </div>
              )}
              {item.trace && (
                <div className="text-[11px] font-mono text-slate-400 bg-[#090d16] p-2 rounded border border-[#1a263e]">
                  Model: {item.trace.model || '—'} | Tokens: {item.trace.prompt_tokens ?? 0} in / {item.trace.output_tokens ?? 0} out | Cache: {item.trace.cache_hit_rate_percent ?? 0}% | Cost: ${item.trace.cost_usd ?? 0}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
