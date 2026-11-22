import React, { useRef, useState, useEffect } from 'react';
import { PlayerRef } from '@remotion/player';
import { Word, LayoutRange, StyleConfig } from '../types';
import {
  Layers,
  Type,
  Volume2,
  Check,
  X,
  Sparkles,
  Scissors,
  ZoomIn,
  ZoomOut,
  RotateCcw,
} from 'lucide-react';

interface BottomTimelineProps {
  durationSec: number;
  fps: number;
  currentFrame: number;
  onSeek: (frame: number) => void;
  words: Word[];
  onUpdateWord: (index: number, updated: Word) => void;
  layoutRanges: LayoutRange[];
  onUpdateLayoutRanges?: (ranges: LayoutRange[]) => void;
  onSplitLayout?: (timeSec: number) => void;
  sfxCues: Array<{ role?: string; approxTime?: number; time?: number; sfxFile?: string }>;
  styleConfig?: StyleConfig;
  playerRef?: React.RefObject<PlayerRef>;
}

export const BottomTimeline: React.FC<BottomTimelineProps> = React.memo(({
  durationSec,
  fps,
  currentFrame,
  onSeek,
  words,
  onUpdateWord,
  layoutRanges,
  onUpdateLayoutRanges,
  onSplitLayout,
  sfxCues,
  styleConfig,
  playerRef,
}) => {
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const trackCanvasRef = useRef<HTMLDivElement>(null);
  const playheadRef = useRef<HTMLDivElement>(null);

  const [zoom, setZoom] = useState<number>(2.5);
  const [editingWordIdx, setEditingWordIdx] = useState<number | null>(null);
  const [editText, setEditText] = useState<string>('');
  const [editStyle, setEditStyle] = useState<'normal' | 'scream' | 'profanity'>('normal');

  const dur = Math.max(1, durationSec);
  const currentTime = currentFrame / fps;
  const playheadPct = Math.max(0, Math.min(100, (currentTime / dur) * 100));

  // Decoupled Playhead Animation: direct DOM manipulation from Remotion Player's frameupdate
  useEffect(() => {
    const player = playerRef?.current;
    if (!player) return;

    const onFrame = (e: any) => {
      const frame = e.detail?.frame ?? 0;
      const sec = frame / fps;
      const pct = Math.max(0, Math.min(100, (sec / dur) * 100));
      if (playheadRef.current) {
        playheadRef.current.style.left = `${pct}%`;
      }
    };

    player.addEventListener('frameupdate', onFrame);
    return () => player.removeEventListener('frameupdate', onFrame);
  }, [playerRef, fps, dur]);

  // Handle timeline click / scrub
  const handleTimelineClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!trackCanvasRef.current) return;
    const rect = trackCanvasRef.current.getBoundingClientRect();
    const x = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const pct = x / rect.width;
    const targetSec = pct * dur;
    const targetFrame = Math.max(0, Math.min(Math.round(dur * fps), Math.round(targetSec * fps)));
    onSeek(targetFrame);
  };

  // Zoom with Ctrl + Wheel
  const handleWheel = (e: React.WheelEvent) => {
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      const delta = e.deltaY < 0 ? 0.35 : -0.35;
      setZoom((prev) => Math.min(6.0, Math.max(1.0, +(prev + delta).toFixed(2))));
    }
  };

  // Split layout track at current playhead
  const handleSplitLayoutClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (onSplitLayout) {
      onSplitLayout(currentTime);
    }
  };

  // Cycle layout type for a specific slice
  const handleCycleSliceLayout = (sliceIndex: number) => {
    if (!onUpdateLayoutRanges) return;
    const LAYOUT_CYCLE = [
      'split_50_50',
      'split_42_58',
      'fullscreen_cam',
      'fullscreen_gameplay',
      'blurred_pillarbox',
    ];
    const currentList =
      layoutRanges && layoutRanges.length > 0
        ? [...layoutRanges]
        : [{ start: 0, end: dur, layout: styleConfig?.layout?.name || 'split_50_50', content: [0, 1] }];

    const targetSlice = currentList[sliceIndex];
    if (!targetSlice) return;

    const curLayout = targetSlice.layout || 'split_50_50';
    const nextIdx = (LAYOUT_CYCLE.indexOf(curLayout) + 1) % LAYOUT_CYCLE.length;
    currentList[sliceIndex] = {
      ...targetSlice,
      layout: LAYOUT_CYCLE[nextIdx] as any,
    };
    onUpdateLayoutRanges(currentList);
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

  // Dynamic tick intervals based on zoom level
  const tickStep = zoom >= 4 ? 1 : zoom >= 2 ? 2 : 5;
  const ticksCount = Math.ceil(dur / tickStep);
  const ticks = Array.from({ length: ticksCount + 1 }, (_, i) => i * tickStep).filter((t) => t <= dur);

  const effectiveLayoutRanges =
    layoutRanges && layoutRanges.length > 0
      ? layoutRanges
      : [{ start: 0, end: dur, layout: styleConfig?.layout?.name || 'split_50_50', content: [0, 1] }];

  return (
    <footer className="h-[185px] w-full bg-[#111113] border-t border-[rgba(255,255,255,0.08)] flex flex-col shrink-0 select-none relative z-30">
      {/* Top Track Header Bar */}
      <div className="h-7 border-b border-[rgba(255,255,255,0.08)] px-3 flex items-center justify-between text-[11px] font-mono text-[#8E8E93] bg-[#141416]">
        {/* Left Stats */}
        <div className="flex items-center gap-3">
          <span className="text-[#F4F4F5] font-semibold">MULTI-TRACK TIMELINE</span>
          <span className="hidden sm:inline">{words.length} timed words</span>
          <span className="hidden sm:inline">{sfxCues.length} SFX cues</span>
        </div>

        {/* Center / Right: Split Layout & Zoom Controls */}
        <div className="flex items-center gap-2">
          {/* Split Layout (S) Button */}
          <button
            onClick={handleSplitLayoutClick}
            className="flex items-center gap-1 px-2 py-0.5 rounded bg-[#0284C7]/20 hover:bg-[#0284C7]/30 text-[#38BDF8] border border-[#0284C7]/40 text-[10px] font-semibold transition-colors"
            title="Slice layout at playhead (Hotkey: S)"
          >
            <Scissors className="w-3 h-3" />
            <span>Split Layout (S)</span>
          </button>

          {/* Zoom Slider & Buttons */}
          <div className="flex items-center gap-1.5 bg-[#18181B] px-2 py-0.5 rounded border border-[rgba(255,255,255,0.08)]">
            <button
              onClick={() => setZoom((z) => Math.max(1.0, +(z - 0.5).toFixed(2)))}
              disabled={zoom <= 1.0}
              className="text-[#8E8E93] hover:text-[#F4F4F5] disabled:opacity-30"
              title="Zoom Out"
            >
              <ZoomOut className="w-3 h-3" />
            </button>

            <input
              type="range"
              min="1.0"
              max="6.0"
              step="0.25"
              value={zoom}
              onChange={(e) => setZoom(parseFloat(e.target.value))}
              className="w-16 h-1 bg-[#27272A] accent-[#F59E0B] rounded cursor-pointer"
              title={`Zoom: ${zoom.toFixed(2)}x (Ctrl + Wheel)`}
            />

            <button
              onClick={() => setZoom((z) => Math.min(6.0, +(z + 0.5).toFixed(2)))}
              disabled={zoom >= 6.0}
              className="text-[#8E8E93] hover:text-[#F4F4F5] disabled:opacity-30"
              title="Zoom In"
            >
              <ZoomIn className="w-3 h-3" />
            </button>

            <button
              onClick={() => setZoom(1.0)}
              className={`text-[9px] font-mono px-1 rounded transition-colors ${
                zoom > 1.0 ? 'text-[#F59E0B] hover:bg-[#202024]' : 'text-[#52525B]'
              }`}
              title="Reset Zoom (1x)"
            >
              {zoom.toFixed(1)}x
            </button>
          </div>
        </div>
      </div>

      {/* Main Track Canvas Row */}
      <div className="flex-1 flex overflow-hidden">
        {/* Track Labels Column (Left 110px) */}
        <div className="w-28 border-r border-[rgba(255,255,255,0.08)] bg-[#141416] flex flex-col text-[10px] font-semibold text-[#8E8E93] shrink-0 z-10">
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

        {/* Tracks Content Area (Scrollable with zoom + Clickable) */}
        <div
          ref={scrollContainerRef}
          onWheel={handleWheel}
          className="flex-1 h-full overflow-x-auto overflow-y-hidden cursor-pointer bg-[#0D0D0E] relative"
        >
          {/* Inner Tracks Layer (Expanded width when zoomed) */}
          <div
            ref={trackCanvasRef}
            onClick={handleTimelineClick}
            style={{ width: `${zoom * 100}%`, minWidth: '100%', height: '100%', position: 'relative' }}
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
              {effectiveLayoutRanges.map((lr, i) => {
                const left = (lr.start / dur) * 100;
                const width = Math.max(1, ((lr.end - lr.start) / dur) * 100);
                const isCam = lr.layout === 'fullscreen_cam';
                const isGame = lr.layout === 'fullscreen_gameplay' || lr.layout === 'fullscreen';
                const isBlur = lr.layout === 'blurred_pillarbox';
                const isSplit42 = lr.layout === 'split_42_58';

                let colorClasses = 'bg-[#10B981]/20 border-[#10B981]/60 text-[#34D399] hover:border-[#34D399]';
                let displayLabel = '50 / 50';

                if (isCam) {
                  colorClasses = 'bg-[#F59E0B]/25 border-[#F59E0B]/70 text-[#F59E0B] hover:border-[#F59E0B] shadow-[0_0_8px_rgba(245,158,11,0.2)]';
                  displayLabel = 'FULL CAM';
                } else if (isGame) {
                  colorClasses = 'bg-[#0284C7]/25 border-[#0284C7]/70 text-[#38BDF8] hover:border-[#38BDF8] shadow-[0_0_8px_rgba(56,189,248,0.2)]';
                  displayLabel = 'FULL GAME';
                } else if (isBlur) {
                  colorClasses = 'bg-[#8B5CF6]/25 border-[#8B5CF6]/70 text-[#C4B5FD] hover:border-[#A78BFA]';
                  displayLabel = 'BLUR 16:9';
                } else if (isSplit42) {
                  colorClasses = 'bg-[#0D9488]/25 border-[#0D9488]/70 text-[#2DD4BF] hover:border-[#2DD4BF]';
                  displayLabel = '42 / 58';
                }

                return (
                  <div
                    key={i}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleCycleSliceLayout(i);
                    }}
                    style={{ left: `${left}%`, width: `${width}%` }}
                    className={`absolute top-1 bottom-1 border rounded px-1.5 flex items-center justify-between text-[9px] font-mono truncate overflow-hidden cursor-pointer transition-colors shadow-sm ${colorClasses}`}
                    title={`Layout: ${lr.layout} (${lr.start.toFixed(1)}s - ${lr.end.toFixed(1)}s) - Click to toggle framing`}
                  >
                    <span className="font-bold truncate">{displayLabel}</span>
                    <span className="text-[8px] opacity-70 ml-1 hidden md:inline">
                      {lr.start.toFixed(1)}s-{lr.end.toFixed(1)}s
                    </span>
                  </div>
                );
              })}
            </div>

            {/* 2. CAPTIONS Track */}
            <div className="h-11 w-full border-b border-[rgba(255,255,255,0.05)] relative py-1 overflow-hidden">
              {words.map((w, idx) => {
                const left = (w.start / dur) * 100;
                const width = Math.max(0.8, ((w.end - w.start) / dur) * 100);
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
                    className="absolute top-1 bottom-1 px-1.5 rounded-full bg-[rgba(245,158,11,0.2)] border border-[#F59E0B] flex items-center gap-1 text-[8px] font-mono text-[#F59E0B] -translate-x-1/2 whitespace-nowrap shadow-sm"
                    title={`SFX: ${cue.role || 'hit'} at ${t.toFixed(2)}s`}
                  >
                    <Sparkles className="w-2.5 h-2.5" />
                    <span>{cue.role || 'hit'}</span>
                  </div>
                );
              })}
            </div>

            {/* Active Amber Playhead Line (Manipulated via playheadRef DOM transform for 60fps smoothness) */}
            <div
              ref={playheadRef}
              style={{ left: `${playheadPct}%` }}
              className="absolute top-0 bottom-0 w-[2px] bg-[#F59E0B] pointer-events-none z-30 shadow-[0_0_8px_#F59E0B]"
            >
              {/* Playhead Top Pin */}
              <div className="w-2.5 h-2.5 bg-[#F59E0B] rounded-full -translate-x-[4px] -translate-y-1 shadow-[0_0_6px_rgba(245,158,11,0.8)]" />
            </div>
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
});