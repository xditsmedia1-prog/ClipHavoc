import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BookmarkCheck,
  Check,
  Clock,
  FileEdit,
  Gauge,
  Loader2,
  Play,
  Redo2,
  Rocket,
  Save,
  Scissors,
  Send,
  Sparkles,
  Trash2,
  Undo2,
} from 'lucide-react';
import {
  addGlossaryEntry,
  bulkDeleteClips,
  getClip,
  getClipFilmstrip,
  getClipFrameUrl,
  getClipSourceUrl,
  patchClipDraft,
  rateClip,
  reexportClip,
  saveCreatorLayout,
} from '../api';
import { CAPTION_STYLES, LAYOUT_SPECS, normalizeCaptionStyleId } from '../presets';
import {
  ClipManifest,
  ClipSegment,
  ClipSummary,
  CreatorProfile,
  CropBox,
  FilmstripFrame,
  JobRecord,
  PacingModeId,
  Word,
} from '../types';
import { CanvasPreview } from './CanvasPreview';
import { CropEditorCanvas } from './CropEditorCanvas';
import { FilmstripTimeline } from './FilmstripTimeline';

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

const MAX_UNDO_STEPS = 50;

interface EditorSnapshot {
  facecamCrop: CropBox;
  gameplayCrop: CropBox;
  faceSizePercent: number;
  facePosition: 'top' | 'bottom';
  layoutPreset: string;
  captionStyle: string;
  trimStartSec: number;
  trimEndSec: number;
  segments: ClipSegment[];
  pacingMode: PacingModeId;
  playbackSpeed: number;
  words: Word[];
}

