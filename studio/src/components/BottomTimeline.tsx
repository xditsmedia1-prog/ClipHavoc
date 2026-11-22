import React, { useRef, useState } from 'react';
import { Word, LayoutRange, StyleConfig } from '../types';
import { Layers, Type, Volume2, Check, X, Sparkles } from 'lucide-react';

interface BottomTimelineProps {
  durationSec: number;
  fps: number;
  currentFrame: number;
  onSeek: (frame: number) => void;
  words: Word[];
  onUpdateWord: (index: number, updated: Word) => void;
  layoutRanges: LayoutRange[];
  sfxCues: Array<{ role?: string; approxTime?: number; time?: number; sfxFile?: string }>;
  styleConfig?: StyleConfig;
}

export const BottomTimeline: React.FC<BottomTimelineProps> = ({
  durationSec,
  fps,
  currentFrame,
  onSeek,
  words,
  onUpdateWord,
  layoutRanges,
  sfxCues,
  styleConfig,
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const [editingWordIdx, setEditingWordIdx] = useState<number | null>(null);
  const [editText, setEditText] = useState<string>('');
  const [editStyle, setEditStyle] = useState<'normal' | 'scream' | 'profanity'>('normal');

  const dur = Math.max(1, durationSec);
  const currentTime = currentFrame / fps;
  const playheadPct = Math.max(0, Math.min(100, (currentTime / dur) * 100));

  // Handle timeline scrub
  const handleTimelineClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!containerRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    const x = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const pct = x / rect.width;
    const targetSec = pct * dur;
    const targetFrame = Math.max(0, Math.min(Math.round(dur * fps), Math.round(targetSec * fps)));
    onSeek(targetFrame);
  };

  const handleEditClick = (e: React.MouseEvent, idx: number, w: Word) => {
    e.stopPropagation();
    setEditingWordIdx(idx);
    setEditText(w.text);
    setEditStyle(w.style || 'normal');
  };

  const handleSaveEdit = () => {
    if (editingWordIdx === null) return;
    const orig = words[editingWordIdx];
    onUpdateWord(editingWordIdx, {
      ...orig,
      text: editText.trim(),
      style: editStyle,
    });
    setEditingWordIdx(null);
  };

  // Generate ruler tick marks (every 5 seconds)
  const ticksCount = Math.ceil(dur / 5);
  const ticks = Array.from({ length: ticksCount + 1 }, (_, i) => i * 5).filter((t) => t <= dur);

  return (
    <footer className="h-[185px] w-full bg-[#111113] border-t border-[rgba(255,255,255,0.08)] flex flex-col shrink-0 select-none relative z-30">
      {/* Top Track Header Bar */}
      <div className="h-7 border-b border-[rgba(255,255,255,0.08)] px-3 flex items-center justify-between text-[11px] font-mono text-[#8E8E93] bg-[#141416]">
        <div className="flex items-center gap-4">
          <span className="text-[#F4F4F5] font-semibold">MULTI-TRACK TIMELINE</span>
          <span>{words.length} timed words</span>
          <span>{sfxCues.length} SFX cues</span>
        </div>
        <div className="text-[#52525B]">Click any word chip to edit typo / emphasis</div>
      </div>

      {/* Main Track Canvas */}
      <div className="flex-1 flex overflow-hidden">
        {/* Track Labels Column (Left 110px) */}
        <div className="w-28 border-r border-[rgba(255,255,255,0.08)] bg-[#141416] flex flex-col text-[10px] font-semibold text-[#8E8E93] shrink-0">
          <div className="h-5 border-b border-[rgba(255,255,255,0.05)] px-2 flex items-center text-[9px] font-mono text-[#52525B]">
            TIME
          </div>
          <div className="h-9 border-b border-[rgba(255,255,255,0.05)] px-2 flex items-center gap-1.5">
            <Layers className="w-3 h-3 text-[#38BDF8]" />
            <span>LAYOUT</span>
          </div>
          <div className="h-11 border-b border-[rgba(255,255,255,0.05)] px-2 flex items-center gap-1.5">
            <Type className="w-3 h-3 text-[#FFE600]" />
            <span>CAPTIONS</span>
          </div>
          <div className="flex-1 px-2 flex items-center gap-1.5">
            <Volume2 className="w-3 h-3 text-[#F59E0B]" />
            <span>SFX</span>
          </div>
        </div>

        {/* Tracks Content Area (Scrollable / Clickable) */}
        <div
          ref={containerRef}
          onClick={handleTimelineClick}
          className="flex-1 h-full relative overflow-x-hidden overflow-y-hidden cursor-pointer bg-[#0D0D0E]"
        >
          {/* Ruler Ticks */}
          <div className="h-5 w-full border-b border-[rgba(255,255,255,0.05)] relative flex items-center bg-[#111113]">
            {ticks.map((t) => {
              const leftPct = (t / dur) * 100;
              return (
                <div
                  key={t}
                  style={{ left: `${leftPct}%` }}
                  className="absolute top-0 bottom-0 flex flex-col items-center pointer-events-none"
                >
                  <div className="h-2 w-[1px] bg-[rgba(255,255,255,0.2)]" />
                  <span className="text-[9px] font-mono text-[#52525B] -translate-x-1/2 mt-0.5">
                    {t}s
                  </span>
                </div>
              );
            })}
          </div>

          {/* 1. LAYOUT Track */}
          <div className="h-9 w-full border-b border-[rgba(255,255,255,0.05)] relative px-0.5 py-1">
            {layoutRanges && layoutRanges.length > 0 ? (
              layoutRanges.map((lr, i) => {
                const left = (lr.start / dur) * 100;
                const width = Math.max(1, ((lr.end - lr.start) / dur) * 100);
                return (
                  <div
                    key={i}
                    style={{ left: `${left}%`, width: `${width}%` }}
                    className="absolute top-1 bottom-1 bg-[#0284C7]/20 border border-[#0284C7]/50 rounded px-1.5 flex items-center text-[9px] font-mono text-[#38BDF8] truncate overflow-hidden"
                  >
                    {lr.layout}
                  </div>
                );
              })
            ) : (
              <div
                style={{ left: 0, width: '100%' }}
                className="absolute top-1 bottom-1 bg-[#0284C7]/15 border border-[#0284C7]/30 rounded px-2 flex items-center text-[9px] font-mono text-[#38BDF8]"
              >
                {styleConfig?.layout?.name || 'split_50_50'}
              </div>
            )}
          </div>

          {/* 2. CAPTIONS Track */}
          <div className="h-11 w-full border-b border-[rgba(255,255,255,0.05)] relative py-1 overflow-hidden">
            {words.map((w, idx) => {
              const left = (w.start / dur) * 100;
              const width = Math.max(1.2, ((w.end - w.start) / dur) * 100);
              const isCurrent = w.start <= currentTime && currentTime <= w.end;
              const isScream = w.style === 'scream';

              return (
                <div
                  key={idx}
                  onClick={(e) => handleEditClick(e, idx, w)}
                  style={{ left: `${left}%`, width: `${width}%` }}
                  className={`absolute top-1 bottom-1 rounded px-1 flex items-center justify-center font-mono text-[9px] font-bold border transition-transform cursor-pointer truncate ${
                    isCurrent
                      ? 'bg-[#FFE600] text-[#09090B] border-[#FFE600] scale-105 z-20 shadow-[0_0_8px_rgba(255,230,0,0.6)]'
                      : isScream
                      ? 'bg-[rgba(255,42,42,0.25)] text-[#FF2A2A] border-[rgba(255,42,42,0.5)] hover:border-[#FF2A2A]'
                      : 'bg-[#18181B] text-[#F4F4F5] border-[rgba(255,255,255,0.1)] hover:border-[#FFE600]'
                  }`}
                  title={`${w.text} (${w.start.toFixed(2)}s - ${w.end.toFixed(2)}s)`}
                >
                  {w.text}
                </div>
              );
            })}
          </div>

          {/* 3. SFX Track */}
          <div className="h-9 w-full relative py-1">
            {sfxCues.map((cue, idx) => {
              const t = cue.approxTime ?? cue.time ?? 0;
              const left = (t / dur) * 100;
              return (
                <div
                  key={idx}
                  style={{ left: `${left}%` }}
                  className="absolute top-1 bottom-1 px-1.5 rounded-full bg-[rgba(245,158,11,0.2)] border border-[#F59E0B] flex items-center gap-1 text-[8px] font-mono text-[#F59E0B] -translate-x-1/2 whitespace-nowrap"
                  title={`SFX: ${cue.role || 'hit'} at ${t.toFixed(2)}s`}
                >
                  <Sparkles className="w-2.5 h-2.5" />
                  <span>{cue.role || 'hit'}</span>
                </div>
              );
            })}
          </div>

          {/* Active Amber Playhead Line */}
          <div
            style={{ left: `${playheadPct}%` }}
            className="absolute top-0 bottom-0 w-[2px] bg-[#F59E0B] pointer-events-none z-30 shadow-[0_0_8px_#F59E0B]"
          >
            {/* Playhead Top Pin */}
            <div className="w-2.5 h-2.5 bg-[#F59E0B] rounded-full -translate-x-[4px] -translate-y-1 shadow-[0_0_6px_rgba(245,158,11,0.8)]" />
          </div>
        </div>
      </div>

      {/* Inline Caption Edit Popover */}
      {editingWordIdx !== null && (
        <div className="absolute bottom-24 left-1/2 -translate-x-1/2 bg-[#18181B] border border-[#F59E0B] p-3 rounded-lg shadow-2xl z-50 flex items-center gap-3">
          <div className="flex flex-col gap-1">
            <span className="text-[10px] font-mono text-[#8E8E93]">EDIT CAPTION WORD</span>
            <input
              type="text"
              value={editText}
              onChange={(e) => setEditText(e.target.value)}
              className="bg-[#09090B] text-xs font-bold text-[#F4F4F5] px-2 py-1 rounded border border-[rgba(255,255,255,0.15)] outline-none focus:border-[#F59E0B]"
              autoFocus
            />
          </div>

          <div className="flex flex-col gap-1">
            <span className="text-[10px] font-mono text-[#8E8E93]">STYLE</span>
            <select
              value={editStyle}
              onChange={(e) => setEditStyle(e.target.value as any)}
              className="bg-[#09090B] text-xs font-semibold text-[#F4F4F5] px-2 py-1 rounded border border-[rgba(255,255,255,0.15)] outline-none"
            >
              <option value="normal">Normal</option>
              <option value="scream">Scream (Pop)</option>
              <option value="profanity">Profanity (Red)</option>
            </select>
          </div>

          <div className="flex items-center gap-1.5 self-end pt-3">
            <button
              onClick={handleSaveEdit}
              className="px-2.5 py-1 bg-[#F59E0B] hover:bg-[#D97706] text-[#09090B] text-xs font-bold rounded flex items-center gap-1"
            >
              <Check className="w-3.5 h-3.5 stroke-[3]" />
              <span>Save</span>
            </button>
            <button
              onClick={() => setEditingWordIdx(null)}
              className="p-1 text-[#8E8E93] hover:text-[#F4F4F5] rounded"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>
      )}
    </footer>
  );
};
