import { CaptionStyleId, CreateFeatureFlags, LayoutPresetId, ModeId, QualityPresetId, Word } from './types';

export interface CaptionStyleSpec {
  id: CaptionStyleId;
  label: string;
  tagline: string;
  baseColor: string;
  highlightColor: string;
  screamColor: string;
  pillMode: boolean;
  fontSizePx: number;
  strokeWidth: number;
  badges: boolean;
}

export const CAPTION_STYLES: CaptionStyleSpec[] = [
  {
    id: 'viral_pop',
    label: 'Viral Pop',
    tagline: '1-2 punch words + gold highlight',
    baseColor: '#FFFFFF',
    highlightColor: '#FFE600',
    screamColor: '#FF2A2A',
    pillMode: false,
    fontSizePx: 96,
    strokeWidth: 4,
    badges: false,
  },
  {
    id: 'gaming_hype',
    label: 'Gaming Hype',
    tagline: 'Bold white + neon scream + badge',
    baseColor: '#FFFFFF',
    highlightColor: '#FFE600',
    screamColor: '#FFE600',
    pillMode: false,
    fontSizePx: 84,
    strokeWidth: 3,
    badges: true,
  },
  {
    id: 'glow_pill',
    label: 'Glow Pill',
    tagline: 'Glass capsule around active word',
    baseColor: '#FFFFFF',
    highlightColor: '#FFE600',
    screamColor: '#FF3366',
    pillMode: true,
    fontSizePx: 76,
    strokeWidth: 0,
    badges: false,
  },
  {
    id: 'reach_zero_logo',
    label: 'Reach Zero',
    tagline: 'Clean 3-word phrase, zero watermarks',
    baseColor: '#FFFFFF',
    highlightColor: '#FFE600',
    screamColor: '#FFE600',
    pillMode: false,
    fontSizePx: 82,
    strokeWidth: 3,
    badges: false,
  },
  {
    id: 'minimal_bar',
    label: 'Minimal Bar',
    tagline: 'Clean subtitle strip with accent border',
    baseColor: '#FFFFFF',
    highlightColor: '#FFE600',
    screamColor: '#FFE600',
    pillMode: false,
    fontSizePx: 72,
    strokeWidth: 2,
    badges: false,
  },
  {
    id: 'clean_authority',
    label: 'Clean Authority',
    tagline: 'Crisp slate card + cyan highlight',
    baseColor: '#F8FAFC',
    highlightColor: '#38BDF8',
    screamColor: '#38BDF8',
    pillMode: true,
    fontSizePx: 68,
    strokeWidth: 0,
    badges: false,
  },
];

export function normalizeCaptionStyleId(raw?: string | null): CaptionStyleId {
  const clean = String(raw || '').trim().toLowerCase().replace(/-/g, '_');
  if (clean === 'reach_default') return 'reach_zero_logo';
  const found = CAPTION_STYLES.find((s) => s.id === clean);
  return found ? found.id : 'viral_pop';
}

export interface LayoutSpec {
  id: LayoutPresetId;
  label: string;
  shortDesc: string;
  defaultFacePct: number;
}

export const LAYOUT_SPECS: LayoutSpec[] = [
  {
    id: 'split_50_50',
    label: '50 / 50 Split',
    shortDesc: 'Equal facecam + gameplay',
    defaultFacePct: 50,
  },
  {
    id: 'split_30_70',
    label: '30 / 70 Split',
    shortDesc: 'Compact cam + wide gameplay',
    defaultFacePct: 30,
  },
  {
    id: 'full_game',
    label: 'Full Game',
    shortDesc: '100% fullscreen vertical game',
    defaultFacePct: 0,
  },
  {
    id: 'blurred',
    label: 'Blurred',
    shortDesc: '16:9 centered on blurred bed',
    defaultFacePct: 0,
  },
];

