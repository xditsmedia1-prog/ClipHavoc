import React, { useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Copy,
  Loader2,
  RotateCcw,
  Scissors,
  Trash2,
} from 'lucide-react';
import { ClipSegment, FilmstripFrame } from '../types';

interface FilmstripTimelineProps {
  frames: FilmstripFrame[];
  loading: boolean;
  sourceDurationSec: number;
  padBeforeSec: number;
  padAfterSec: number;
  trimStartSec: number;
  trimEndSec: number;
  segments: ClipSegment[];
  selectedSegmentId: string | null;
  playheadTime: number;
  playbackSpeed: number;
  onSeek: (t: number) => void;
  onChangeTrim: (nextIn: number, nextOut: number) => void;
  onSelectSegment: (id: string | null) => void;
  onUpdateSegment: (id: string, start: number, end: number) => void;
  onSplitAtPlayhead: () => void;
  onRemoveSegment: () => void;
  onDuplicateSegment: () => void;
  onMoveSegment: (dir: -1 | 1) => void;
  onResetTimeline: () => void;
}

type DragInfo =
  | { kind: 'scrub' }
  | { kind: 'trim_in' }
  | { kind: 'trim_out' }
  | { kind: 'seg_start_track'; segId: string; otherEnd: number }
  | { kind: 'seg_end_track'; segId: string; otherStart: number }
  | { kind: 'seg_start_rel'; segId: string; origStart: number; otherEnd: number; startX: number }
  | { kind: 'seg_end_rel'; segId: string; otherStart: number; origEnd: number; startX: number };

