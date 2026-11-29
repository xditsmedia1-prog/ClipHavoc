import { z } from 'zod';

export const WordSchema = z.object({
  text: z.string(),
  start: z.number(),
  end: z.number(),
  style: z.enum(['normal', 'scream', 'profanity']).default('normal'),
});

export const NarratorTagSchema = z.object({
  text: z.string(),
  start: z.number(),
  end: z.number(),
});

export const ImpactSchema = z.object({
  time: z.number(),
  type: z.enum(['flash_cut', 'scream_zoom', 'micro_shake']),
});

export const SfxCueSchema = z.object({
  time: z.number(),
  sfxFile: z.string(),
  role: z.enum(['impact', 'riser', 'whoosh', 'comedy']).default('impact'),
  volume: z.number().default(0.85),
  reason: z.string().optional().default(''),
});

export const ClimaxFreezeSchema = z.object({
  enabled: z.boolean().default(false),
  startTime: z.number().default(0),
  emoji: z.string().default('😂'),
});

export const CropSchema = z.object({
  x: z.number().optional(),
  y: z.number().optional(),
  w: z.number().optional(),
  h: z.number().optional(),
  xPct: z.number().optional(),
  yPct: z.number().optional(),
  wPct: z.number().optional(),
  hPct: z.number().optional(),
});

export const LayoutRangeSchema = z.object({
  start: z.number(),
  end: z.number(),
  layout: z.string().default('split_50_50'),
  content: z.array(z.number()).optional().default([0.0, 1.0]),
});

export const TypographyConfigSchema = z.object({
  fontFamily: z.string().default("'Montserrat', sans-serif"),
  baseFontSize: z.number().default(82),
  screamFontSize: z.number().default(90),
  activeWordColor: z.string().default('#FFFFFF'),
  inactiveWordColor: z.string().default('#FFFFFF'),
  accentColor: z.string().optional().default('#FFE600'),
  screamColor: z.string().default('#39FF14'),
  screamFontItalic: z.boolean().default(true),
  profanityColor: z.string().default('#FF2A2A'),
  strokeWidth: z.number().default(3),
  bounceOnActive: z.boolean().default(true),
  alphaSlotReveal: z.boolean().default(false),
  activeWordGlow: z.string().default('0 0 20px rgba(255, 235, 59, 0.85), 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000'),
  screamGlow: z.string().default('0 0 28px #39FF14, 0 0 45px #FFE600, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000'),
  profanityGlow: z.string().default('0 0 24px #FF0000, 0 0 44px rgba(255, 0, 0, 0.8), 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000'),
  normalGlow: z.string().default('0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000'),
});

export const LayoutConfigSchema = z.object({
  name: z.string().default('split_50_50'),
  splitRatio: z.string().default('50/50'),
  seamColor: z.string().default('#FFFFFF'),
  seamGlow: z.string().default('0 0 16px rgba(255, 255, 255, 0.95), 0 0 4px #FFFFFF, 0 4px 10px rgba(0, 0, 0, 0.6)'),
  seamThickness: z.number().default(4),
  captionX: z.number().default(540),
  captionY: z.number().default(960),
  narratorTagY: z.number().default(850),
  narratorTagColor: z.string().default('#00F0FF'),
});

export const HookCardSchema = z.object({
  enabled: z.boolean().default(false),
  text: z.string().default(''),
  bgColor: z.string().default('#FFFFFF'),
  textColor: z.string().default('#09090B'),
  borderRadius: z.number().default(20),
  fontSize: z.number().default(42),
  x: z.number().optional(),
  y: z.number().optional(),
  maxWidth: z.number().optional(),
  durationSec: z.number().default(4.0),
});

export const PreEffectSchema = z.object({
  enabled: z.boolean().default(false),
  preset: z.string().default('none'),
  durationSec: z.number().default(1.5),
  sourceOffsetSec: z.number().default(0),
  zoomFrom: z.number().default(1.05),
  zoomTo: z.number().default(1.24),
  hookText: z.string().default(''),
  sfx: z.string().default(''),
});

export const ModeSchema = z.enum([
  'stream_clip',
  'npc_chaos',
  'faceless_guide',
  'comparison_split',
]);

export const StoryBeatWordSchema = z.object({
  word: z.string(),
  start: z.number(),
  end: z.number(),
});

export const StoryBeatSchema = z.object({
  id: z.string(),
  role: z.string(),
  line: z.string(),
  ttsAudio: z.string().optional(),
  ttsDurationSec: z.number().default(2.0),
  sourceSrc: z.string().optional(),
  sourceStart: z.number().default(0),
  sourceEnd: z.number().default(0),
  words: z.array(StoryBeatWordSchema).optional(),
});

export const ComparisonConfigSchema = z.object({
  topLabel: z.string().default('CLIP A'),
  bottomLabel: z.string().default('CLIP B'),
  topSrc: z.string(),
  bottomSrc: z.string(),
  audioSource: z.enum(['top', 'bottom', 'both', 'tts']).default('top'),
  ttsAudio: z.string().optional(),
});

export const TextStyleSchema = z.object({
  baseColor: z.string().default('#FFFFFF'),
  highlightColor: z.string().default('#FFD400'),
  effect: z.enum(['normal', 'shiny']).default('normal'),
});

export const BackdropSchema = z.object({
  mode: z.enum(['full_bleed_blur', 'solid_black']).default('full_bleed_blur'),
  blurPx: z.number().default(32),
  brightness: z.number().default(0.45),
  scale: z.number().default(1.22),
});

