import React, { useMemo } from 'react';

interface SynchronizedSpeechFeedProps {
  mode: 'idle' | 'listening' | 'transcribing' | 'thinking' | 'responding' | 'speaking' | 'error';
  transcriptText: string | null;
  responseText: string | null;
  spokenCharIndex: number;
  activePhraseText?: string | null;
  errorText: string | null;
  idleStatusText: string;
}

function splitIntoPhrases(text: string): { text: string; start: number; end: number }[] {
  const clean = text.trim();
  if (!clean) return [];
  const rawSegments = clean.match(/[^.!?\n]+(?:[.!?]+|\n|$)/g) || [clean];
  const result: { text: string; start: number; end: number }[] = [];
  let cursor = 0;

  for (const seg of rawSegments) {
    const trimmed = seg.trim();
    if (!trimmed) {
      cursor += seg.length;
      continue;
    }
    // Wrap long sentences cleanly into lyric-sized chunks (~68 chars)
    if (trimmed.length <= 72) {
      result.push({ text: trimmed, start: cursor, end: cursor + seg.length });
    } else {
      const words = trimmed.split(/\s+/);
      let chunk = '';
      let chunkStart = cursor;
      for (const word of words) {
        if ((chunk + ' ' + word).trim().length > 68 && chunk) {
          result.push({ text: chunk, start: chunkStart, end: chunkStart + chunk.length });
          chunkStart += chunk.length + 1;
          chunk = word;
        } else {
          chunk = chunk ? `${chunk} ${word}` : word;
        }
      }
      if (chunk) {
        result.push({ text: chunk, start: chunkStart, end: cursor + seg.length });
      }
    }
    cursor += seg.length;
  }

  return result;
}

export const SynchronizedSpeechFeed: React.FC<SynchronizedSpeechFeedProps> = ({
  mode,
  transcriptText,
  responseText,
  spokenCharIndex,
  activePhraseText,
  errorText,
  idleStatusText,
}) => {
  const { visibleLines, activeIndex } = useMemo(() => {
    const sourceText =
      mode === 'error' && errorText
        ? errorText
        : responseText && responseText.trim()
        ? responseText
        : transcriptText && transcriptText.trim()
        ? transcriptText
        : '';

    if (!sourceText) {
      return { visibleLines: [] as string[], activeIndex: -1 };
    }

    const phrases = splitIntoPhrases(sourceText);
    if (phrases.length === 0) return { visibleLines: [], activeIndex: -1 };

    let active = phrases.length - 1;
    if (mode === 'speaking') {
      if (activePhraseText && activePhraseText.trim()) {
        const cleanTarget = activePhraseText.trim().toLowerCase();
        const phraseMatch = phrases.findIndex((p) => {
          const pl = p.text.toLowerCase();
          return pl === cleanTarget || cleanTarget.includes(pl) || pl.includes(cleanTarget);
        });
        if (phraseMatch >= 0) active = phraseMatch;
      } else if (spokenCharIndex >= 0) {
        const found = phrases.findIndex(
          (p) => spokenCharIndex >= p.start && spokenCharIndex <= p.end
        );
        if (found >= 0) active = found;
      }
    }

    // Show up to 3 upward-scrolling lines: [prev-2, prev-1, active]
    const startSlice = Math.max(0, active - 2);
    const slice = phrases.slice(startSlice, active + 1).map((p) => p.text);
    return {
      visibleLines: slice,
      activeIndex: slice.length - 1,
    };
  }, [mode, transcriptText, responseText, spokenCharIndex, activePhraseText, errorText]);

  if (visibleLines.length === 0) {
    return (
      <div className="min-h-[84px] flex flex-col items-center justify-center text-center px-4">
        <p className="text-xs os-mono tracking-wide text-[var(--text-muted)] transition-opacity duration-300">
          {idleStatusText}
        </p>
      </div>
    );
  }

  return (
    <div
      className="min-h-[84px] max-w-xl w-full flex flex-col items-center justify-end text-center px-4 space-y-1.5 overflow-hidden"
      aria-live="polite"
    >
      {visibleLines.map((line, idx) => {
        const distanceFromActive = activeIndex - idx;
        const opacityClass =
          distanceFromActive === 0
            ? 'opacity-100 text-sm sm:text-base font-medium translate-y-0'
            : distanceFromActive === 1
            ? 'opacity-45 text-xs sm:text-sm -translate-y-0.5'
            : 'opacity-20 text-xs -translate-y-1';

        return (
          <p
            key={`${idx}-${line.slice(0, 18)}`}
            className={`leading-snug transition-all duration-300 ease-out break-words max-w-full ${opacityClass}`}
            style={{
              color:
                mode === 'error' && distanceFromActive === 0
                  ? 'var(--status-warn)'
                  : 'var(--text-primary)',
            }}
          >
            {line}
          </p>
        );
      })}
    </div>
  );
};
