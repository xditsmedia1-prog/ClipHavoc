import React, { useEffect, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Layers,
  Link2,
  Loader2,
  PanelRightClose,
  PanelRightOpen,
  Play,
  Scissors,
  Sparkles,
  Upload,
} from 'lucide-react';
import { uploadMedia } from '../api';
import {
  CAPTION_STYLES,
  FEATURE_TILE_LABELS,
  LAYOUT_SPECS,
  MODE_TABS,
  QUALITY_PRESETS,
} from '../presets';
import {
  CaptionStyleId,
  CreateFeatureFlags,
  CreateJobPayload,
  CreatorProfile,
  LayoutPresetId,
  ModeId,
  QualityPresetId,
  StudioSettingsResponse,
} from '../types';
import { CanvasPreview } from './CanvasPreview';

interface CreateClipsViewProps {
  creators: Record<string, CreatorProfile>;
  settings: StudioSettingsResponse | null;
  showSafeZones: boolean;
  onToggleSafeZones: () => void;
  prefillInput?: { url: string; streamer?: string; gameTag?: string; ts: number } | null;
  onPrefillConsumed?: () => void;
  onSubmitJob: (payload: CreateJobPayload) => Promise<void>;
}

const CLIP_COUNT_PRESETS = [1, 3, 5, 8];

const LayoutThumbIcon: React.FC<{ layout: LayoutPresetId; active: boolean }> = ({ layout, active }) => {
  const stroke = active ? 'border-amber-400' : 'border-zinc-500';
  const camBg = active ? 'bg-amber-400/35' : 'bg-zinc-600/45';
  const gameBg = active ? 'bg-amber-500/15' : 'bg-zinc-700/30';

  if (layout === 'split_50_50') {
    return (
      <div className={`w-7 h-10 rounded border ${stroke} overflow-hidden flex flex-col shrink-0`}>
        <div className={`h-1/2 ${camBg} border-b border-white/40`} />
        <div className={`h-1/2 ${gameBg}`} />
      </div>
    );
  }
  if (layout === 'split_30_70') {
    return (
      <div className={`w-7 h-10 rounded border ${stroke} overflow-hidden flex flex-col shrink-0`}>
        <div className={`h-[30%] ${camBg} border-b border-white/40`} />
        <div className={`h-[70%] ${gameBg}`} />
      </div>
    );
  }
  if (layout === 'full_game') {
    return (
      <div className={`w-7 h-10 rounded border ${stroke} overflow-hidden flex shrink-0`}>
        <div className={`w-full h-full ${gameBg}`} />
      </div>
    );
  }
  return (
    <div className={`w-7 h-10 rounded border ${stroke} overflow-hidden flex items-center justify-center bg-zinc-900 shrink-0`}>
      <div className={`w-full h-4 ${camBg} border-y border-white/25`} />
    </div>
  );
};