export const QUALITY_PRESETS: Array<{
  id: QualityPresetId;
  label: string;
  subtitle: string;
  windowSec: number;
  features: CreateFeatureFlags;
}> = [
  {
    id: 'fast',
    label: 'Fast',
    subtitle: 'Quick ingest & deterministic Hinglish',
    windowSec: 30,
    features: {
      hinglish_captions: true,
      ai_spelling_fix: false,
      clean_endings: true,
      game_aware: true,
      most_replayed: true,
    },
  },
  {
    id: 'balanced',
    label: 'Balanced',
    subtitle: 'Recommended daily viral workflow',
    windowSec: 38,
    features: {
      hinglish_captions: true,
      ai_spelling_fix: true,
      clean_endings: true,
      game_aware: true,
      most_replayed: true,
    },
  },
  {
    id: 'best',
    label: 'Best',
    subtitle: 'Full AI spelling fix & peak scoring',
    windowSec: 45,
    features: {
      hinglish_captions: true,
      ai_spelling_fix: true,
      clean_endings: true,
      game_aware: true,
      most_replayed: true,
    },
  },
];

export const FEATURE_TILE_LABELS: Array<{ key: keyof CreateFeatureFlags; label: string; hint: string }> = [
  { key: 'hinglish_captions', label: 'Auto English / Hinglish', hint: 'Auto-detect & clean captions' },
  { key: 'ai_spelling_fix', label: 'AI spelling fix', hint: '6-validator short-clip repair' },
  { key: 'clean_endings', label: 'Clean endings', hint: 'Snap ends to full sentences' },
  { key: 'game_aware', label: 'Game aware', hint: 'Title keywords + hashtags' },
  { key: 'most_replayed', label: 'Most replayed', hint: 'Blend YouTube heatmap curve' },
];

export const MODE_TABS: Array<{ id: ModeId; label: string; desc: string; defaultLayout: LayoutPresetId }> = [
  { id: 'stream_clip', label: 'Stream Clip', desc: 'Streamer VOD peaks + facecam split', defaultLayout: 'split_50_50' },
  { id: 'npc_chaos', label: 'NPC Chaos', desc: 'Funny live game NPC dialogue', defaultLayout: 'full_game' },
  { id: 'faceless_guide', label: 'Faceless Guide', desc: '4-beat AI script + Qwen3 voiceover', defaultLayout: 'full_game' },
  { id: 'comparison_split', label: 'Comparison Split', desc: '50/50 A/B visual side-by-side', defaultLayout: 'split_50_50' },
];

export const SAMPLE_PREVIEW_WORDS: Word[] = [
  { text: 'BHAI', start: 0.2, end: 0.55, style: 'normal' },
  { text: 'POLICE', start: 0.55, end: 1.0, style: 'scream' },
  { text: 'AA', start: 1.0, end: 1.28, style: 'normal' },
  { text: 'GAYI', start: 1.28, end: 1.75, style: 'normal' },
  { text: 'VICE', start: 1.85, end: 2.2, style: 'normal' },
  { text: 'CITY', start: 2.2, end: 2.65, style: 'normal' },
  { text: 'MEIN!', start: 2.65, end: 3.15, style: 'scream' },
  { text: 'JASON', start: 3.3, end: 3.7, style: 'normal' },
  { text: 'BHAG', start: 3.7, end: 4.1, style: 'scream' },
  { text: 'JALDI!', start: 4.1, end: 4.7, style: 'scream' },
  { text: 'YEH', start: 4.8, end: 5.1, style: 'normal' },
  { text: 'REALISTIC', start: 5.1, end: 5.7, style: 'normal' },
  { text: 'NPC', start: 5.7, end: 6.1, style: 'scream' },
  { text: 'PAGAL', start: 6.1, end: 6.6, style: 'normal' },
  { text: 'HO', start: 6.6, end: 6.9, style: 'normal' },
  { text: 'GAYA!', start: 6.9, end: 7.5, style: 'scream' },
];