const cloneSnapshot = (s: EditorSnapshot): EditorSnapshot => ({
  facecamCrop: { ...s.facecamCrop },
  gameplayCrop: { ...s.gameplayCrop },
  faceSizePercent: s.faceSizePercent,
  facePosition: s.facePosition,
  layoutPreset: s.layoutPreset,
  captionStyle: s.captionStyle,
  trimStartSec: s.trimStartSec,
  trimEndSec: s.trimEndSec,
  segments: s.segments.map((seg) => ({ ...seg })),
  pacingMode: s.pacingMode,
  playbackSpeed: s.playbackSpeed,
  words: s.words.map((w) => ({ ...w })),
});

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
  const [segments, setSegments] = useState<ClipSegment[]>([]);
  const [selectedSegmentId, setSelectedSegmentId] = useState<string | null>(null);
  const [pacingMode, setPacingMode] = useState<PacingModeId>('normal');
  const [playbackSpeed, setPlaybackSpeed] = useState<number>(1.0);
  const [words, setWords] = useState<Word[]>([]);
  const [origWords, setOrigWords] = useState<string[]>([]);

  const [sourceDurationSec, setSourceDurationSec] = useState<number>(30);
  const [padBeforeSec, setPadBeforeSec] = useState<number>(0);
  const [padAfterSec, setPadAfterSec] = useState<number>(0);
  const [filmstripFrames, setFilmstripFrames] = useState<FilmstripFrame[]>([]);
  const [filmstripLoading, setFilmstripLoading] = useState<boolean>(false);
  const [playheadTime, setPlayheadTime] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);

  const [undoStack, setUndoStack] = useState<EditorSnapshot[]>([]);
  const [redoStack, setRedoStack] = useState<EditorSnapshot[]>([]);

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
  const justHydratedSaveRef = useRef<boolean>(false);
  const justHydratedHistRef = useRef<boolean>(false);
  const isApplyingHistoryRef = useRef<boolean>(false);
  const lastCommittedSnapRef = useRef<EditorSnapshot | null>(null);
  const pendingPrevSnapRef = useRef<EditorSnapshot | null>(null);
  const historyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const segSeqRef = useRef<number>(1);

  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const settleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const frameTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const patchAbortRef = useRef<AbortController | null>(null);
  const pendingDraftRef = useRef<{ clipId: string; payload: Record<string, any>; dirty: boolean } | null>(null);
  const activeClipIdRef = useRef<string>(selectedClipId);
  activeClipIdRef.current = selectedClipId;

  const currentSnapshot = useMemo<EditorSnapshot>(
    () => ({
      facecamCrop,
      gameplayCrop,
      faceSizePercent,
      facePosition,
      layoutPreset,
      captionStyle,
      trimStartSec,
      trimEndSec,
      segments,
      pacingMode,
      playbackSpeed,
      words,
    }),
    [
      facecamCrop,
      gameplayCrop,
      faceSizePercent,
      facePosition,
      layoutPreset,
      captionStyle,
      trimStartSec,
      trimEndSec,
      segments,
      pacingMode,
      playbackSpeed,
      words,
    ]
  );

  const applySnapshot = useCallback((snap: EditorSnapshot) => {
    const c = cloneSnapshot(snap);
    isApplyingHistoryRef.current = true;
    lastCommittedSnapRef.current = cloneSnapshot(c);
    pendingPrevSnapRef.current = null;
    setFacecamCrop(c.facecamCrop);
    setGameplayCrop(c.gameplayCrop);
    setFaceSizePercent(c.faceSizePercent);
    setFacePosition(c.facePosition);
    setLayoutPreset(c.layoutPreset);
    setCaptionStyle(c.captionStyle);
    setTrimStartSec(c.trimStartSec);
    setTrimEndSec(c.trimEndSec);
    setSegments(c.segments);
    setSelectedSegmentId((prev) =>
      prev && c.segments.some((s) => s.id === prev) ? prev : c.segments[0]?.id ?? null
    );
    setPacingMode(c.pacingMode);
    setPlaybackSpeed(c.playbackSpeed);
    setWords(c.words);
  }, []);

  const handleUndo = useCallback(() => {
    let baseUndo = undoStack;
    if (pendingPrevSnapRef.current !== null) {
      if (historyTimerRef.current) {
        clearTimeout(historyTimerRef.current);
        historyTimerRef.current = null;
      }
      baseUndo = [...undoStack, cloneSnapshot(pendingPrevSnapRef.current)].slice(-MAX_UNDO_STEPS);
      lastCommittedSnapRef.current = cloneSnapshot(currentSnapshot);
      pendingPrevSnapRef.current = null;
    }
    if (baseUndo.length === 0) return;
    const target = baseUndo[baseUndo.length - 1];
    const nextUndo = baseUndo.slice(0, -1);
    const curClone = cloneSnapshot(currentSnapshot);
    setUndoStack(nextUndo);
    setRedoStack((prev) => [...prev, curClone].slice(-MAX_UNDO_STEPS));
    applySnapshot(target);
  }, [undoStack, currentSnapshot, applySnapshot]);

  const handleRedo = useCallback(() => {
    if (redoStack.length === 0) return;
    if (historyTimerRef.current) {
      clearTimeout(historyTimerRef.current);
      historyTimerRef.current = null;
    }
    pendingPrevSnapRef.current = null;
    const target = redoStack[redoStack.length - 1];
    const curClone = cloneSnapshot(currentSnapshot);
    setRedoStack((prev) => prev.slice(0, -1));
    setUndoStack((prev) => [...prev, curClone].slice(-MAX_UNDO_STEPS));
    applySnapshot(target);
  }, [redoStack, currentSnapshot, applySnapshot]);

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
    justHydratedSaveRef.current = false;
    justHydratedHistRef.current = false;
    isApplyingHistoryRef.current = false;
    pendingPrevSnapRef.current = null;
    if (historyTimerRef.current) {
      clearTimeout(historyTimerRef.current);
      historyTimerRef.current = null;
    }
    pendingDraftRef.current = null;
    setLoading(true);
    setFilmstripLoading(true);
    setFilmstripFrames([]);
    setIsPlaying(false);
    setUndoStack([]);
    setRedoStack([]);
    setErrorMsg(null);
    setSaveState('saved');

    getClipFilmstrip(selectedClipId, 10, controller.signal)
      .then((fs) => {
        if (controller.signal.aborted) return;
        setFilmstripFrames(fs.frames || []);
        if (fs.durationSec > 0) {
          setSourceDurationSec(fs.durationSec);
        }
      })
      .catch(() => {})
      .finally(() => {
        if (!controller.signal.aborted) setFilmstripLoading(false);
      });

    getClip(selectedClipId, controller.signal)
      .then((detail) => {
        if (controller.signal.aborted) return;
        if (!detail.available || !detail.manifest) {
          isHydratingRef.current = false;
          return;
        }
        const m = detail.manifest;
        const dur = Number(m.durationSec || 30.0);
        const srcDur = Math.max(1, Number(m.sourceDurationSec || dur || 30.0));
        const padB = Math.max(0, Number(m.padBeforeSec ?? 0));
        const padA = Math.max(0, Number(m.padAfterSec ?? 0));
        const tIn = Math.max(0, Math.min(srcDur - 0.5, Number(m.trimStartSec ?? padB)));
        const tOut = Math.max(tIn + 0.5, Math.min(srcDur, Number(m.trimEndSec ?? srcDur)));
        const segs: ClipSegment[] = Array.isArray(m.segments)
          ? m.segments
              .map((s, i) => ({
                id: String(s.id || `seg_${i + 1}`),
                start: Number(s.start || 0),
                end: Number(s.end || 0),
              }))
              .filter((s) => s.end > s.start + 0.05)
          : [];

        const initFc = normCrop(m.facecamCrop, { x: 0.74, y: 0.02, w: 0.24, h: 0.28 });
        const initGp = normCrop(m.gameplayCrop, { x: 0.08, y: 0.0, w: 0.56, h: 1.0 });
        const lay = m.layoutPreset || m.styleConfig?.layout?.name || 'split_50_50';
        const normLay = lay === 'blurred_pillarbox' ? 'blurred' : lay;
        const initFacePct = Math.max(20, Math.min(60, m.faceSizePercent || (normLay === 'split_30_70' ? 30 : 50)));
        const initFacePos: 'top' | 'bottom' = m.facePosition === 'bottom' ? 'bottom' : 'top';
        const initCapStyle = normalizeCaptionStyleId(m.styleConfig?.name || m.styleConfig?.caption_style);
        const initPacing = (m.pacingMode as PacingModeId) || 'normal';
        const initSpeed = Number(m.playbackSpeed ?? 1.0);
        const list = (m.words || []).map((w) => ({
          text: w.text || w.word || '',
          start: Number(w.start || 0),
          end: Number(w.end || 0),
          style: (w.style || 'normal') as Word['style'],
        }));

        const initSnap: EditorSnapshot = {
          facecamCrop: initFc,
          gameplayCrop: initGp,
          faceSizePercent: initFacePct,
          facePosition: initFacePos,
          layoutPreset: normLay,
          captionStyle: initCapStyle,
          trimStartSec: tIn,
          trimEndSec: tOut,
          segments: segs,
          pacingMode: initPacing,
          playbackSpeed: initSpeed,
          words: list,
        };
        lastCommittedSnapRef.current = cloneSnapshot(initSnap);
        justHydratedSaveRef.current = true;
        justHydratedHistRef.current = true;

        setManifest(m);
        setClipStatus(detail.summary?.status || m.status || (detail.summary?.has_mp4 ? 'exported' : 'draft'));
        setGlossary(detail.glossary || {});
        setFacecamCrop(initFc);
        setGameplayCrop(initGp);
        setLayoutPreset(normLay);
        setFaceSizePercent(initFacePct);
        setFacePosition(initFacePos);
        setCaptionStyle(initCapStyle);
        setSourceDurationSec((prev) => Math.max(prev, srcDur));
        setPadBeforeSec(padB);
        setPadAfterSec(padA);
        setTrimStartSec(tIn);
        setTrimEndSec(tOut);
        setSegments(segs);
        setSelectedSegmentId(segs[0]?.id ?? null);
        setPlayheadTime(segs[0]?.start ?? tIn);
        setPacingMode(initPacing);
        setPlaybackSpeed(initSpeed);
        setFrameTime(Math.min(srcDur, padB + 1.0));
        setDebouncedFrameTime(Math.min(srcDur, padB + 1.0));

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
      if (historyTimerRef.current) {
        clearTimeout(historyTimerRef.current);
        historyTimerRef.current = null;
      }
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

  // 50-step Undo/Redo history recorder (coalesces rapid pointer drags cleanly)
  useEffect(() => {
    if (justHydratedHistRef.current) {
      justHydratedHistRef.current = false;
      lastCommittedSnapRef.current = cloneSnapshot(currentSnapshot);
      pendingPrevSnapRef.current = null;
      return;
    }
    if (isApplyingHistoryRef.current) {
      isApplyingHistoryRef.current = false;
      lastCommittedSnapRef.current = cloneSnapshot(currentSnapshot);
      pendingPrevSnapRef.current = null;
      return;
    }
    if (isHydratingRef.current || !manifest || !validSummary) return;

    if (pendingPrevSnapRef.current === null && lastCommittedSnapRef.current) {
      if (JSON.stringify(lastCommittedSnapRef.current) === JSON.stringify(currentSnapshot)) {
        return;
      }
      pendingPrevSnapRef.current = cloneSnapshot(lastCommittedSnapRef.current);
    }

    if (historyTimerRef.current) clearTimeout(historyTimerRef.current);
    historyTimerRef.current = setTimeout(() => {
      const prevSnap = pendingPrevSnapRef.current;
      pendingPrevSnapRef.current = null;
      if (!prevSnap) return;
      if (JSON.stringify(prevSnap) === JSON.stringify(currentSnapshot)) return;
      lastCommittedSnapRef.current = cloneSnapshot(currentSnapshot);
      setUndoStack((prev) => [...prev, prevSnap].slice(-MAX_UNDO_STEPS));
      setRedoStack([]);
    }, 220);

    return () => {
      if (historyTimerRef.current) clearTimeout(historyTimerRef.current);
    };
  }, [currentSnapshot, manifest, validSummary]);

  // 750ms Debounced & coalesced draft auto-save (Unsaved changes -> Waiting to settle -> Saved)
  useEffect(() => {
    if (justHydratedSaveRef.current) {
      justHydratedSaveRef.current = false;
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
      segments,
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
    segments,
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
          justHydratedSaveRef.current = true;
          justHydratedHistRef.current = true;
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

  const maxSrcDur = Math.max(
    1,
    Number(sourceDurationSec || manifest?.sourceDurationSec || manifest?.durationSec || validSummary?.duration || 30)
  );

  const nextSegId = useCallback(() => {
    segSeqRef.current += 1;
    return `seg_${Date.now()}_${segSeqRef.current}`;
  }, []);

  const handleChangeTrim = useCallback(
    (nextIn: number, nextOut: number) => {
      const clampedIn = Number(Math.max(0, Math.min(nextIn, maxSrcDur - 0.5)).toFixed(2));
      const clampedOut = Number(Math.max(clampedIn + 0.5, Math.min(nextOut, maxSrcDur)).toFixed(2));
      setTrimStartSec(clampedIn);
      setTrimEndSec(clampedOut);
    },
    [maxSrcDur]
  );

  const handleUpdateSegment = useCallback(
    (id: string, start: number, end: number) => {
      setSegments((prev) =>
        prev.map((s) =>
          s.id === id
            ? {
                ...s,
                start: Number(Math.max(0, Math.min(start, end - 0.3)).toFixed(2)),
                end: Number(Math.min(maxSrcDur, Math.max(end, start + 0.3)).toFixed(2)),
              }
            : s
        )
      );
    },
    [maxSrcDur]
  );

  const handleSplitAtPlayhead = useCallback(() => {
    const t = Number(playheadTime.toFixed(2));
    if (segments.length === 0) {
      if (t < trimStartSec + 0.25 || t > trimEndSec - 0.25) return;
      const id1 = nextSegId();
      const id2 = nextSegId();
      setSegments([
        { id: id1, start: Number(trimStartSec.toFixed(2)), end: t },
        { id: id2, start: t, end: Number(trimEndSec.toFixed(2)) },
      ]);
      setSelectedSegmentId(id2);
      return;
    }

    let targetIdx = segments.findIndex(
      (s) => s.id === selectedSegmentId && t >= s.start + 0.25 && t <= s.end - 0.25
    );
    if (targetIdx < 0) {
      targetIdx = segments.findIndex((s) => t >= s.start + 0.25 && t <= s.end - 0.25);
    }
    if (targetIdx < 0) return;

    const target = segments[targetIdx];
    const rightId = nextSegId();
    const leftSeg: ClipSegment = { ...target, end: t };
    const rightSeg: ClipSegment = { id: rightId, start: t, end: target.end };
    setSegments((prev) => [
      ...prev.slice(0, targetIdx),
      leftSeg,
      rightSeg,
      ...prev.slice(targetIdx + 1),
    ]);
    setSelectedSegmentId(rightId);
  }, [playheadTime, segments, selectedSegmentId, trimStartSec, trimEndSec, nextSegId]);

  const handleRemoveSegment = useCallback(() => {
    if (segments.length <= 1) return;
    const idx = Math.max(0, segments.findIndex((s) => s.id === selectedSegmentId));
    const next = segments.filter((_, i) => i !== idx);
    setSegments(next);
    const nextSel = next[Math.min(idx, next.length - 1)]?.id ?? null;
    setSelectedSegmentId(nextSel);
  }, [segments, selectedSegmentId]);

  const handleDuplicateSegment = useCallback(() => {
    if (segments.length === 0) {
      const id1 = nextSegId();
      const id2 = nextSegId();
      setSegments([
        { id: id1, start: Number(trimStartSec.toFixed(2)), end: Number(trimEndSec.toFixed(2)) },
        { id: id2, start: Number(trimStartSec.toFixed(2)), end: Number(trimEndSec.toFixed(2)) },
      ]);
      setSelectedSegmentId(id2);
      return;
    }
    const idx = Math.max(0, segments.findIndex((s) => s.id === selectedSegmentId));
    const target = segments[idx];
    const copyId = nextSegId();
    const copySeg: ClipSegment = { id: copyId, start: target.start, end: target.end };
    setSegments((prev) => [...prev.slice(0, idx + 1), copySeg, ...prev.slice(idx + 1)]);
    setSelectedSegmentId(copyId);
  }, [segments, selectedSegmentId, trimStartSec, trimEndSec, nextSegId]);

  const handleMoveSegment = useCallback(
    (dir: -1 | 1) => {
      if (segments.length < 2) return;
      const idx = Math.max(0, segments.findIndex((s) => s.id === selectedSegmentId));
      const targetIdx = idx + dir;
      if (targetIdx < 0 || targetIdx >= segments.length) return;
      setSegments((prev) => {
        const copy = [...prev];
        const tmp = copy[idx];
        copy[idx] = copy[targetIdx];
        copy[targetIdx] = tmp;
        return copy;
      });
    },
    [segments, selectedSegmentId]
  );

  const handleResetTimeline = useCallback(() => {
    const defIn = Math.max(0, Math.min(maxSrcDur - 0.5, padBeforeSec));
    const defOut =
      padAfterSec > 0
        ? Math.max(defIn + 0.5, Math.min(maxSrcDur, maxSrcDur - padAfterSec))
        : maxSrcDur;
    setSegments([]);
    setSelectedSegmentId(null);
    setTrimStartSec(Number(defIn.toFixed(2)));
    setTrimEndSec(Number(defOut.toFixed(2)));
    setPlayheadTime(Number(defIn.toFixed(2)));
  }, [maxSrcDur, padBeforeSec, padAfterSec]);

  const setInAtPlayhead = useCallback(() => {
    const t = Number(Math.max(0, Math.min(playheadTime, maxSrcDur)).toFixed(2));
    if (segments.length > 0) {
      const idx = Math.max(0, segments.findIndex((s) => s.id === selectedSegmentId));
      const seg = segments[idx];
      if (!seg) return;
      const nextS = Math.min(t, seg.end - 0.3);
      handleUpdateSegment(seg.id, nextS, seg.end);
    } else {
      handleChangeTrim(Math.min(t, trimEndSec - 0.5), trimEndSec);
    }
  }, [playheadTime, maxSrcDur, segments, selectedSegmentId, handleUpdateSegment, handleChangeTrim, trimEndSec]);

  const setOutAtPlayhead = useCallback(() => {
    const t = Number(Math.max(0, Math.min(playheadTime, maxSrcDur)).toFixed(2));
    if (segments.length > 0) {
      const idx = Math.max(0, segments.findIndex((s) => s.id === selectedSegmentId));
      const seg = segments[idx];
      if (!seg) return;
      const nextE = Math.max(t, seg.start + 0.3);
      handleUpdateSegment(seg.id, seg.start, nextE);
    } else {
      handleChangeTrim(trimStartSec, Math.max(t, trimStartSec + 0.5));
    }
  }, [playheadTime, maxSrcDur, segments, selectedSegmentId, handleUpdateSegment, handleChangeTrim, trimStartSec]);

  // Global Keyboard Shortcuts (strictly ignored when focus is inside <input>, <textarea>, or <select>)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!manifest) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || target?.isContentEditable) {
        return;
      }

      if (e.ctrlKey || e.metaKey) {
        const k = e.key.toLowerCase();
        if (k === 'z' && !e.shiftKey) {
          e.preventDefault();
          handleUndo();
          return;
        }
        if ((k === 'z' && e.shiftKey) || k === 'y') {
          e.preventDefault();
          handleRedo();
          return;
        }
        return;
      }

      if (e.altKey) return;

      if (e.code === 'Space' || e.key === ' ') {
        e.preventDefault();
        setIsPlaying((p) => !p);
      } else if (e.key === 's' || e.key === 'S') {
        e.preventDefault();
        handleSplitAtPlayhead();
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault();
        const delta = e.shiftKey ? -1.0 : -0.1;
        setPlayheadTime((cur) => Number(Math.max(0, Math.min(maxSrcDur, cur + delta)).toFixed(2)));
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        const delta = e.shiftKey ? 1.0 : 0.1;
        setPlayheadTime((cur) => Number(Math.max(0, Math.min(maxSrcDur, cur + delta)).toFixed(2)));
      } else if (e.key === 'i' || e.key === 'I') {
        e.preventDefault();
        setInAtPlayhead();
      } else if (e.key === 'o' || e.key === 'O') {
        e.preventDefault();
        setOutAtPlayhead();
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    manifest,
    maxSrcDur,
    handleUndo,
    handleRedo,
    handleSplitAtPlayhead,
    setInAtPlayhead,
    setOutAtPlayhead,
  ]);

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
        segments,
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
    setIsPlaying(false);
    setDeletingClip(true);
    setFilmstripFrames([]);
    setErrorMsg(null);
    setManifest(null);
    let deletedOk = false;
    try {
      await new Promise((resolve) => setTimeout(resolve, 60));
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

  if (clips.length === 0) {
    return (
      <div className="h-full flex items-center justify-center p-8 text-sm text-zinc-500">
        Create draft clips in Create Clips first to edit crops, pacing, and captions here.
      </div>
    );
  }

  const maxDur = maxSrcDur;
  const frameUrl = !deletingClip && validSummary ? getClipFrameUrl(validSummary.id, debouncedFrameTime) : null;
  const sourceVideoUrl = !deletingClip && validSummary ? getClipSourceUrl(validSummary.id) : null;
  const sourceVideoBUrl =
    !deletingClip && validSummary && manifest?.mode === 'comparison_split'
      ? getClipSourceUrl(validSummary.id, 'b')
      : null;
  const isDraft = clipStatus === 'draft' || !validSummary?.has_mp4;
  const canUndo = undoStack.length > 0 || pendingPrevSnapRef.current !== null;
  const canRedo = redoStack.length > 0;
  const activeLengthDisplay =
    segments.length > 0
      ? segments.reduce((sum, s) => sum + Math.max(0, s.end - s.start), 0) / playbackSpeed
      : Math.max(0.5, trimEndSec - trimStartSec) / playbackSpeed;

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

            {/* Viral Score Badge */}
            {typeof manifest?.viralScore === 'number' && (
              <span
                className="px-2 py-0.5 rounded-full text-[10px] font-bold border flex items-center gap-1"
                style={{
                  background: manifest.viralScore >= 70 ? '#22c55e22' : manifest.viralScore >= 40 ? '#f59e0b22' : '#71717a22',
                  color: manifest.viralScore >= 70 ? '#4ade80' : manifest.viralScore >= 40 ? '#fbbf24' : '#a1a1aa',
                  borderColor: manifest.viralScore >= 70 ? '#22c55e40' : manifest.viralScore >= 40 ? '#f59e0b40' : '#71717a40',
                }}
                title={
                  manifest.scoreBreakdown
                    ? `Hook: ${manifest.scoreBreakdown.hook} | Engagement: ${manifest.scoreBreakdown.engagement} | Value: ${manifest.scoreBreakdown.value} | Shareability: ${manifest.scoreBreakdown.shareability}`
                    : `Viral Score: ${manifest.viralScore}`
                }
              >
                🔥 {manifest.viralScore}
              </span>
            )}

            {/* Star Rating */}
            {validSummary && (
              <span className="flex items-center gap-0.5">
                {[1, 2, 3, 4, 5].map((star) => (
                  <button
                    key={star}
                    type="button"
                    onClick={async () => {
                      try { await rateClip(validSummary.id, star); } catch {}
                    }}
                    className="text-zinc-600 hover:text-amber-400 transition text-sm leading-none"
                    title={`Rate ${star}/5`}
                  >
                    {(manifest?.userRating ?? 0) >= star ? '★' : '☆'}
                  </button>
                ))}
              </span>
            )}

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
            <div className="inline-flex items-center gap-1 mr-1">
              <button
                type="button"
                onClick={handleUndo}
                disabled={!canUndo}
                title="Undo (Ctrl+Z)"
                aria-label="Undo"
                className="inline-flex items-center gap-1 px-2.5 py-2 rounded-xl bg-white/5 hover:bg-white/10 disabled:opacity-35 border border-white/10 text-zinc-200 text-xs font-semibold transition"
              >
                <Undo2 className="w-3.5 h-3.5" />
                Undo
              </button>
              <button
                type="button"
                onClick={handleRedo}
                disabled={!canRedo}
                title="Redo (Ctrl+Shift+Z)"
                aria-label="Redo"
                className="inline-flex items-center gap-1 px-2.5 py-2 rounded-xl bg-white/5 hover:bg-white/10 disabled:opacity-35 border border-white/10 text-zinc-200 text-xs font-semibold transition"
              >
                <Redo2 className="w-3.5 h-3.5" />
                Redo
              </button>
            </div>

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

        {/* Filmstrip Timeline, Segments, Pacing & Trim Controls */}
        <div className="p-4 rounded-2xl bg-dark-surface border border-white/10 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-bold text-white">
              <Clock className="w-4 h-4 text-amber-400" />
              <span>Filmstrip Timeline, Segments & Pacing</span>
            </div>
            <span className="text-xs font-mono text-zinc-300">
              Active length:{' '}
              <span className="text-amber-300 font-semibold">
                {activeLengthDisplay.toFixed(1)}s
              </span>
            </span>
          </div>

          <FilmstripTimeline
            frames={filmstripFrames}
            loading={filmstripLoading}
            sourceDurationSec={maxDur}
            padBeforeSec={padBeforeSec}
            padAfterSec={padAfterSec}
            trimStartSec={trimStartSec}
            trimEndSec={trimEndSec}
            segments={segments}
            selectedSegmentId={selectedSegmentId}
            playheadTime={playheadTime}
            playbackSpeed={playbackSpeed}
            onSeek={(t) => setPlayheadTime(Math.max(0, Math.min(maxDur, t)))}
            onChangeTrim={handleChangeTrim}
            onSelectSegment={setSelectedSegmentId}
            onUpdateSegment={handleUpdateSegment}
            onSplitAtPlayhead={handleSplitAtPlayhead}
            onRemoveSegment={handleRemoveSegment}
            onDuplicateSegment={handleDuplicateSegment}
            onMoveSegment={handleMoveSegment}
            onResetTimeline={handleResetTimeline}
          />

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3 text-xs pt-2 border-t border-white/10">
            {/* Trim In / Out Sliders spanning [0, sourceDurationSec] */}
            <div className="p-3 rounded-xl bg-dark-control border border-white/10 space-y-2">
              <div className="flex items-center justify-between font-semibold text-zinc-200">
                <span className="flex items-center gap-1.5">
                  <Scissors className="w-3.5 h-3.5 text-amber-400" />
                  In / Out Fine Trim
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
                    max={Math.max(0, trimEndSec - 0.5)}
                    step={0.1}
                    value={trimStartSec}
                    onChange={(e) => setTrimStartSec(Math.min(Number(e.target.value), trimEndSec - 0.5))}
                    className="flex-1 accent-amber-500"
                  />
                </div>
                <div className="flex items-center gap-2">
                  <span className="w-8 text-[10px] text-zinc-400">Out</span>
                  <input
                    type="range"
                    min={Math.min(maxDur, trimStartSec + 0.5)}
                    max={maxDur}
                    step={0.1}
                    value={trimEndSec}
                    onChange={(e) => setTrimEndSec(Math.max(Number(e.target.value), trimStartSec + 0.5))}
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
              const isWordActive = playheadTime >= w.start && playheadTime <= w.end + 0.08;

              return (
                <div
                  key={`${idx}-${w.start}`}
                  onClick={() => setPlayheadTime(w.start)}
                  className={`p-2 rounded-xl border flex items-center gap-1.5 cursor-pointer transition ${
                    isWordActive
                      ? 'bg-amber-500/20 border-amber-400 ring-1 ring-amber-400/50'
                      : isChanged
                      ? 'bg-amber-500/10 border-amber-500/40'
                      : 'bg-dark-control border-white/10 hover:border-white/25'
                  }`}
                >
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleCycleWordStyle(idx);
                    }}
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
                      onClick={(e) => {
                        e.stopPropagation();
                        setPlayheadTime(w.start);
                      }}
                      onChange={(e) => handleWordEdit(idx, e.target.value)}
                      className="w-full bg-transparent text-xs font-semibold text-white focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setPlayheadTime(w.start);
                      }}
                      title="Jump video playhead to this word"
                      className="inline-flex items-center gap-1 text-[10px] font-mono text-zinc-400 hover:text-amber-300"
                    >
                      <Play className="w-2.5 h-2.5" />
                      {w.start.toFixed(2)}s – {w.end.toFixed(2)}s
                    </button>
                  </div>
                  {isChanged && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleAlwaysFix(idx);
                      }}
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

      {/* Right Rail Instant Live-Video Canvas Preview synced with crops, segments & words */}
      <aside className="w-[320px] shrink-0 border-l border-white/10 bg-[#0B0B0E] overflow-y-auto p-4 space-y-4">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
          <Sparkles className="w-3.5 h-3.5 text-amber-400" />
          <span>Live Video Canvas Preview (60fps)</span>
        </div>

        <CanvasPreview
          captionStyle={captionStyle}
          layoutPreset={layoutPreset}
          faceSizePercent={faceSizePercent}
          facePosition={facePosition}
          facecamCrop={facecamCrop}
          gameplayCrop={gameplayCrop}
          words={words}
          mode={manifest?.mode || 'stream_clip'}
          hookText={manifest?.hookCard?.enabled ? manifest.hookCard.text : ''}
          gameBadge={manifest?.gameBadge || validSummary?.game_badge || 'GTA 6'}
          labelA={manifest?.comparison?.topLabel || 'BEFORE'}
          labelB={manifest?.comparison?.bottomLabel || 'AFTER'}
          sourceFrameUrl={frameUrl}
          sourceVideoUrl={sourceVideoUrl}
          sourceVideoBUrl={sourceVideoBUrl}
          trimStartSec={trimStartSec}
          trimEndSec={trimEndSec}
          playbackSpeed={playbackSpeed}
          segments={segments}
          externalTime={playheadTime}
          onTimeUpdate={setPlayheadTime}
          isPlayingExternal={isPlaying}
          onPlayingChange={setIsPlaying}
          showSafeZones={showSafeZones}
          onToggleSafeZones={onToggleSafeZones}
          compact
        />
      </aside>
    </div>
  );
};