export const CreateClipsView: React.FC<CreateClipsViewProps> = ({
  creators,
  settings,
  showSafeZones,
  onToggleSafeZones,
  prefillInput,
  onPrefillConsumed,
  onSubmitJob,
}) => {
  const [mode, setMode] = useState<ModeId>('stream_clip');
  const [inputSource, setInputSource] = useState<string>('');
  const [clipB, setClipB] = useState<string>('');
  const [labelA, setLabelA] = useState<string>('BEFORE');
  const [labelB, setLabelB] = useState<string>('AFTER');
  const [audioSource, setAudioSource] = useState<'top' | 'bottom' | 'both' | 'tts'>('both');
  const [topic, setTopic] = useState<string>('');
  const [streamer, setStreamer] = useState<string>('');
  const [hookText, setHookText] = useState<string>('');
  const [gameBadge, setGameBadge] = useState<string>('');
  const [intentPrompt, setIntentPrompt] = useState<string>('');

  // Draft-first & multi-clip count controls
  const [clipCount, setClipCount] = useState<number>(3);
  const [prepareOnly, setPrepareOnly] = useState<boolean>(true);

  const [quality, setQuality] = useState<QualityPresetId>('balanced');
  const [features, setFeatures] = useState<CreateFeatureFlags>({
    hinglish_captions: true,
    ai_spelling_fix: true,
    clean_endings: true,
    game_aware: true,
    most_replayed: true,
  });

  const [captionStyle, setCaptionStyle] = useState<CaptionStyleId>('viral_pop');
  const [layoutPreset, setLayoutPreset] = useState<LayoutPresetId>('split_50_50');
  const [spokenLanguage, setSpokenLanguage] = useState<'auto' | 'en' | 'hinglish'>('auto');
  const [isRailCollapsed, setIsRailCollapsed] = useState<boolean>(false);
  const [isAdvancedOpen, setIsAdvancedOpen] = useState<boolean>(false);

  // Advanced drawer controls
  const [cookiesFromBrowser, setCookiesFromBrowser] = useState<string>(
    settings?.settings?.default_cookie_browser || 'none'
  );
  const [startSec, setStartSec] = useState<string>('');
  const [endSec, setEndSec] = useState<string>('');
  const [windowSec, setWindowSec] = useState<string>('38');
  const [startB, setStartB] = useState<string>('0');
  const [endB, setEndB] = useState<string>('');
  const [wordsToAvoid, setWordsToAvoid] = useState<string>(settings?.settings?.words_to_avoid || '');
  const [ttsEngine, setTtsEngine] = useState<string>(settings?.settings?.default_tts_engine || 'qwen3');
  const [voiceRef, setVoiceRef] = useState<string>(settings?.settings?.default_voice_ref || '');
  const [qwenModel, setQwenModel] = useState<string>(settings?.settings?.default_qwen_model || '1.7b');

  const [isUploading, setIsUploading] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const dirtySettingsRef = useRef<Record<string, boolean>>({});

  useEffect(() => {
    const s = settings?.settings;
    if (!s) return;
    if (!dirtySettingsRef.current.cookiesFromBrowser) {
      setCookiesFromBrowser(s.default_cookie_browser || 'none');
    }
    if (!dirtySettingsRef.current.wordsToAvoid) {
      setWordsToAvoid(s.words_to_avoid || '');
    }
    if (!dirtySettingsRef.current.ttsEngine) {
      setTtsEngine(s.default_tts_engine || 'qwen3');
    }
    if (!dirtySettingsRef.current.voiceRef) {
      setVoiceRef(s.default_voice_ref || '');
    }
    if (!dirtySettingsRef.current.qwenModel) {
      setQwenModel(s.default_qwen_model || '1.7b');
    }
  }, [settings]);

  useEffect(() => {
    if (prefillInput?.url) {
      setMode('stream_clip');
      setLayoutPreset('split_50_50');
      setInputSource(prefillInput.url);
      if (prefillInput.streamer) setStreamer(prefillInput.streamer);
      setGameBadge(prefillInput.gameTag || '');
      onPrefillConsumed?.();
    }
  }, [prefillInput, onPrefillConsumed]);

  const creatorNames = Object.keys(creators);

  const handleModeSwitch = (nextMode: ModeId) => {
    setMode(nextMode);
    const meta = MODE_TABS.find((m) => m.id === nextMode);
    if (meta) {
      setLayoutPreset(meta.defaultLayout);
    }
  };

  const handleQualitySelect = (qId: QualityPresetId) => {
    setQuality(qId);
    const spec = QUALITY_PRESETS.find((q) => q.id === qId);
    if (spec) {
      setFeatures({ ...spec.features });
      setWindowSec(String(spec.windowSec));
    }
  };

  const toggleFeature = (key: keyof CreateFeatureFlags) => {
    setFeatures((prev) => {
      const nextVal = !prev[key];
      if (key === 'hinglish_captions') {
        setSpokenLanguage(nextVal ? 'auto' : 'en');
      }
      return { ...prev, [key]: nextVal };
    });
  };

  const handleLocalUpload = async (e: React.ChangeEvent<HTMLInputElement>, target: 'a' | 'b') => {
    const file = e.target.files?.[0];
    if (!file) return;
    setIsUploading(true);
    setErrorMsg(null);
    try {
      const res = await uploadMedia(file, 'video');
      if (target === 'a') setInputSource(res.path);
      else setClipB(res.path);
    } catch (err: any) {
      setErrorMsg(err?.message || 'Upload failed');
    } finally {
      setIsUploading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!inputSource.trim()) {
      setErrorMsg('Paste a YouTube VOD URL or upload a local video first.');
      return;
    }
    setErrorMsg(null);
    setIsSubmitting(true);
    try {
      const safeCount = Math.max(1, Math.min(15, Math.round(clipCount || 3)));
      await onSubmitJob({
        mode,
        input_source: inputSource.trim(),
        preset: layoutPreset,
        caption_style: captionStyle,
        quality_preset: quality,
        features,
        prepare_only: prepareOnly,
        clip_count: safeCount,
        streamer: streamer.trim() || undefined,
        hook_text: hookText.trim() || undefined,
        game_badge: gameBadge.trim() || undefined,
        intent_prompt: intentPrompt.trim() || undefined,
        start: startSec ? Number(startSec) : undefined,
        end: endSec ? Number(endSec) : undefined,
        window_sec: windowSec ? Number(windowSec) : 35,
        clip_b: mode === 'comparison_split' ? clipB.trim() || undefined : undefined,
        start_b: mode === 'comparison_split' && startB ? Number(startB) : undefined,
        end_b: mode === 'comparison_split' && endB ? Number(endB) : undefined,
        label_a: mode === 'comparison_split' ? labelA : undefined,
        label_b: mode === 'comparison_split' ? labelB : undefined,
        audio_source: mode === 'comparison_split' ? audioSource : undefined,
        topic: mode === 'faceless_guide' ? topic.trim() || undefined : undefined,
        words_to_avoid: wordsToAvoid.trim() || undefined,
        spoken_language: features.hinglish_captions ? spokenLanguage : 'en',
        cookies_from_browser: cookiesFromBrowser || 'none',
        tts_engine: mode === 'faceless_guide' || mode === 'comparison_split' ? ttsEngine : undefined,
        voice_ref: voiceRef.trim() || undefined,
        qwen_model: qwenModel,
        render: !prepareOnly,
        review_sheet: !prepareOnly,
      });
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed to enqueue job');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="flex h-full min-h-0 overflow-hidden">
      {/* Main Form Workspace */}
      <form onSubmit={handleSubmit} className="flex-1 overflow-y-auto p-6 space-y-5">
        <div className="flex items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2.5">
              <h1 className="text-xl font-semibold tracking-tight text-white">Create Viral Shorts</h1>
              <span className="px-2 py-0.5 rounded-md bg-amber-500/10 border border-amber-500/25 text-[10px] font-mono-numbers uppercase tracking-wider text-amber-300">
                Draft-First
              </span>
            </div>
            <p className="text-xs text-zinc-400 mt-1">
              Prepares editable Hinglish drafts and framing metadata before spending GPU or Remotion render time.
            </p>
          </div>
          {isRailCollapsed && (
            <button
              type="button"
              onClick={() => setIsRailCollapsed(false)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.08] text-xs font-medium text-zinc-200 transition"
            >
              <PanelRightOpen className="w-4 h-4 text-amber-400" />
              Show Preview
            </button>
          )}
        </div>

        {/* 4 Mode Tabs */}
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
          {MODE_TABS.map((m) => {
            const active = mode === m.id;
            return (
              <button
                key={m.id}
                type="button"
                onClick={() => handleModeSwitch(m.id)}
                className={`text-left p-3.5 rounded-2xl border transition ${
                  active
                    ? 'bg-amber-500/10 border-amber-500/45 text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]'
                    : 'bg-[#111114] border-white/[0.08] text-zinc-300 hover:border-white/[0.18] hover:bg-[#141418]'
                }`}
              >
                <div className="font-semibold text-[13px] flex items-center justify-between">
                  <span>{m.label}</span>
                  {active && <span className="w-2 h-2 rounded-full bg-amber-400 shadow-[0_0_8px_rgba(245,158,11,0.75)]" />}
                </div>
                <p className="text-[11px] text-zinc-400 mt-1 leading-snug">{m.desc}</p>
              </button>
            );
          })}
        </div>

        {/* Source Input + Upload */}
        <div className="p-4 rounded-2xl bg-[#111114] border border-white/[0.08] space-y-4">
          <div className="flex flex-col md:flex-row gap-2.5">
            <div className="relative flex-1">
              <Link2 className="w-4 h-4 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={inputSource}
                onChange={(e) => setInputSource(e.target.value)}
                placeholder="Paste YouTube VOD URL or local file path..."
                className="w-full pl-9 pr-3 py-2.5 rounded-xl bg-dark-control border border-white/[0.09] text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-amber-500/60 focus:ring-1 focus:ring-amber-500/20 transition"
              />
            </div>
            <label className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.09] text-sm font-medium text-zinc-200 cursor-pointer shrink-0 transition">
              {isUploading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4 text-amber-400" />}
              <span>{isUploading ? 'Uploading...' : 'Upload Video'}</span>
              <input
                type="file"
                accept="video/*,.mp4,.mkv,.webm,.mov"
                onChange={(e) => handleLocalUpload(e, 'a')}
                className="hidden"
              />
            </label>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
              <label className="block text-[11px] font-medium text-zinc-400 mb-1">
                Streamer / Creator Profile (optional)
              </label>
              <input
                list="cliphavoc-creators"
                value={streamer}
                onChange={(e) => setStreamer(e.target.value)}
                placeholder="Auto-detect or choose (e.g. Mythpat)"
                className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-amber-500/60"
              />
              <datalist id="cliphavoc-creators">
                {creatorNames.map((name) => (
                  <option key={name} value={name} />
                ))}
              </datalist>
            </div>

            {mode === 'faceless_guide' ? (
              <div>
                <label className="block text-[11px] font-medium text-zinc-400 mb-1">Guide Topic</label>
                <input
                  type="text"
                  value={topic}
                  onChange={(e) => setTopic(e.target.value)}
                  placeholder="e.g. Hidden Vice City secret garage"
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-amber-500/60"
                />
              </div>
            ) : (
              <div>
                <label className="block text-[11px] font-medium text-zinc-400 mb-1">
                  Optional Opening Hook Text
                </label>
                <input
                  type="text"
                  value={hookText}
                  onChange={(e) => setHookText(e.target.value)}
                  placeholder="Leave blank for anti-hallucination AI hook"
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-amber-500/60"
                />
              </div>
            )}

            <div>
              <label className="block text-[11px] font-medium text-zinc-400 mb-1">
                Spoken Language Route
              </label>
              <select
                value={spokenLanguage}
                onChange={(e) => {
                  const val = e.target.value as 'auto' | 'en' | 'hinglish';
                  setSpokenLanguage(val);
                  setFeatures((prev) => ({ ...prev, hinglish_captions: val !== 'en' }));
                }}
                className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-sm text-white focus:outline-none focus:border-amber-500/60"
              >
                <option value="auto">Auto-Detect (English / Hinglish)</option>
                <option value="en">English only</option>
                <option value="hinglish">Hindi -&gt; Hinglish</option>
              </select>
            </div>
          </div>

          {/* Intent Prompt — optional AI moment guidance */}
          {mode !== 'comparison_split' && mode !== 'faceless_guide' && (
            <div className="pt-3 border-t border-white/10">
              <label className="block text-xs font-medium text-zinc-400 mb-1.5">
                What moments should AI look for? <span className="text-zinc-500">(optional)</span>
              </label>
              <input
                type="text"
                value={intentPrompt}
                onChange={(e) => setIntentPrompt(e.target.value)}
                placeholder={'e.g. funny NPC banter, police chases, "12:30 ke paas", or "end mein"'}
                className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-sm text-white placeholder-zinc-500 focus:outline-none focus:border-amber-500/60"
              />
            </div>
          )}

          {mode === 'comparison_split' && (
            <div className="pt-3 border-t border-white/10 space-y-3">
              <div className="flex flex-col md:flex-row gap-2.5">
                <input
                  type="text"
                  value={clipB}
                  onChange={(e) => setClipB(e.target.value)}
                  placeholder="Clip B URL or local path (bottom pane, optional if reusing Clip A)..."
                  className="flex-1 px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-sm text-white placeholder:text-zinc-500"
                />
                <label className="inline-flex items-center gap-2 px-3 py-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-medium text-zinc-200 cursor-pointer shrink-0">
                  <Upload className="w-3.5 h-3.5 text-amber-400" />
                  Upload Clip B
                  <input
                    type="file"
                    accept="video/*,.mp4,.mkv,.webm,.mov"
                    onChange={(e) => handleLocalUpload(e, 'b')}
                    className="hidden"
                  />
                </label>
              </div>
              <div className="grid grid-cols-3 gap-2.5">
                <input
                  type="text"
                  value={labelA}
                  onChange={(e) => setLabelA(e.target.value)}
                  placeholder="Label A"
                  className="px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-xs text-white"
                />
                <input
                  type="text"
                  value={labelB}
                  onChange={(e) => setLabelB(e.target.value)}
                  placeholder="Label B"
                  className="px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-xs text-white"
                />
                <select
                  value={audioSource}
                  onChange={(e) => setAudioSource(e.target.value as any)}
                  className="px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-xs text-white"
                >
                  <option value="both">Audio: Both</option>
                  <option value="top">Audio: Top Only</option>
                  <option value="bottom">Audio: Bottom Only</option>
                  <option value="tts">Audio: TTS</option>
                </select>
              </div>
            </div>
          )}
        </div>

        {/* Clip Count Pill Selector + Draft-First Review Toggle */}
        <div className="p-4 rounded-2xl bg-[#111114] border border-white/[0.08] grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="space-y-2">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
              <Layers className="w-3.5 h-3.5 text-amber-400" />
              <span>Clip Count Filter (1–15)</span>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              {CLIP_COUNT_PRESETS.map((n) => (
                <button
                  key={n}
                  type="button"
                  onClick={() => setClipCount(n)}
                  className={`px-3.5 py-1.5 rounded-xl text-xs font-semibold border transition ${
                    clipCount === n
                      ? 'bg-amber-500 text-black border-amber-400 shadow-sm shadow-amber-500/20'
                      : 'bg-dark-control text-zinc-300 border-white/[0.08] hover:border-white/[0.2]'
                  }`}
                >
                  {n} {n === 1 ? 'Clip' : 'Clips'}
                </button>
              ))}
              <div className="flex items-center gap-1.5 ml-1">
                <span className="text-[11px] text-zinc-400">Custom:</span>
                <input
                  type="number"
                  min={1}
                  max={15}
                  value={clipCount}
                  onChange={(e) => setClipCount(Math.max(1, Math.min(15, Number(e.target.value) || 1)))}
                  className="w-16 px-2.5 py-1.5 rounded-xl bg-dark-control border border-white/[0.09] text-xs font-mono-numbers text-white text-center focus:outline-none focus:border-amber-500/60"
                />
              </div>
            </div>
          </div>

          <div className="flex items-center justify-between gap-3 p-3.5 rounded-xl bg-dark-control border border-white/[0.08]">
            <div className="space-y-0.5">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
                <Scissors className="w-3.5 h-3.5 text-amber-400" />
                <span>Review in Clip Editor before final export</span>
              </div>
              <p className="text-[11px] text-zinc-400 leading-snug">
                {prepareOnly
                  ? 'Prepares fast draft clips (crop, Hinglish captions & Canvas preview) — skip Remotion MP4 until approved.'
                  : 'Directly renders finished 1080×1920 Remotion MP4s right after analysis.'}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={prepareOnly}
              onClick={() => setPrepareOnly((v) => !v)}
              className={`w-12 h-6 rounded-full p-0.5 transition shrink-0 ${
                prepareOnly ? 'bg-amber-500' : 'bg-zinc-700'
              }`}
            >
              <div
                className={`w-5 h-5 rounded-full bg-black transition-transform ${
                  prepareOnly ? 'translate-x-6' : 'translate-x-0'
                }`}
              />
            </button>
          </div>
        </div>

        {/* Fast / Balanced / Best Quality Presets + Clickable Feature Tiles */}
        <div className="p-4 rounded-2xl bg-[#111114] border border-white/[0.08] space-y-4">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
              Quality Preset & Engine Features
            </span>
            <span className="text-[11px] text-zinc-500">Click any feature tile to toggle</span>
          </div>

          <div className="grid grid-cols-3 gap-2.5">
            {QUALITY_PRESETS.map((qp) => {
              const active = quality === qp.id;
              return (
                <button
                  key={qp.id}
                  type="button"
                  onClick={() => handleQualitySelect(qp.id)}
                  className={`text-left p-3 rounded-xl border transition ${
                    active
                      ? 'bg-amber-500/[0.12] border-amber-500/55 text-white'
                      : 'bg-dark-control border-white/[0.08] text-zinc-300 hover:border-white/[0.18]'
                  }`}
                >
                  <div className="font-semibold text-sm">{qp.label}</div>
                  <div className="text-[11px] text-zinc-400 mt-0.5">{qp.subtitle}</div>
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap gap-2">
            {FEATURE_TILE_LABELS.map((ft) => {
              const enabled = features[ft.key];
              return (
                <button
                  key={ft.key}
                  type="button"
                  onClick={() => toggleFeature(ft.key)}
                  title={ft.hint}
                  className={`px-3 py-2 rounded-xl border text-left transition flex items-center gap-2 ${
                    enabled
                      ? 'bg-emerald-500/10 border-emerald-500/35 text-emerald-200'
                      : 'bg-dark-control border-white/[0.08] text-zinc-400 hover:text-zinc-200'
                  }`}
                >
                  <span
                    className={`w-2 h-2 rounded-full ${enabled ? 'bg-emerald-400' : 'bg-zinc-600'}`}
                  />
                  <div>
                    <div className="text-xs font-semibold">{ft.label}</div>
                    <div className="text-[10px] opacity-75">{ft.hint}</div>
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        {/* Single Collapsed Advanced Drawer */}
        <div className="rounded-2xl bg-[#111114] border border-white/[0.08] overflow-hidden">
          <button
            type="button"
            onClick={() => setIsAdvancedOpen((v) => !v)}
            className="w-full px-4 py-3 flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-zinc-300 hover:bg-white/[0.03]"
          >
            <span className="flex items-center gap-2">
              {isAdvancedOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
              Advanced Options (Cookies, Time Range, Words to Avoid, Qwen3-TTS)
            </span>
            <span className="text-[11px] font-normal normal-case text-zinc-500">
              {cookiesFromBrowser !== 'none' ? `cookies: ${cookiesFromBrowser}` : 'defaults'}
            </span>
          </button>

          {isAdvancedOpen && (
            <div className="p-4 pt-1 border-t border-white/10 grid grid-cols-1 md:grid-cols-2 gap-3.5 text-xs">
              <div>
                <label className="block text-zinc-400 mb-1">Cookie Browser (yt-dlp)</label>
                <select
                  value={cookiesFromBrowser}
                  onChange={(e) => {
                    dirtySettingsRef.current.cookiesFromBrowser = true;
                    setCookiesFromBrowser(e.target.value);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                >
                  <option value="none">None / cookies.txt</option>
                  <option value="chrome">Chrome</option>
                  <option value="edge">Edge</option>
                  <option value="firefox">Firefox</option>
                  <option value="brave">Brave</option>
                </select>
              </div>

              <div>
                <label className="block text-zinc-400 mb-1">Words to Avoid (comma-separated)</label>
                <input
                  type="text"
                  value={wordsToAvoid}
                  onChange={(e) => {
                    dirtySettingsRef.current.wordsToAvoid = true;
                    setWordsToAvoid(e.target.value);
                  }}
                  placeholder="sponsor, subscribe, ad"
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                />
              </div>

              <div className="grid grid-cols-3 gap-2">
                <div>
                  <label className="block text-zinc-400 mb-1">Start (sec)</label>
                  <input
                    type="number"
                    step="0.5"
                    value={startSec}
                    onChange={(e) => setStartSec(e.target.value)}
                    placeholder="auto"
                    className="w-full px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  />
                </div>
                <div>
                  <label className="block text-zinc-400 mb-1">End (sec)</label>
                  <input
                    type="number"
                    step="0.5"
                    value={endSec}
                    onChange={(e) => setEndSec(e.target.value)}
                    placeholder="auto"
                    className="w-full px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  />
                </div>
                <div>
                  <label className="block text-zinc-400 mb-1">Clip Length</label>
                  <input
                    type="number"
                    min="15"
                    max="60"
                    value={windowSec}
                    onChange={(e) => setWindowSec(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  />
                </div>
              </div>

              {mode === 'comparison_split' && (
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="block text-zinc-400 mb-1">Clip B Start (sec)</label>
                    <input
                      type="number"
                      step="0.5"
                      value={startB}
                      onChange={(e) => setStartB(e.target.value)}
                      className="w-full px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                    />
                  </div>
                  <div>
                    <label className="block text-zinc-400 mb-1">Clip B End (sec)</label>
                    <input
                      type="number"
                      step="0.5"
                      value={endB}
                      onChange={(e) => setEndB(e.target.value)}
                      placeholder="auto"
                      className="w-full px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                    />
                  </div>
                </div>
              )}

              {(mode === 'faceless_guide' || mode === 'comparison_split') && (
                <>
                  <div>
                    <label className="block text-zinc-400 mb-1">TTS Voice Engine</label>
                    <select
                      value={ttsEngine}
                      onChange={(e) => {
                        dirtySettingsRef.current.ttsEngine = true;
                        setTtsEngine(e.target.value);
                      }}
                      className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                    >
                      <option value="qwen3">Qwen3-TTS (Cloned Voice)</option>
                      <option value="kokoro">Kokoro TTS</option>
                      <option value="dry_run">Dry Run (Silent Timing)</option>
                    </select>
                  </div>
                  <div>
                    <label className="block text-zinc-400 mb-1">Qwen3 Voice Model & Reference</label>
                    <div className="flex gap-2">
                      <select
                        value={qwenModel}
                        onChange={(e) => {
                          dirtySettingsRef.current.qwenModel = true;
                          setQwenModel(e.target.value);
                        }}
                        className="w-24 px-2 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                      >
                        <option value="1.7b">1.7B</option>
                        <option value="0.6b">0.6B</option>
                      </select>
                      <input
                        type="text"
                        value={voiceRef}
                        onChange={(e) => {
                          dirtySettingsRef.current.voiceRef = true;
                          setVoiceRef(e.target.value);
                        }}
                        placeholder="assets/voices/narrator.wav"
                        className="flex-1 px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                      />
                    </div>
                  </div>
                </>
              )}
            </div>
          )}
        </div>

        {errorMsg && (
          <div className="p-3 rounded-xl bg-red-500/15 border border-red-500/40 text-xs text-red-200">
            {errorMsg}
          </div>
        )}

        <div className="flex items-center justify-end gap-3 pt-1">
          <button
            type="submit"
            disabled={isSubmitting}
            className="inline-flex items-center gap-2 px-6 py-3 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-black font-bold text-sm shadow-lg shadow-amber-500/20 transition"
          >
            {isSubmitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Play className="w-4 h-4 fill-black" />}
            <span>
              {isSubmitting
                ? 'Queueing...'
                : prepareOnly
                ? `Prepare ${clipCount} Draft${clipCount > 1 ? 's' : ''} for Editor`
                : `Queue & Render ${clipCount} Short${clipCount > 1 ? 's' : ''}`}
            </span>
          </button>
        </div>
      </form>

      {/* Collapsible Right-Rail 9:16 Instant CanvasPreview + Visual Style/Layout Cards */}
      {!isRailCollapsed && (
        <aside className="w-[340px] shrink-0 border-l border-white/10 bg-[#0B0B0E] overflow-y-auto p-4 space-y-5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
              <Sparkles className="w-3.5 h-3.5 text-amber-400" />
              <span>Instant Canvas 2D Preview</span>
            </div>
            <button
              type="button"
              onClick={() => setIsRailCollapsed(true)}
              className="p-1 rounded hover:bg-white/10 text-zinc-400 hover:text-white"
              title="Collapse right preview rail"
            >
              <PanelRightClose className="w-4 h-4" />
            </button>
          </div>

          <CanvasPreview
            captionStyle={captionStyle}
            layoutPreset={layoutPreset}
            mode={mode}
            hookText={hookText}
            gameBadge={gameBadge || 'GTA 6'}
            labelA={labelA}
            labelB={labelB}
            showSafeZones={showSafeZones}
            onToggleSafeZones={onToggleSafeZones}
            compact
          />

          {/* Visual Caption Style Cards */}
          <div className="space-y-2">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
              Caption Style
            </div>
            <div className="grid grid-cols-2 gap-2">
              {CAPTION_STYLES.map((st) => {
                const active = captionStyle === st.id;
                return (
                  <button
                    key={st.id}
                    type="button"
                    onClick={() => setCaptionStyle(st.id)}
                    className={`p-2.5 rounded-xl border text-left transition ${
                      active
                        ? 'bg-amber-500/15 border-amber-500/60 text-white'
                        : 'bg-dark-control border-white/10 text-zinc-300 hover:border-white/25'
                    }`}
                  >
                    <div className="flex items-center justify-between mb-1">
                      <span className="text-xs font-bold">{st.label}</span>
                      <span
                        className="w-2.5 h-2.5 rounded-full"
                        style={{ backgroundColor: st.highlightColor }}
                      />
                    </div>
                    <div className="text-[10px] text-zinc-400 leading-tight">{st.tagline}</div>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Layout Thumbnail Icons */}
          <div className="space-y-2">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
              Framing Layout
            </div>
            <div className="grid grid-cols-2 gap-2">
              {LAYOUT_SPECS.map((lay) => {
                const active = layoutPreset === lay.id;
                return (
                  <button
                    key={lay.id}
                    type="button"
                    onClick={() => setLayoutPreset(lay.id)}
                    className={`p-2 rounded-xl border text-left flex items-center gap-2.5 transition ${
                      active
                        ? 'bg-amber-500/15 border-amber-500/60 text-white'
                        : 'bg-dark-control border-white/10 text-zinc-300 hover:border-white/25'
                    }`}
                  >
                    <LayoutThumbIcon layout={lay.id} active={active} />
                    <div className="min-w-0">
                      <div className="text-xs font-semibold truncate">{lay.label}</div>
                      <div className="text-[10px] text-zinc-400 leading-tight">{lay.shortDesc}</div>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </aside>
      )}
    </div>
  );
};
