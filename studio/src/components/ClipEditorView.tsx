import React, { useEffect, useState } from 'react';
import {
  BookmarkCheck,
  Check,
  Loader2,
  Rocket,
  Save,
  Sparkles,
} from 'lucide-react';
import {
  addGlossaryEntry,
  getClip,
  getClipFrameUrl,
  reexportClip,
  saveCreatorLayout,
} from '../api';
import { CAPTION_STYLES, LAYOUT_SPECS } from '../presets';
import {
  ClipManifest,
  ClipSummary,
  CreatorProfile,
  CropBox,
  JobRecord,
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
}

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
}) => {
  const [loading, setLoading] = useState(false);
  const [manifest, setManifest] = useState<ClipManifest | null>(null);
  const [glossary, setGlossary] = useState<Record<string, string>>({});

  const [facecamCrop, setFacecamCrop] = useState<CropBox>({ x: 0.74, y: 0.02, w: 0.24, h: 0.28 });
  const [gameplayCrop, setGameplayCrop] = useState<CropBox>({ x: 0.08, y: 0.0, w: 0.56, h: 1.0 });
  const [faceSizePercent, setFaceSizePercent] = useState<number>(50);
  const [facePosition, setFacePosition] = useState<'top' | 'bottom'>('top');
  const [layoutPreset, setLayoutPreset] = useState<string>('split_50_50');
  const [captionStyle, setCaptionStyle] = useState<string>('viral_pop');
  const [words, setWords] = useState<Word[]>([]);
  const [origWords, setOrigWords] = useState<string[]>([]);
  const [creatorName, setCreatorName] = useState<string>('');
  const [frameTime, setFrameTime] = useState<number>(1.0);
  const [hasCachedSource, setHasCachedSource] = useState<boolean>(false);

  const [savingLayout, setSavingLayout] = useState(false);
  const [layoutSavedToast, setLayoutSavedToast] = useState<string | null>(null);
  const [fixedGlossaryIdx, setFixedGlossaryIdx] = useState<Record<number, boolean>>({});
  const [reexporting, setReexporting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const creatorList = Object.keys(creators);

  useEffect(() => {
    const cid = selectedClipId || clips[0]?.id;
    if (!cid) return;
    if (!selectedClipId && clips[0]?.id) {
      onSelectClip(clips[0].id);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    getClip(cid)
      .then((detail) => {
        if (cancelled) return;
        const m = detail.manifest;
        setManifest(m);
        setGlossary(detail.glossary || {});
        setHasCachedSource(Boolean(detail.summary?.has_cached_source));
        setFacecamCrop(normCrop(m.facecamCrop, { x: 0.74, y: 0.02, w: 0.24, h: 0.28 }));
        setGameplayCrop(normCrop(m.gameplayCrop, { x: 0.08, y: 0.0, w: 0.56, h: 1.0 }));
        const lay = m.layoutPreset || m.styleConfig?.layout?.name || 'split_50_50';
        const normLay = lay === 'blurred_pillarbox' ? 'blurred' : lay;
        setLayoutPreset(normLay);
        setFaceSizePercent(
          Math.max(20, Math.min(60, m.faceSizePercent || (normLay === 'split_30_70' ? 30 : 50)))
        );
        setFacePosition(m.facePosition === 'bottom' ? 'bottom' : 'top');
        setCaptionStyle(m.styleConfig?.caption_style || m.styleConfig?.name || 'viral_pop');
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
          cid.toLowerCase().includes(c.toLowerCase().split(' ')[0])
        );
        setCreatorName(matchCreator || creatorList[0] || '');
      })
      .catch((err) => {
        if (!cancelled) setErrorMsg(err?.message || 'Failed loading clip');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [selectedClipId, clips.length]);

  const activeReexportJob = activeJobs.find(
    (j) =>
      j.lane === 'reexport' &&
      (j.payload?.clip_id === selectedClipId || j.clip_id === selectedClipId)
  );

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
    if (!selectedClipId) return;
    setReexporting(true);
    setErrorMsg(null);
    try {
      const res = await reexportClip(selectedClipId, {
        facecamCrop,
        gameplayCrop,
        faceSizePercent,
        facePosition,
        layoutPreset,
        captionStyle,
        words,
        applyGlossary: true,
        reviewSheet: true,
      });
      onReexportQueued(res.job);
    } catch (err: any) {
      setErrorMsg(err?.message || 'Re-export failed to start');
    } finally {
      setReexporting(false);
    }
  };

  if (clips.length === 0) {
    return (
      <div className="h-full flex items-center justify-center p-8 text-sm text-zinc-500">
        Generate a clip first to edit crops and Hinglish captions in Clip Editor.
      </div>
    );
  }

  const frameUrl =
    selectedClipId && hasCachedSource ? getClipFrameUrl(selectedClipId, frameTime) : null;

  return (
    <div className="flex h-full min-h-0 overflow-hidden">
      {/* Left/Center Editor Controls */}
      <div className="flex-1 overflow-y-auto p-6 space-y-5">
        {/* Top Clip Selector & Fast Re-Export CTA */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <select
              value={selectedClipId}
              onChange={(e) => onSelectClip(e.target.value)}
              className="px-3 py-2 rounded-xl bg-dark-surface border border-white/15 text-sm font-semibold text-white max-w-xs"
            >
              {clips.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.title} ({c.id})
                </option>
              ))}
            </select>
            {loading && <Loader2 className="w-4 h-4 animate-spin text-amber-400" />}
          </div>

          <button
            type="button"
            onClick={handleReexport}
            disabled={reexporting || !manifest}
            className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-black font-bold text-sm shadow-lg shadow-amber-500/20 transition"
          >
            {reexporting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Rocket className="w-4 h-4" />}
            <span>Re-export Clip (Cached Only)</span>
          </button>
        </div>

        {/* Live Re-export Progress Banner */}
        {activeReexportJob && (
          <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/35 text-xs space-y-1.5">
            <div className="flex items-center justify-between text-amber-200 font-semibold">
              <span>
                Remotion Fast Re-Export: {activeReexportJob.status.toUpperCase()} ({activeReexportJob.stage})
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
                Drag boxes or corner handles over the source frame; updates Remotion split without re-transcribing.
              </p>
            </div>
            {hasCachedSource && (
              <div className="flex items-center gap-2 text-[11px] text-zinc-400">
                <span>Frame @</span>
                <input
                  type="range"
                  min={0.5}
                  max={Math.max(5, Math.floor((manifest?.durationSec || 30) - 0.5))}
                  step={0.5}
                  value={frameTime}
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
          words={words}
          mode={manifest?.mode || 'stream_clip'}
          hookText={manifest?.hookCard?.enabled ? manifest.hookCard.text : ''}
          sourceFrameUrl={frameUrl}
          showSafeZones={showSafeZones}
          onToggleSafeZones={onToggleSafeZones}
          compact
        />
      </aside>
    </div>
  );
};
