import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookmarkCheck,
  Check,
  Clock,
  FileEdit,
  Gauge,
  Loader2,
  Rocket,
  Save,
  Scissors,
  Send,
  Sparkles,
  Trash2,
} from 'lucide-react';
import {
  addGlossaryEntry,
  bulkDeleteClips,
  getClip,
  getClipFrameUrl,
  patchClipDraft,
  reexportClip,
  saveCreatorLayout,
} from '../api';
import { CAPTION_STYLES, LAYOUT_SPECS, normalizeCaptionStyleId } from '../presets';
import {
  ClipManifest,
  ClipSummary,
  CreatorProfile,
  CropBox,
  JobRecord,
  PacingModeId,
  Word,
} from '../types';
import { CanvasPreview } from './CanvasPreview';
import { CropEditorCanvas } from './CropEditorCanvas';

interface ClipEditorViewProps {
  clips: ClipSummary[];
  selectedClipId: string;
  creators: Record<string, CreatorProfile>;
  activeJobs: JobRecord[];
  showSafeZones: boolean;
  onToggleSafeZones: () => void;
  onSelectClip: (clipId: string) => void;
  onReexportQueued: (job: JobRecord) => void;
  onCreatorsUpdated: () => void;
  onSendToPublish?: (clipId: string) => void;
  onClipDeleted?: (clipId: string) => void;
}

const PACING_OPTIONS: Array<{ id: PacingModeId; label: string; desc: string }> = [
  { id: 'raw', label: 'Raw', desc: 'Original timing untouched' },
  { id: 'normal', label: 'Normal', desc: 'Trim >2.4s silent gaps' },
  { id: 'tight', label: 'Tight / Cut Dead Air', desc: 'Jump-cut gaps >0.85s' },
];

const SPEED_OPTIONS = [1.0, 1.05, 1.1, 1.15, 1.25];

type SaveState = 'saved' | 'unsaved' | 'settling' | 'saving';

const normCrop = (c: any, fallback: CropBox): CropBox => {
  if (!c) return fallback;
  const x = Number(c.x ?? c.xPct ?? fallback.x);
  const y = Number(c.y ?? c.yPct ?? fallback.y);
  const w = Number(c.w ?? c.wPct ?? fallback.w);
  const h = Number(c.h ?? c.hPct ?? fallback.h);
  return { x, y, w, h, xPct: x, yPct: y, wPct: w, hPct: h };
};