export const FilmstripTimeline: React.FC<FilmstripTimelineProps> = ({
  frames,
  loading,
  sourceDurationSec,
  padBeforeSec,
  padAfterSec,
  trimStartSec,
  trimEndSec,
  segments,
  selectedSegmentId,
  playheadTime,
  playbackSpeed,
  onSeek,
  onChangeTrim,
  onSelectSegment,
  onUpdateSegment,
  onSplitAtPlayhead,
  onRemoveSegment,
  onDuplicateSegment,
  onMoveSegment,
  onResetTimeline,
}) => {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [dragInfo, setDragInfo] = useState<DragInfo | null>(null);

  const safeDur = Math.max(1.0, sourceDurationSec || 1.0);
  const inPct = Math.max(0, Math.min(100, (trimStartSec / safeDur) * 100));
  const outPct = Math.max(inPct, Math.min(100, (trimEndSec / safeDur) * 100));
  const playheadPct = Math.max(0, Math.min(100, (playheadTime / safeDur) * 100));

  const selectedIndex = segments.findIndex((s) => s.id === selectedSegmentId);
  const activeSegIndex = selectedIndex >= 0 ? selectedIndex : 0;

  const activeDuration = useMemo(() => {
    const raw =
      segments.length > 0
        ? segments.reduce((sum, s) => sum + Math.max(0, s.end - s.start), 0)
        : Math.max(0.5, trimEndSec - trimStartSec);
    return raw / Math.max(1.0, playbackSpeed || 1.0);
  }, [segments, trimStartSec, trimEndSec, playbackSpeed]);

  const timeFromClientX = (clientX: number): number => {
    const el = trackRef.current;
    if (!el) return playheadTime;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return playheadTime;
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    return Number((ratio * safeDur).toFixed(2));
  };

  const handleTrackPointerDown = (e: React.PointerEvent) => {
    e.preventDefault();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    setDragInfo({ kind: 'scrub' });
    onSeek(timeFromClientX(e.clientX));
  };

  const handleTrackPointerMove = (e: React.PointerEvent) => {
    if (!dragInfo) return;
    const t = timeFromClientX(e.clientX);
    if (dragInfo.kind === 'scrub') {
      onSeek(t);
    } else if (dragInfo.kind === 'trim_in') {
      const nextIn = Math.max(0, Math.min(t, trimEndSec - 0.5));
      onChangeTrim(nextIn, trimEndSec);
      onSeek(nextIn);
    } else if (dragInfo.kind === 'trim_out') {
      const nextOut = Math.min(safeDur, Math.max(t, trimStartSec + 0.5));
      onChangeTrim(trimStartSec, nextOut);
      onSeek(nextOut);
    } else if (dragInfo.kind === 'seg_start_track') {
      const nextS = Math.max(0, Math.min(t, dragInfo.otherEnd - 0.3));
      onUpdateSegment(dragInfo.segId, nextS, dragInfo.otherEnd);
      onSeek(nextS);
    } else if (dragInfo.kind === 'seg_end_track') {
      const nextE = Math.min(safeDur, Math.max(t, dragInfo.otherStart + 0.3));
      onUpdateSegment(dragInfo.segId, dragInfo.otherStart, nextE);
      onSeek(nextE);
    } else if (dragInfo.kind === 'seg_start_rel') {
      const w = trackRef.current?.getBoundingClientRect().width || 400;
      const dt = ((e.clientX - dragInfo.startX) / Math.max(120, w)) * safeDur;
      const nextS = Number(Math.max(0, Math.min(dragInfo.origStart + dt, dragInfo.otherEnd - 0.3)).toFixed(2));
      onUpdateSegment(dragInfo.segId, nextS, dragInfo.otherEnd);
      onSeek(nextS);
    } else if (dragInfo.kind === 'seg_end_rel') {
      const w = trackRef.current?.getBoundingClientRect().width || 400;
      const dt = ((e.clientX - dragInfo.startX) / Math.max(120, w)) * safeDur;
      const nextE = Number(Math.min(safeDur, Math.max(dragInfo.origEnd + dt, dragInfo.otherStart + 0.3)).toFixed(2));
      onUpdateSegment(dragInfo.segId, dragInfo.otherStart, nextE);
      onSeek(nextE);
    }
  };

  const handleTrackPointerUp = () => {
    setDragInfo(null);
  };

  const canSplit =
    segments.length > 0
      ? segments.some((s) => playheadTime >= s.start + 0.25 && playheadTime <= s.end - 0.25)
      : playheadTime >= trimStartSec + 0.25 && playheadTime <= trimEndSec - 0.25;

  const hasPadBuffer = padBeforeSec > 0.05 || padAfterSec > 0.05;
  const origWinStartPct = Math.max(0, Math.min(100, (padBeforeSec / safeDur) * 100));
  const origWinEndPct = Math.max(
    origWinStartPct,
    Math.min(100, ((safeDur - padAfterSec) / safeDur) * 100)
  );

  return (
    <div className="space-y-3">
      {/* Toolbar & Shortcut Hints */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={onSplitAtPlayhead}
            disabled={!canSplit}
            title="Split active segment at playhead (S)"
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 disabled:opacity-40 border border-amber-500/40 text-amber-200 text-xs font-semibold transition"
          >
            <Scissors className="w-3.5 h-3.5" />
            Split (S)
          </button>

          <button
            type="button"
            onClick={onDuplicateSegment}
            title="Duplicate selected segment"
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-zinc-200 text-xs font-medium transition"
          >
            <Copy className="w-3.5 h-3.5" />
            Duplicate
          </button>

          <button
            type="button"
            onClick={onRemoveSegment}
            disabled={segments.length <= 1}
            title={
              segments.length <= 1
                ? 'Need at least 2 segments to remove one'
                : 'Remove selected segment'
            }
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-red-500/15 hover:bg-red-500/25 disabled:opacity-35 border border-red-500/30 text-red-200 text-xs font-medium transition"
          >
            <Trash2 className="w-3.5 h-3.5" />
            Remove
          </button>

          <button
            type="button"
            onClick={() => onMoveSegment(-1)}
            disabled={segments.length < 2 || activeSegIndex <= 0}
            title="Move selected segment left"
            className="p-1.5 rounded-lg bg-white/5 hover:bg-white/10 disabled:opacity-35 border border-white/10 text-zinc-200 transition"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => onMoveSegment(1)}
            disabled={segments.length < 2 || activeSegIndex >= segments.length - 1}
            title="Move selected segment right"
            className="p-1.5 rounded-lg bg-white/5 hover:bg-white/10 disabled:opacity-35 border border-white/10 text-zinc-200 transition"
          >
            <ArrowRight className="w-3.5 h-3.5" />
          </button>

          <button
            type="button"
            onClick={onResetTimeline}
            title="Reset trim & segments to initial viral window"
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-zinc-300 text-xs transition"
          >
            <RotateCcw className="w-3 h-3" />
            Reset
          </button>
        </div>

        <div className="flex items-center gap-3 text-[11px] font-mono text-zinc-400">
          {hasPadBuffer && (
            <span className="px-2 py-0.5 rounded bg-sky-500/15 border border-sky-500/30 text-sky-300 text-[10px]">
              ±15s Buffer (-{padBeforeSec.toFixed(1)}s / +{padAfterSec.toFixed(1)}s)
            </span>
          )}
          <span>
            Output:{' '}
            <span className="text-amber-300 font-bold">{activeDuration.toFixed(1)}s</span>
          </span>
        </div>
      </div>

      {/* Visual Filmstrip Strip */}
      <div className="space-y-1">
        <div className="flex items-center justify-between text-[10px] font-mono text-zinc-500 px-0.5">
          <span>0.0s</span>
          <span>Playhead: {playheadTime.toFixed(2)}s</span>
          <span>{safeDur.toFixed(1)}s source</span>
        </div>

        <div
          ref={trackRef}
          onPointerDown={handleTrackPointerDown}
          onPointerMove={handleTrackPointerMove}
          onPointerUp={handleTrackPointerUp}
          onPointerCancel={handleTrackPointerUp}
          className="relative h-16 rounded-xl overflow-hidden border border-white/15 bg-zinc-950 select-none cursor-ew-resize"
        >
          {/* Cached Frame Thumbnails */}
          <div className="absolute inset-0 flex">
            {frames.length > 0 ? (
              frames.map((fr, idx) => (
                <div key={`${fr.url}-${idx}`} className="flex-1 h-full overflow-hidden border-r border-black/30 last:border-r-0">
                  <img
                    src={fr.url}
                    alt={`Frame ${fr.time.toFixed(1)}s`}
                    draggable={false}
                    className="w-full h-full object-cover pointer-events-none"
                  />
                </div>
              ))
            ) : (
              <div className="w-full h-full flex items-center justify-center gap-2 text-xs text-zinc-500 bg-gradient-to-r from-zinc-900 via-zinc-800/50 to-zinc-900">
                {loading && <Loader2 className="w-3.5 h-3.5 animate-spin text-amber-400" />}
                <span>{loading ? 'Extracting filmstrip thumbnails...' : 'Filmstrip ready'}</span>
              </div>
            )}
          </div>

          {/* ±15s Padded Buffer Guide Lines */}
          {hasPadBuffer && (
            <>
              {padBeforeSec > 0.05 && (
                <div
                  style={{ left: `${origWinStartPct}%` }}
                  title="Original viral window start"
                  className="absolute top-0 bottom-0 w-px border-l border-dashed border-sky-400/70 pointer-events-none"
                />
              )}
              {padAfterSec > 0.05 && (
                <div
                  style={{ left: `${origWinEndPct}%` }}
                  title="Original viral window end"
                  className="absolute top-0 bottom-0 w-px border-l border-dashed border-sky-400/70 pointer-events-none"
                />
              )}
            </>
          )}

          {/* Active Kept Region Highlight vs Dimmed Buffer */}
          {segments.length === 0 ? (
            <>
              <div
                style={{ left: 0, width: `${inPct}%` }}
                className="absolute inset-y-0 bg-black/65 pointer-events-none"
              />
              <div
                style={{ left: `${outPct}%`, right: 0 }}
                className="absolute inset-y-0 bg-black/65 pointer-events-none"
              />
              <div
                style={{ left: `${inPct}%`, width: `${Math.max(1, outPct - inPct)}%` }}
                className="absolute inset-y-0 border-y-2 border-amber-400 bg-amber-400/10 pointer-events-none"
              />

              {/* Draggable In Handle */}
              <div
                onPointerDown={(e) => {
                  e.stopPropagation();
                  e.preventDefault();
                  (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                  setDragInfo({ kind: 'trim_in' });
                }}
                style={{ left: `${inPct}%` }}
                title={`Trim In (${trimStartSec.toFixed(1)}s) — drag or press I`}
                className="absolute top-0 bottom-0 -ml-1.5 w-3 bg-amber-400 hover:bg-amber-300 cursor-ew-resize flex items-center justify-center shadow-md z-10"
              >
                <div className="w-0.5 h-6 bg-black/70 rounded-full" />
              </div>

              {/* Draggable Out Handle */}
              <div
                onPointerDown={(e) => {
                  e.stopPropagation();
                  e.preventDefault();
                  (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                  setDragInfo({ kind: 'trim_out' });
                }}
                style={{ left: `${outPct}%` }}
                title={`Trim Out (${trimEndSec.toFixed(1)}s) — drag or press O`}
                className="absolute top-0 bottom-0 -ml-1.5 w-3 bg-amber-400 hover:bg-amber-300 cursor-ew-resize flex items-center justify-center shadow-md z-10"
              >
                <div className="w-0.5 h-6 bg-black/70 rounded-full" />
              </div>
            </>
          ) : (
            <>
              {/* Shade background slightly, illuminate kept segment spans */}
              <div className="absolute inset-0 bg-black/55 pointer-events-none" />
              {segments.map((seg) => {
                const sPct = Math.max(0, Math.min(100, (seg.start / safeDur) * 100));
                const ePct = Math.max(sPct, Math.min(100, (seg.end / safeDur) * 100));
                const isSel = seg.id === (segments[activeSegIndex]?.id || '');
                return (
                  <React.Fragment key={seg.id}>
                    <div
                      style={{ left: `${sPct}%`, width: `${Math.max(1, ePct - sPct)}%` }}
                      className={`absolute inset-y-0 pointer-events-none border-y-2 ${
                        isSel
                          ? 'border-amber-400 bg-amber-400/20'
                          : 'border-emerald-400/80 bg-emerald-400/10'
                      }`}
                    />
                    {isSel && (
                      <>
                        <div
                          onPointerDown={(e) => {
                            e.stopPropagation();
                            e.preventDefault();
                            (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                            setDragInfo({ kind: 'seg_start_track', segId: seg.id, otherEnd: seg.end });
                          }}
                          style={{ left: `${sPct}%` }}
                          title={`Segment start (${seg.start.toFixed(1)}s)`}
                          className="absolute top-0 bottom-0 -ml-1.5 w-3 bg-amber-400 hover:bg-amber-300 cursor-ew-resize flex items-center justify-center shadow-md z-10"
                        >
                          <div className="w-0.5 h-6 bg-black/70 rounded-full" />
                        </div>
                        <div
                          onPointerDown={(e) => {
                            e.stopPropagation();
                            e.preventDefault();
                            (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                            setDragInfo({ kind: 'seg_end_track', segId: seg.id, otherStart: seg.start });
                          }}
                          style={{ left: `${ePct}%` }}
                          title={`Segment end (${seg.end.toFixed(1)}s)`}
                          className="absolute top-0 bottom-0 -ml-1.5 w-3 bg-amber-400 hover:bg-amber-300 cursor-ew-resize flex items-center justify-center shadow-md z-10"
                        >
                          <div className="w-0.5 h-6 bg-black/70 rounded-full" />
                        </div>
                      </>
                    )}
                  </React.Fragment>
                );
              })}
            </>
          )}

          {/* Playhead Needle */}
          <div
            style={{ left: `${playheadPct}%` }}
            className="absolute top-0 bottom-0 w-0.5 bg-white shadow-[0_0_8px_rgba(255,255,255,0.9)] pointer-events-none z-20"
          >
            <div className="w-2.5 h-2.5 -ml-1 bg-white rotate-45 -mt-1 shadow" />
          </div>
        </div>
      </div>

      {/* Ordered Segment Sequence Blocks */}
      {segments.length > 0 ? (
        <div className="space-y-1.5">
          <div className="text-[11px] font-semibold text-zinc-300 flex items-center justify-between">
            <span>Ordered Output Segments ({segments.length})</span>
            <span className="text-[10px] font-normal text-zinc-500">
              Drag edges to adjust bounds · Use Move Left/Right to reorder
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {segments.map((seg, idx) => {
              const dur = Math.max(0.1, seg.end - seg.start);
              const isSel = seg.id === (segments[activeSegIndex]?.id || '');
              return (
                <div
                  key={seg.id}
                  onClick={() => {
                    onSelectSegment(seg.id);
                    onSeek(seg.start);
                  }}
                  className={`relative flex items-center gap-2 px-3 py-2 rounded-xl border text-xs cursor-pointer transition select-none ${
                    isSel
                      ? 'bg-amber-500/20 border-amber-400 text-amber-100'
                      : 'bg-dark-control border-white/10 text-zinc-300 hover:border-white/25'
                  }`}
                >
                  {/* Left edge resize grip */}
                  <div
                    onPointerDown={(e) => {
                      e.stopPropagation();
                      e.preventDefault();
                      onSelectSegment(seg.id);
                      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                      setDragInfo({
                        kind: 'seg_start_rel',
                        segId: seg.id,
                        origStart: seg.start,
                        otherEnd: seg.end,
                        startX: e.clientX,
                      });
                    }}
                    onPointerMove={handleTrackPointerMove}
                    onPointerUp={handleTrackPointerUp}
                    title="Drag left/right to adjust segment start"
                    className="w-1.5 h-6 rounded-full bg-amber-400/70 hover:bg-amber-300 cursor-ew-resize"
                  />
                  <div className="space-y-0.5">
                    <div className="font-bold text-[11px]">
                      Seg #{idx + 1} · {dur.toFixed(1)}s
                    </div>
                    <div className="text-[10px] font-mono text-zinc-400">
                      {seg.start.toFixed(1)}s – {seg.end.toFixed(1)}s
                    </div>
                  </div>
                  {/* Right edge resize grip */}
                  <div
                    onPointerDown={(e) => {
                      e.stopPropagation();
                      e.preventDefault();
                      onSelectSegment(seg.id);
                      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                      setDragInfo({
                        kind: 'seg_end_rel',
                        segId: seg.id,
                        otherStart: seg.start,
                        origEnd: seg.end,
                        startX: e.clientX,
                      });
                    }}
                    onPointerMove={handleTrackPointerMove}
                    onPointerUp={handleTrackPointerUp}
                    title="Drag left/right to adjust segment end"
                    className="w-1.5 h-6 rounded-full bg-amber-400/70 hover:bg-amber-300 cursor-ew-resize"
                  />
                </div>
              );
            })}
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-xl bg-dark-control/70 border border-white/10 text-[11px] text-zinc-300">
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded bg-amber-500/20 border border-amber-500/40 text-amber-300 font-mono font-semibold">
              Kept: {trimStartSec.toFixed(1)}s – {trimEndSec.toFixed(1)}s ({(trimEndSec - trimStartSec).toFixed(1)}s)
            </span>
            <span className="text-zinc-500">
              Drag handles or press <kbd className="px-1 py-0.5 rounded bg-white/10 text-zinc-200">I</kbd>/<kbd className="px-1 py-0.5 rounded bg-white/10 text-zinc-200">O</kbd> to trim, <kbd className="px-1 py-0.5 rounded bg-white/10 text-zinc-200">S</kbd> to split
            </span>
          </div>
          <div className="text-[10px] font-mono text-zinc-500">
            Space Play/Pause · ←/→ ±0.1s (Shift ±1.0s)
          </div>
        </div>
      )}
    </div>
  );
};