export const BrandingConfigSchema = z.object({
  gameBadge: z.string().default('GTA 6'),
  gameBadgeColor: z.string().default('#FF66C4'),
  watermark: z.string().default('CLIPHAVOC'),
  hideLogos: z.boolean().default(false),
});

export const PacingConfigSchema = z.object({
  trimDeadAir: z.boolean().default(true),
  sfxIntensity: z.string().default('high'),
  maxSfxCues: z.number().default(5),
  climaxFreezeEmoji: z.string().default('💀'),
});

export const StyleConfigSchema = z.object({
  name: z.string().default('reach_zero_logo'),
  caption_style: z.string().optional().default('reach_default'),
  description: z.string().optional().default(''),
  typography: TypographyConfigSchema.optional(),
  layout: LayoutConfigSchema.optional(),
  branding: BrandingConfigSchema.optional(),
  pacing: PacingConfigSchema.optional(),
});

export const ClipManifestSchema = z.object({
  videoSrc: z.string().default('job/source_clip.mp4'),
  topVideoSrc: z.string().optional().default(''),
  bottomVideoSrc: z.string().optional().default(''),
  durationSec: z.number().default(30),
  fps: z.number().default(60),
  gameBadge: z.string().default('GTA 6'),
  watermark: z.string().default('CLIPHAVOC'),
  facecamCrop: CropSchema.nullable().optional().default({ x: 0.0, y: 0.0, w: 0.25, h: 0.28, xPct: 0.0, yPct: 0.0, wPct: 0.25, hPct: 0.28 }),
  faceSizePercent: z.number().min(10).max(90).optional(),
  facePosition: z.enum(['top', 'bottom']).optional().default('top'),
  gameplayCrop: CropSchema.default({ x: 0.22, y: 0.0, w: 0.56, h: 1.0, xPct: 0.22, yPct: 0.0, wPct: 0.56, hPct: 1.0 }),
  words: z.array(WordSchema).default([]),
  narratorTags: z.array(NarratorTagSchema).default([]),
  impacts: z.array(ImpactSchema).default([]),
  sfxCues: z.array(SfxCueSchema).default([]),
  layoutRanges: z.array(LayoutRangeSchema).default([]),
  styleConfig: StyleConfigSchema.optional(),
  climaxFreeze: ClimaxFreezeSchema.default({ enabled: false, startTime: 0, emoji: '😂' }),
  bgmSrc: z.string().optional().default(''),
  bgmVolume: z.number().default(0.055),
  campaign: z.string().default(''),
  hideLogos: z.boolean().default(false),
  showSafeZones: z.boolean().optional().default(false),
  layoutPreset: z.string().optional().default('split_50_50'),
  textStyle: TextStyleSchema.optional().default({
    baseColor: '#FFFFFF',
    highlightColor: '#FFD400',
    effect: 'normal',
  }),
  hookCard: HookCardSchema.optional().nullable(),
  backdrop: BackdropSchema.optional().nullable(),
  preEffect: PreEffectSchema.optional().default({
    enabled: false,
    preset: 'none',
    durationSec: 1.5,
    sourceOffsetSec: 0,
    zoomFrom: 1.05,
    zoomTo: 1.24,
    hookText: '',
    sfx: '',
  }),
  mode: ModeSchema.optional().default('stream_clip'),
  status: z.enum(['draft', 'exported']).optional(),
  sourceClipPath: z.string().optional(),
  sourceFramePath: z.string().optional(),
  sourceDurationSec: z.number().min(0).optional(),
  padBeforeSec: z.number().min(0).optional(),
  padAfterSec: z.number().min(0).optional(),
  trimStartSec: z.number().min(0).optional(),
  trimEndSec: z.number().min(0).optional(),
  segments: z
    .array(
      z.object({
        id: z.string(),
        start: z.number().min(0),
        end: z.number().min(0),
      })
    )
    .optional(),
  viralScore: z.number().min(0).max(99).optional(),
  scoreBreakdown: z
    .object({
      hook: z.number().min(0).max(100),
      engagement: z.number().min(0).max(100),
      value: z.number().min(0).max(100),
      shareability: z.number().min(0).max(100),
    })
    .optional(),
  momentFeatures: z.record(z.string(), z.number()).optional(),
  userRating: z.number().min(1).max(5).optional(),
  pacingMode: z.enum(['raw', 'normal', 'tight']).optional(),
  playbackSpeed: z.number().min(0.5).max(2.0).optional(),
  storyBeats: z.array(StoryBeatSchema).optional(),
  comparison: ComparisonConfigSchema.optional().nullable(),
});

export type ClipManifest = z.infer<typeof ClipManifestSchema>;
export type TextStyle = z.infer<typeof TextStyleSchema>;
export type PreEffect = z.infer<typeof PreEffectSchema>;
export type Mode = z.infer<typeof ModeSchema>;
export type StoryBeat = z.infer<typeof StoryBeatSchema>;
export type StoryBeatWord = z.infer<typeof StoryBeatWordSchema>;
export type ComparisonConfig = z.infer<typeof ComparisonConfigSchema>;
export type Word = z.infer<typeof WordSchema>;
export type Impact = z.infer<typeof ImpactSchema>;
export type SfxCue = z.infer<typeof SfxCueSchema>;
export type StyleConfig = z.infer<typeof StyleConfigSchema>;
export type LayoutRange = z.infer<typeof LayoutRangeSchema>;
export type Crop = z.infer<typeof CropSchema>;
export type HookCard = z.infer<typeof HookCardSchema>;
export type Backdrop = z.infer<typeof BackdropSchema>;