export const ClipEditorView: React.FC<ClipEditorViewProps> = ({
  clips,
  selectedClipId,
  creators,
  activeJobs,
  showSafeZones,
  onToggleSafeZones,
  onSelectClip,
  onReexportQueued,
  onCreatorsUpdated,
  onSendToPublish,
  onClipDeleted,
}) => {
  const [loading, setLoading] = useState(false);
  const [manifest, setManifest] = useState<ClipManifest | null>(null);
  const [clipStatus, setClipStatus] = useState<'draft' | 'exported'>('draft');
  const [glossary, setGlossary] = useState<Record<string, string>>({});

  // Editable local state (100% instant Canvas preview, 0 network calls while dragging/typing)
  const [facecamCrop, setFacecamCrop] = useState<CropBox>({ x: 0.74, y: 0.02, w: 0.24, h: 0.28 });
  const [gameplayCrop, setGameplayCrop] = useState<CropBox>({ x: 0.08, y: 0.0, w: 0.56, h: 1.0 });
  const [faceSizePercent, setFaceSizePercent] = useState<number>(50);
  const [facePosition, setFacePosition] = useState<'top' | 'bottom'>('top');
  const [layoutPreset, setLayoutPreset] = useState<string>('split_50_50');
  const [captionStyle, setCaptionStyle] = useState<string>('viral_pop');
  const [trimStartSec, setTrimStartSec] = useState<number>(0);
  const [trimEndSec, setTrimEndSec] = useState<number>(30);
  const [pacingMode, setPacingMode] = useState<PacingModeId>('normal');
  const [playbackSpeed, setPlaybackSpeed] = useState<number>(1.0);
  const [words, setWords] = useState<Word[]>([]);
  const [origWords, setOrigWords] = useState<string[]>([]);

  const [creatorName, setCreatorName] = useState<string>('');
  const [frameTime, setFrameTime] = useState<number>(1.0);
  const [debouncedFrameTime, setDebouncedFrameTime] = useState<number>(1.0);

  const [saveState, setSaveState] = useState<SaveState>('saved');
  const [savingLayout, setSavingLayout] = useState(false);
  const [layoutSavedToast, setLayoutSavedToast] = useState<string | null>(null);
  const [fixedGlossaryIdx, setFixedGlossaryIdx] = useState<Record<number, boolean>>({});
  const [reexporting, setReexporting] = useState(false);
  const [deletingClip, setDeletingClip] = useState(false);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [cooldownActive, setCooldownActive] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isHydratingRef = useRef<boolean>(false);
  const justHydratedRef = useRef<boolean>(false);
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const settleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const frameTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const patchAbortRef = useRef<AbortController | null>(null);
  const pendingDraftRef = useRef<{ clipId: string; payload: Record<string, any>; dirty: boolean } | null>(null);
  const activeClipIdRef = useRef<string>(selectedClipId);
  activeClipIdRef.current = selectedClipId;

  const creatorList = Object.keys(creators);
  const validSummary = useMemo(
    () => clips.find((c) => c.id === selectedClipId) || null,
    [clips, selectedClipId]
  );

  // Sync clipStatus whenever clips list updates (e.g. after background re-export completes)
  useEffect(() => {
    if (!validSummary) return;
    setClipStatus(validSummary.status === 'exported' && validSummary.has_mp4 ? 'exported' : 'draft');
  }, [validSummary?.id, validSummary?.status, validSummary?.has_mp4]);

  const flushPendingDraftNow = useCallback(() => {
    if (settleTimerRef.current) {
      clearTimeout(settleTimerRef.current);
      settleTimerRef.current = null;
    }
    if (debounceTimerRef.current) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    const pending = pendingDraftRef.current;
    if (pending && pending.dirty && pending.clipId) {
      pendingDraftRef.current = { ...pending, dirty: false };
      patchClipDraft(pending.clipId, pending.payload).catch(() => {});
    }
  }, []);

  // Flush any unsettled draft edits when ClipEditorView unmounts (e.g. tab switch)
  useEffect(() => {
    return () => {
      flushPendingDraftNow();
    };
  }, [flushPendingDraftNow]);

  // Guard: never issue API requests when selectedClipId is missing or absent from loaded clips
  useEffect(() => {
    if (!clips.length) return;
    if (!selectedClipId || !validSummary) {
      onSelectClip(clips[0].id);
      return;
    }

    const controller = new AbortController();
    isHydratingRef.current = true;
    justHydratedRef.current = false;
    pendingDraftRef.current = null;
    setLoading(true);
    setErrorMsg(null);
    setSaveState('saved');

    getClip(selectedClipId, controller.signal)
      .then((detail) => {
        if (controller.signal.aborted) return;
        if (!detail.available || !detail.manifest) {
          isHydratingRef.current = false;
          return;
        }
        const m = detail.manifest;
        const dur = Number(m.durationSec || 30.0);
        justHydratedRef.current = true;
        setManifest(m);
        setClipStatus(detail.summary?.status || m.status || (detail.summary?.has_mp4 ? 'exported' : 'draft'));
        setGlossary(detail.glossary || {});
        setFacecamCrop(normCrop(m.facecamCrop, { x: 0.74, y: 0.02, w: 0.24, h: 0.28 }));
        setGameplayCrop(normCrop(m.gameplayCrop, { x: 0.08, y: 0.0, w: 0.56, h: 1.0 }));
        const lay = m.layoutPreset || m.styleConfig?.layout?.name || 'split_50_50';
        const normLay = lay === 'blurred_pillarbox' ? 'blurred' : lay;
        setLayoutPreset(normLay);
        setFaceSizePercent(
          Math.max(20, Math.min(60, m.faceSizePercent || (normLay === 'split_30_70' ? 30 : 50)))
        );
        setFacePosition(m.facePosition === 'bottom' ? 'bottom' : 'top');
        setCaptionStyle(normalizeCaptionStyleId(m.styleConfig?.name || m.styleConfig?.caption_style));
        setTrimStartSec(Number(m.trimStartSec ?? 0));
        setTrimEndSec(Number(m.trimEndSec ?? dur));
        setPacingMode((m.pacingMode as PacingModeId) || 'normal');
        setPlaybackSpeed(Number(m.playbackSpeed ?? 1.0));
        setFrameTime(1.0);
        setDebouncedFrameTime(1.0);

        const list = (m.words || []).map((w) => ({
          text: w.text || w.word || '',
          start: Number(w.start || 0),
          end: Number(w.end || 0),
          style: (w.style || 'normal') as Word['style'],
        }));
        setWords(list);
        setOrigWords(list.map((w) => w.text));
        setFixedGlossaryIdx({});

        const matchCreator = creatorList.find((c) =>
          selectedClipId.toLowerCase().includes(c.toLowerCase().split(' ')[0])
        );
        setCreatorName(matchCreator || creatorList[0] || '');
      })
      .catch((err: any) => {
        if (controller.signal.aborted || err?.name === 'AbortError') return;
        isHydratingRef.current = false;
        setErrorMsg(err?.message || 'Failed loading clip');
      })
      .finally(() => {
        if (controller.signal.aborted) return;
        setLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [selectedClipId, validSummary?.id]);

  // Debounced frame timestamp slider (avoids spamming /frame while scrubbing)
  useEffect(() => {
    if (frameTimerRef.current) clearTimeout(frameTimerRef.current);
    frameTimerRef.current = setTimeout(() => {
      setDebouncedFrameTime(frameTime);
    }, 300);
    return () => {
      if (frameTimerRef.current) clearTimeout(frameTimerRef.current);
    };
  }, [frameTime]);

  const flushDraftPatch = useCallback(
    async (cid: string, body: Record<string, any>) => {
      if (!cid) return;
      if (patchAbortRef.current) {
        patchAbortRef.current.abort();
      }
      const controller = new AbortController();
      patchAbortRef.current = controller;
      if (activeClipIdRef.current === cid) {
        setSaveState('saving');
      }
      try {
        const res = await patchClipDraft(cid, body, controller.signal);
        if (controller.signal.aborted) return;
        if (pendingDraftRef.current?.clipId === cid) {
          pendingDraftRef.current = { ...pendingDraftRef.current, dirty: false };
        }
        if (res.ok && res.manifest && activeClipIdRef.current === cid) {
          setSaveState('saved');
        }
      } catch (err: any) {
        if (err?.name !== 'AbortError' && activeClipIdRef.current === cid) {
          setSaveState('unsaved');
        }
      }
    },
    []
  );

  // 750ms Debounced & coalesced draft auto-save (Unsaved changes -> Waiting to settle -> Saved)
  useEffect(() => {
    if (justHydratedRef.current) {
      justHydratedRef.current = false;
      isHydratingRef.current = false;
      return;
    }
    if (isHydratingRef.current || !manifest || !validSummary) return;

    const payloadBody = {
      facecamCrop,
      gameplayCrop,
      faceSizePercent,
      facePosition,
      layoutPreset,
      captionStyle,
      trimStartSec,
      trimEndSec,
      pacingMode,
      playbackSpeed,
      words,
      applyGlossary: false,
    };
    pendingDraftRef.current = { clipId: validSummary.id, payload: payloadBody, dirty: true };
    setSaveState('unsaved');
    if (settleTimerRef.current) clearTimeout(settleTimerRef.current);
    if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);

    settleTimerRef.current = setTimeout(() => {
      setSaveState((cur) => (cur === 'unsaved' ? 'settling' : cur));
    }, 180);

    debounceTimerRef.current = setTimeout(() => {
      const pending = pendingDraftRef.current;
      if (pending && pending.clipId === validSummary.id && pending.dirty) {
        flushDraftPatch(pending.clipId, pending.payload);
      }
    }, 750);

    return () => {
      if (settleTimerRef.current) clearTimeout(settleTimerRef.current);
      if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
    };
  }, [
    facecamCrop,
    gameplayCrop,
    faceSizePercent,
    facePosition,
    layoutPreset,
    captionStyle,
    trimStartSec,
    trimEndSec,
    pacingMode,
    playbackSpeed,
    words,
    flushDraftPatch,
  ]);

  const activeReexportJob = activeJobs.find(
    (j) =>
      j.lane === 'reexport' &&
      (j.payload?.clip_id === selectedClipId || j.clip_id === selectedClipId)
  );
  const wasReexportingRef = useRef<boolean>(false);
  useEffect(() => {
    const isNow = Boolean(activeReexportJob);
    if (wasReexportingRef.current && !isNow && selectedClipId && !pendingDraftRef.current?.dirty) {
      getClip(selectedClipId)
        .then((detail) => {
          if (!detail.available || !detail.manifest || activeClipIdRef.current !== selectedClipId) return;
          const m = detail.manifest;
          justHydratedRef.current = true;
          isHydratingRef.current = true;
          setManifest(m);
          setClipStatus(detail.summary?.status || m.status || (detail.summary?.has_mp4 ? 'exported' : 'draft'));
          const list = (m.words || []).map((w) => ({
            text: w.text || w.word || '',
            start: Number(w.start || 0),
            end: Number(w.end || 0),
            style: (w.style || 'normal') as Word['style'],
          }));
          setWords(list);
          setOrigWords(list.map((w) => w.text));
        })
        .catch(() => {});
    }
    wasReexportingRef.current = isNow;
  }, [activeReexportJob, selectedClipId]);

  const handleWordEdit = (idx: number, nextText: string) => {
    setWords((prev) => prev.map((w, i) => (i === idx ? { ...w, text: nextText } : w)));
    setFixedGlossaryIdx((prev) => ({ ...prev, [idx]: false }));
  };

  const handleCycleWordStyle = (idx: number) => {
    const order: Word['style'][] = ['normal', 'scream', 'profanity'];
    setWords((prev) =>
      prev.map((w, i) => {
        if (i !== idx) return w;
        const next = order[(order.indexOf(w.style || 'normal') + 1) % order.length];
        return { ...w, style: next };
      })
    );
  };

  const handleAlwaysFix = async (idx: number) => {
    const wrong = (origWords[idx] || '').trim();
    const right = (words[idx]?.text || '').trim();
    if (!wrong || !right || wrong.toLowerCase() === right.toLowerCase()) return;
    try {
      const res = await addGlossaryEntry(wrong, right);
      setGlossary(res.glossary || {});
      setOrigWords((prev) => prev.map((v, i) => (i === idx ? right : v)));
      setFixedGlossaryIdx((prev) => ({ ...prev, [idx]: true }));
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed saving glossary entry');
    }
  };

  const handleSaveCreatorLayout = async () => {
    if (!creatorName.trim()) {
      setErrorMsg('Enter or select a creator name before saving layout.');
      return;
    }
    setSavingLayout(true);
    setErrorMsg(null);
    try {
      await saveCreatorLayout(creatorName.trim(), {
        facecam_crop: facecamCrop,
        gameplay_crop: gameplayCrop,
        faceSizePercent,
        facePosition,
        default_layout: layoutPreset,
      });
      setLayoutSavedToast(`Saved ${creatorName} layout to profiles/creators.json`);
      onCreatorsUpdated();
      setTimeout(() => setLayoutSavedToast(null), 3500);
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed saving creator layout');
    } finally {
      setSavingLayout(false);
    }
  };

  const handleReexport = async () => {
    if (!validSummary || reexporting || cooldownActive) return;
    if (settleTimerRef.current) clearTimeout(settleTimerRef.current);
    if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
    if (patchAbortRef.current) patchAbortRef.current.abort();
    pendingDraftRef.current = null;

    setReexporting(true);
    setCooldownActive(true);
    setErrorMsg(null);
    try {
      const res = await reexportClip(validSummary.id, {
        facecamCrop,
        gameplayCrop,
        faceSizePercent,
        facePosition,
        layoutPreset,
        captionStyle,
        trimStartSec,
        trimEndSec,
        pacingMode,
        playbackSpeed,
        words,
        applyGlossary: true,
        reviewSheet: true,
      });
      setSaveState('saved');
      onReexportQueued(res.job);
    } catch (err: any) {
      setErrorMsg(err?.message || 'Export failed to start');
    } finally {
      setReexporting(false);
      setTimeout(() => setCooldownActive(false), 1000);
    }
  };

  const handleDeleteCurrentClip = async () => {
    if (!validSummary || deletingClip) return;
    const targetId = validSummary.id;
    const prevManifest = manifest;
    // Cancel pending debounced autosave and clear active media state cleanly before deletion
    isHydratingRef.current = true;
    pendingDraftRef.current = null;
    if (debounceTimerRef.current) clearTimeout(debounceTimerRef.current);
    if (settleTimerRef.current) clearTimeout(settleTimerRef.current);
    if (patchAbortRef.current) patchAbortRef.current.abort();
    setConfirmDeleteOpen(false);
    setDeletingClip(true);
    setErrorMsg(null);
    setManifest(null);
    let deletedOk = false;
    try {
      const res = await bulkDeleteClips([targetId], true);
      if (res.skipped_active.includes(targetId)) {
        setManifest(prevManifest);
        setErrorMsg('Cannot delete this clip while a render/upload job is active.');
        return;
      }
      deletedOk = true;
      if (onClipDeleted) {
        onClipDeleted(targetId);
      }
    } catch (err: any) {
      setManifest(prevManifest);
      setErrorMsg(err?.message || 'Failed deleting clip');
    } finally {
      if (!deletedOk) {
        isHydratingRef.current = false;
      }
      setDeletingClip(false);
    }
  };

  // Compute live preview words BEFORE any early return (Rules of Hooks)
  const previewWords = useMemo(() => {
    return words
      .filter((w) => w.end >= trimStartSec && w.start <= trimEndSec)
      .map((w) => ({
        ...w,
        start: Math.max(0, (w.start - trimStartSec) / playbackSpeed),
        end: Math.max(0.05, (Math.min(trimEndSec, w.end) - trimStartSec) / playbackSpeed),
      }));
  }, [words, trimStartSec, trimEndSec, playbackSpeed]);

  if (clips.length === 0) {
    return (
      <div className="h-full flex items-center justify-center p-8 text-sm text-zinc-500">
        Create draft clips in Create Clips first to edit crops, pacing, and captions here.
      </div>
    );
  }

  const maxDur = Math.max(1, Number(manifest?.durationSec || validSummary?.duration || 30));
  const frameUrl = !deletingClip && validSummary ? getClipFrameUrl(validSummary.id, debouncedFrameTime) : null;
  const isDraft = clipStatus === 'draft' || !validSummary?.has_mp4;

  return (
    <div className="flex h-full min-h-0 overflow-hidden">
      {/* Left/Center Editor Controls */}
      <div className="flex-1 overflow-y-auto p-6 space-y-5">
        {/* Top Clip Selector, Status Pill, Debounce State & Primary Export CTA */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <select
              value={validSummary?.id || ''}
              onChange={(e) => {
                flushPendingDraftNow();
                onSelectClip(e.target.value);
              }}
              className="px-3 py-2 rounded-xl bg-dark-surface border border-white/15 text-sm font-semibold text-white max-w-xs"
            >
              {clips.map((c) => (
                <option key={c.id} value={c.id}>
                  [{c.status.toUpperCase()}] {c.title} ({c.id})
                </option>
              ))}
            </select>

            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase border flex items-center gap-1 ${
                isDraft
                  ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                  : 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
              }`}
            >
              {isDraft ? <FileEdit className="w-3 h-3" /> : <Check className="w-3 h-3" />}
              {isDraft ? 'Draft (Pre-Render)' : 'Exported'}
            </span>

            <span
              title={`Detected language: ${manifest?.detectedLanguage || validSummary?.detected_language || 'en'}`}
              className="px-2 py-0.5 rounded-full text-[10px] font-mono-numbers uppercase border bg-white/5 border-white/15 text-amber-200/90"
            >
              {(manifest?.captionRoute || validSummary?.caption_route) === 'hinglish'
                ? 'AUTO · HINGLISH'
                : (manifest?.captionRoute || validSummary?.caption_route) === 'native'
                ? `AUTO · ${(manifest?.detectedLanguage || validSummary?.detected_language || 'NATIVE').toUpperCase()}`
                : 'AUTO · EN'}
            </span>

            {/* Settle / Autosave Status Indicator */}
            <span className="text-[11px] font-mono px-2.5 py-0.5 rounded-full bg-white/5 border border-white/10 text-zinc-300 flex items-center gap-1.5">
              {saveState === 'saving' && <Loader2 className="w-3 h-3 animate-spin text-amber-400" />}
              {saveState === 'unsaved' && <span className="w-2 h-2 rounded-full bg-amber-400" />}
              {saveState === 'settling' && <span className="w-2 h-2 rounded-full bg-sky-400 animate-pulse" />}
              {saveState === 'saved' && <span className="w-2 h-2 rounded-full bg-emerald-400" />}
              {saveState === 'unsaved'
                ? 'Unsaved changes...'
                : saveState === 'settling'
                ? 'Waiting to settle...'
                : saveState === 'saving'
                ? 'Saving draft...'
                : 'Saved'}
            </span>

            {loading && <Loader2 className="w-4 h-4 animate-spin text-amber-400" />}
          </div>

          <div className="flex items-center gap-2">
            {validSummary && !confirmDeleteOpen && (
              <button
                type="button"
                onClick={() => setConfirmDeleteOpen(true)}
                disabled={deletingClip}
                className="inline-flex items-center gap-1.5 px-3 py-2.5 rounded-xl bg-red-500/15 hover:bg-red-500/25 border border-red-500/40 text-red-200 font-semibold text-xs transition disabled:opacity-50"
              >
                <Trash2 className="w-3.5 h-3.5" />
                Delete Clip
              </button>
            )}
            {validSummary && confirmDeleteOpen && (
              <div className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl bg-red-950/80 border border-red-500/50 text-xs">
                <span className="text-red-200 font-semibold">Delete all files?</span>
                <button
                  type="button"
                  onClick={handleDeleteCurrentClip}
                  className="px-2 py-1 rounded-lg bg-red-500 hover:bg-red-400 text-white font-bold"
                >
                  Yes
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDeleteOpen(false)}
                  className="px-2 py-1 rounded-lg bg-white/10 hover:bg-white/20 text-zinc-200"
                >
                  No
                </button>
              </div>
            )}
            {!isDraft && validSummary && onSendToPublish && (
              <button
                type="button"
                onClick={() => onSendToPublish(validSummary.id)}
                className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-xl bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-500/40 text-emerald-200 font-semibold text-xs transition"
              >
                <Send className="w-3.5 h-3.5" />
                Send to Publish
              </button>
            )}
            <button
              type="button"
              onClick={handleReexport}
              disabled={reexporting || cooldownActive || !manifest}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-black font-bold text-sm shadow-lg shadow-amber-500/20 transition"
            >
              {reexporting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Rocket className="w-4 h-4" />}
              <span>{isDraft ? 'Export Final MP4' : 'Re-export Clip'}</span>
            </button>
          </div>
        </div>

        {/* Audio QA Warning Banner */}
        {(() => {
          const activeQa = manifest?.audioQa || validSummary?.audio_qa;
          if (!activeQa || activeQa.status !== 'WARN') return null;
          return (
            <div className="p-3 rounded-xl bg-amber-500/15 border border-amber-500/45 text-xs text-amber-200 space-y-1">
              <div className="font-semibold flex items-center justify-between gap-2">
                <span>Audio QC Warning ({activeQa.integrated_lufs?.toFixed?.(1) ?? 'N/A'} LUFS • Peak {activeQa.true_peak_dbtp?.toFixed?.(1) ?? 'N/A'} dBTP)</span>
                <span className="px-1.5 py-0.5 rounded bg-amber-500/25 text-[10px] font-mono uppercase">WARN</span>
              </div>
              {Array.isArray(activeQa.warnings) && activeQa.warnings.length > 0 && (
                <div className="text-[11px] text-amber-100/90">{activeQa.warnings.join(' · ')}</div>
              )}
            </div>
          );
        })()}

        {/* Live Re-export Progress Banner */}
        {activeReexportJob && (
          <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/35 text-xs space-y-1.5">
            <div className="flex items-center justify-between text-amber-200 font-semibold">
              <span>
                {isDraft ? 'Exporting Draft → MP4' : 'Remotion Fast Re-Export'}:{' '}
                {activeReexportJob.status.toUpperCase()} ({activeReexportJob.stage})
              </span>
              <span className="font-mono">{Math.round((activeReexportJob.progress || 0) * 100)}%</span>
            </div>
            <div className="h-1.5 rounded-full bg-black/50 overflow-hidden">
              <div
                className="h-full bg-amber-400 transition-all"
                style={{ width: `${Math.max(4, Math.round((activeReexportJob.progress || 0) * 100))}%` }}
              />
            </div>
            <div className="text-[11px] font-mono text-zinc-300 truncate">{activeReexportJob.last_log}</div>
          </div>
        )}

        {errorMsg && (
          <div className="p-3 rounded-xl bg-red-500/15 border border-red-500/40 text-xs text-red-200">
            {errorMsg}
          </div>
        )}
        {layoutSavedToast && (
          <div className="p-3 rounded-xl bg-emerald-500/15 border border-emerald-500/40 text-xs text-emerald-200 flex items-center gap-2">
            <Check className="w-4 h-4" />
            {layoutSavedToast}
          </div>
        )}

        {/* Interactive 2-Box Drag Cropper + Face Size Slider + Save Creator Layout */}
        <div className="p-4 rounded-2xl bg-dark-surface border border-white/10 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold text-white">2-Box Framing Cropper (Facecam + Gameplay)</h2>
              <p className="text-[11px] text-zinc-400">
                100% client-side while dragging • Changes auto-save after 750ms settle pause.
              </p>
            </div>
            {validSummary && (
              <div className="flex items-center gap-2 text-[11px] text-zinc-400">
                <span>Frame @</span>
                <input
                  type="range"
                  min={0.5}
                  max={Math.max(1, Math.floor((maxDur - 0.1) * 2) / 2)}
                  step={0.5}
                  value={Math.min(frameTime, Math.max(1, Math.floor((maxDur - 0.1) * 2) / 2))}
                  onChange={(e) => setFrameTime(Number(e.target.value))}
                  className="w-24 accent-amber-500"
                />
                <span className="font-mono text-zinc-200">{frameTime.toFixed(1)}s</span>
              </div>
            )}
          </div>

          <CropEditorCanvas
            frameUrl={frameUrl}
            facecamCrop={facecamCrop}
            gameplayCrop={gameplayCrop}
            onChangeFacecam={setFacecamCrop}
            onChangeGameplay={setGameplayCrop}
          />

          {/* Face Size % Slider + Layout / Creator Save Row */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3 pt-2 border-t border-white/10">
            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-zinc-200">Face size</span>
                <span className="font-mono text-amber-300 font-bold">{faceSizePercent}%</span>
              </div>
              <input
                type="range"
                min={20}
                max={60}
                step={1}
                value={faceSizePercent}
                onChange={(e) => setFaceSizePercent(Number(e.target.value))}
                className="w-full accent-amber-500 cursor-pointer"
              />
              <div className="flex items-center justify-between text-[10px] text-zinc-500">
                <span>20% compact</span>
                <button
                  type="button"
                  onClick={() => setFacePosition((p) => (p === 'top' ? 'bottom' : 'top'))}
                  className="text-zinc-300 hover:text-amber-300 underline"
                >
                  Position: {facePosition}
                </button>
                <span>60% tall</span>
              </div>
            </div>

            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-1.5">
              <div className="text-xs font-semibold text-zinc-200">Layout & Caption Preset</div>
              <div className="grid grid-cols-2 gap-1.5">
                <select
                  value={layoutPreset}
                  onChange={(e) => {
                    const v = e.target.value;
                    setLayoutPreset(v);
                    if (v === 'split_50_50') setFaceSizePercent(50);
                    else if (v === 'split_30_70') setFaceSizePercent(30);
                  }}
                  className="px-2 py-1.5 rounded-lg bg-black/50 border border-white/10 text-xs text-white"
                >
                  {LAYOUT_SPECS.map((l) => (
                    <option key={l.id} value={l.id}>
                      {l.label}
                    </option>
                  ))}
                </select>
                <select
                  value={captionStyle}
                  onChange={(e) => setCaptionStyle(e.target.value)}
                  className="px-2 py-1.5 rounded-lg bg-black/50 border border-white/10 text-xs text-white"
                >
                  {CAPTION_STYLES.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-1.5">
              <div className="text-xs font-semibold text-zinc-200">Save Creator Default Crop</div>
              <div className="flex gap-1.5">
                <input
                  list="editor-creators"
                  value={creatorName}
                  onChange={(e) => setCreatorName(e.target.value)}
                  placeholder="Creator name"
                  className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg bg-black/50 border border-white/10 text-xs text-white"
                />
                <datalist id="editor-creators">
                  {creatorList.map((n) => (
                    <option key={n} value={n} />
                  ))}
                </datalist>
                <button
                  type="button"
                  onClick={handleSaveCreatorLayout}
                  disabled={savingLayout}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 border border-cyan-500/40 text-xs font-semibold text-cyan-200 shrink-0"
                >
                  {savingLayout ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                  Save layout
                </button>
              </div>
            </div>
          </div>
        </div>

        {/* Pacing & Trim Controls */}
        <div className="p-4 rounded-2xl bg-dark-surface border border-white/10 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-bold text-white">
              <Clock className="w-4 h-4 text-amber-400" />
              <span>Pacing & Trim Controls</span>
            </div>
            <span className="text-xs font-mono text-zinc-300">
              Active length:{' '}
              <span className="text-amber-300 font-semibold">
                {((Math.max(0.5, trimEndSec - trimStartSec)) / playbackSpeed).toFixed(1)}s
              </span>
            </span>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3 text-xs">
            {/* Trim In / Out Sliders */}
            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-2">
              <div className="flex items-center justify-between font-semibold text-zinc-200">
                <span className="flex items-center gap-1.5">
                  <Scissors className="w-3.5 h-3.5 text-amber-400" />
                  In / Out Trim
                </span>
                <span className="font-mono text-amber-300">
                  {trimStartSec.toFixed(1)}s – {trimEndSec.toFixed(1)}s
                </span>
              </div>
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <span className="w-8 text-[10px] text-zinc-400">In</span>
                  <input
                    type="range"
                    min={0}
                    max={Math.max(0, trimEndSec - 1.0)}
                    step={0.1}
                    value={trimStartSec}
                    onChange={(e) => setTrimStartSec(Math.min(Number(e.target.value), trimEndSec - 1.0))}
                    className="flex-1 accent-amber-500"
                  />
                </div>
                <div className="flex items-center gap-2">
                  <span className="w-8 text-[10px] text-zinc-400">Out</span>
                  <input
                    type="range"
                    min={Math.min(maxDur, trimStartSec + 1.0)}
                    max={maxDur}
                    step={0.1}
                    value={trimEndSec}
                    onChange={(e) => setTrimEndSec(Math.max(Number(e.target.value), trimStartSec + 1.0))}
                    className="flex-1 accent-amber-500"
                  />
                </div>
              </div>
            </div>

            {/* Pacing Preset */}
            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-2">
              <div className="font-semibold text-zinc-200">Dead-Air Pacing Preset</div>
              <div className="grid grid-cols-1 gap-1.5">
                {PACING_OPTIONS.map((opt) => {
                  const active = pacingMode === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => setPacingMode(opt.id)}
                      className={`px-2.5 py-1.5 rounded-lg border text-left flex items-center justify-between transition ${
                        active
                          ? 'bg-amber-500/20 border-amber-500 text-amber-200 font-semibold'
                          : 'bg-black/40 border-white/10 text-zinc-300 hover:border-white/25'
                      }`}
                    >
                      <span>{opt.label}</span>
                      <span className="text-[10px] opacity-75">{opt.desc}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Speed Selector */}
            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-2">
              <div className="font-semibold text-zinc-200 flex items-center gap-1.5">
                <Gauge className="w-3.5 h-3.5 text-amber-400" />
                Playback Speed
              </div>
              <div className="flex flex-wrap gap-1.5">
                {SPEED_OPTIONS.map((spd) => {
                  const active = Math.abs(playbackSpeed - spd) < 0.01;
                  return (
                    <button
                      key={spd}
                      type="button"
                      onClick={() => setPlaybackSpeed(spd)}
                      className={`px-3 py-1.5 rounded-lg font-mono text-xs border transition ${
                        active
                          ? 'bg-amber-500 text-black font-bold border-amber-400'
                          : 'bg-black/40 text-zinc-300 border-white/10 hover:border-white/25'
                      }`}
                    >
                      {spd}x
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        </div>

        {/* Word-Level Hinglish Transcript Editor + Always Fix Glossary */}
        <div className="p-4 rounded-2xl bg-dark-surface border border-white/10 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold text-white">Word-Level Hinglish Transcript Editor</h2>
              <p className="text-[11px] text-zinc-400">
                Edit any word below (timestamps stay locked). Edited words offer 1-click{' '}
                <span className="text-amber-300 font-semibold">Always fix</span> to save permanently to glossary.
              </p>
            </div>
            <span className="text-[11px] font-mono px-2.5 py-1 rounded-full bg-white/5 border border-white/10 text-zinc-300">
              {Object.keys(glossary).length} glossary rules active
            </span>
          </div>

          <div className="max-h-72 overflow-y-auto grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2 pr-1">
            {words.map((w, idx) => {
              const orig = origWords[idx] ?? w.text;
              const isChanged =
                orig.trim().length > 0 &&
                w.text.trim().length > 0 &&
                orig.trim().toLowerCase() !== w.text.trim().toLowerCase();
              const isSaved = fixedGlossaryIdx[idx];

              return (
                <div
                  key={`${idx}-${w.start}`}
                  className={`p-2 rounded-xl border flex items-center gap-1.5 ${
                    isChanged
                      ? 'bg-amber-500/10 border-amber-500/40'
                      : 'bg-dark-control border-white/10'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => handleCycleWordStyle(idx)}
                    title={`Click to cycle style (current: ${w.style || 'normal'})`}
                    className={`w-2 h-6 rounded-full shrink-0 ${
                      w.style === 'profanity'
                        ? 'bg-red-500'
                        : w.style === 'scream'
                        ? 'bg-amber-400'
                        : 'bg-zinc-600'
                    }`}
                  />
                  <div className="flex-1 min-w-0">
                    <input
                      type="text"
                      value={w.text}
                      onChange={(e) => handleWordEdit(idx, e.target.value)}
                      className="w-full bg-transparent text-xs font-semibold text-white focus:outline-none"
                    />
                    <div className="text-[10px] font-mono text-zinc-500">
                      {w.start.toFixed(2)}s – {w.end.toFixed(2)}s
                    </div>
                  </div>
                  {isChanged && (
                    <button
                      type="button"
                      onClick={() => handleAlwaysFix(idx)}
                      className="px-2 py-1 rounded-lg bg-amber-500 hover:bg-amber-400 text-black text-[10px] font-bold shrink-0"
                    >
                      Always fix
                    </button>
                  )}
                  {isSaved && !isChanged && (
                    <span title="Saved to permanent glossary" className="text-emerald-400 shrink-0 px-1">
                      <BookmarkCheck className="w-3.5 h-3.5" />
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Right Rail Instant Canvas Preview synced live with 2-box crops & words */}
      <aside className="w-[320px] shrink-0 border-l border-white/10 bg-[#0B0B0E] overflow-y-auto p-4 space-y-4">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
          <Sparkles className="w-3.5 h-3.5 text-amber-400" />
          <span>Live Geometry Preview (60fps)</span>
        </div>

        <CanvasPreview
          captionStyle={captionStyle}
          layoutPreset={layoutPreset}
          faceSizePercent={faceSizePercent}
          facePosition={facePosition}
          facecamCrop={facecamCrop}
          gameplayCrop={gameplayCrop}
          words={previewWords}
          mode={manifest?.mode || 'stream_clip'}
          hookText={manifest?.hookCard?.enabled ? manifest.hookCard.text : ''}
          gameBadge={manifest?.gameBadge || validSummary?.game_badge || 'GTA 6'}
          sourceFrameUrl={frameUrl}
          showSafeZones={showSafeZones}
          onToggleSafeZones={onToggleSafeZones}
          compact
        />
      </aside>
    </div>
  );
};
