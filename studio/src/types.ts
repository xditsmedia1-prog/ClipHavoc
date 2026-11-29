export type StudioView = 'create' | 'queue' | 'editor' | 'live' | 'publish';

export type ModeId = 'stream_clip' | 'npc_chaos' | 'faceless_guide' | 'comparison_split';

export type QualityPresetId = 'fast' | 'balanced' | 'best';

export type CaptionStyleId =
  | 'viral_pop'
  | 'gaming_hype'
  | 'glow_pill'
  | 'reach_zero_logo'
  | 'minimal_bar'
  | 'clean_authority';

export type LayoutPresetId = 'split_50_50' | 'split_30_70' | 'full_game' | 'blurred';

export type PacingModeId = 'raw' | 'normal' | 'tight';

export interface CropBox {
  x: number;
  y: number;
  w: number;
  h: number;
  xPct?: number;
  yPct?: number;
  wPct?: number;
  hPct?: number;
}

export interface Word {
  text: string;
  word?: string;
  start: number;
  end: number;
  style?: 'normal' | 'scream' | 'profanity';
}

export interface ClipSegment {
  id: string;
  start: number;
  end: number;
}

export interface FilmstripFrame {
  time: number;
  url: string;
}

export interface FilmstripResponse {
  ok: boolean;
  durationSec: number;
  cached?: boolean;
  frames: FilmstripFrame[];
}

export interface AudioQA {
  integrated_lufs: number;
  true_peak_dbtp: number;
  lra_lu: number;
  clipped_samples: number;
  status: 'PASS' | 'WARN';
  warnings: string[];
  qa_line: string;
}

export interface HealthSnapshot {
  ok: boolean;
  ffmpeg: { ok: boolean; path: string; version: string };
  h264_nvenc: { ok: boolean; encoder: string };
  remotion_node: {
    ok: boolean;
    node_path: string;
    npx_path: string;
    node_version: string;
    remotion_ready: boolean;
  };
  qwen3_tts: {
    ok: boolean;
    python_path: string;
    python_exists: boolean;
    d_cache_exists: boolean;
    cuda_available: boolean;
    voice_ref_exists: boolean;
    voice_ref_path: string;
  };
  llm: {
    ok: boolean;
    provider: string;
    model: string;
    configured: {
      gemini: boolean;
      groq: boolean;
      openai?: boolean;
      ollama: boolean;
    };
  };
  workspace_drive?: string;
  workspace_free_gb?: number;
  cache_drive?: string;
  cache_free_gb?: number;
  disk: Record<
    string,
    {
      exists: boolean;
      free_gb: number;
      total_gb: number;
      free_bytes: number;
    }
  >;
  timestamp: number;
}

export interface JobRecord {
  id: string;
  job_id: string;
  lane: 'pipeline' | 'reexport';
  action: string;
  mode: string;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted';
  stage: string;
  progress: number;
  frame: number;
  total_frames: number;
  eta: string;
  log_tail: string[];
  last_log: string;
  error?: string | null;
  done: boolean;
  coalesced?: boolean;
  output_video?: string | null;
  sheet_url?: string | null;
  clip_id?: string | null;
  qa_result?: AudioQA | null;
  payload?: Record<string, any>;
  result?: Record<string, any>;
  created_at: number;
  started_at?: number | null;
  updated_at: number;
  finished_at?: number | null;
}

export interface ClipSummary {
  id: string;
  clip_id: string;
  status: 'draft' | 'exported';
  title: string;
  mode: ModeId | string;
  duration: number;
  source_duration_sec?: number;
  pad_before_sec?: number;
  pad_after_sec?: number;
  fps: number;
  caption_style: string;
  layout_preset: string;
  face_size_percent: number;
  trim_start_sec: number;
  trim_end_sec: number;
  segments?: ClipSegment[];
  pacing_mode: PacingModeId;
  playback_speed: number;
  caption_route?: string;
  detected_language?: string;
  words_count: number;
  video_url: string | null;
  sheet_url: string | null;
  source_frame_url: string;
  has_mp4: boolean;
  has_video: boolean;
  has_sheet: boolean;
  has_source_frame: boolean;
  has_transcript: boolean;
  has_cached_source: boolean;
  disk_bytes?: number;
  disk_mb?: number;
  raw_shared?: boolean;
  unreferenced_raw_mb?: number;
  audio_qa: AudioQA | null;
  game_badge: string;
  viral_score?: number | null;
  score_breakdown?: { hook: number; engagement: number; value: number; shareability: number } | null;
  user_rating?: number | null;
  modified_at: string;
  modified_timestamp: number;
}

export interface ClipManifest {
  status?: 'draft' | 'exported';
  audioQa?: AudioQA | null;
  captionRoute?: string;
  detectedLanguage?: string;
  videoSrc?: string;
  topVideoSrc?: string;
  bottomVideoSrc?: string;
  sourceClipPath?: string;
  sourceFramePath?: string;
  durationSec: number;
  sourceDurationSec?: number;
  padBeforeSec?: number;
  padAfterSec?: number;
  fps?: number;
  trimStartSec?: number;
  trimEndSec?: number;
  segments?: ClipSegment[];
  pacingMode?: PacingModeId;
  playbackSpeed?: number;
  gameBadge?: string;
  watermark?: string;
  facecamCrop?: CropBox | null;
  faceSizePercent?: number;
  facePosition?: 'top' | 'bottom';
  gameplayCrop?: CropBox;
  words: Word[];
  layoutPreset?: string;
  mode?: ModeId | string;
  textStyle?: {
    baseColor?: string;
    highlightColor?: string;
    effect?: 'normal' | 'shiny';
  };
  hookCard?: {
    enabled: boolean;
    text: string;
    durationSec?: number;
  } | null;
  preEffect?: {
    enabled: boolean;
    preset: string;
    hookText?: string;
  };
  comparison?: {
    topLabel?: string;
    bottomLabel?: string;
    topSrc?: string;
    bottomSrc?: string;
    audioSource?: string;
  } | null;
  viralScore?: number | null;
  scoreBreakdown?: { hook: number; engagement: number; value: number; shareability: number } | null;
  momentFeatures?: Record<string, number> | null;
  userRating?: number | null;
  styleConfig?: {
    name?: string;
    caption_style?: string;
    layout?: { name?: string };
    typography?: Record<string, any>;
    branding?: Record<string, any>;
  };
}

export interface ClipDetail {
  ok: boolean;
  available: boolean;
  clip_id: string;
  manifest: ClipManifest | null;
  summary: ClipSummary | null;
  glossary: Record<string, string>;
}

export interface CreatorProfile {
  name: string;
  handle?: string;
  region?: string;
  spoken_language?: string;
  facecam_crop?: CropBox;
  gameplay_crop?: CropBox;
  faceSizePercent?: number;
  facePosition?: 'top' | 'bottom';
  default_layout?: string;
}

export interface CreateFeatureFlags {
  hinglish_captions: boolean;
  ai_spelling_fix: boolean;
  clean_endings: boolean;
  game_aware: boolean;
  most_replayed: boolean;
}

export interface CreateJobPayload {
  mode: ModeId;
  input_source: string;
  preset: LayoutPresetId;
  caption_style: CaptionStyleId;
  quality_preset: QualityPresetId;
  features: CreateFeatureFlags;
  prepare_only?: boolean;
  clip_count?: number;
  streamer?: string;
  hook_text?: string;
  game_badge?: string;
  start?: number;
  end?: number;
  window_sec?: number;
  clip_b?: string;
  start_b?: number;
  end_b?: number;
  label_a?: string;
  label_b?: string;
  audio_source?: 'top' | 'bottom' | 'both' | 'tts';
  topic?: string;
  words_to_avoid?: string;
  spoken_language?: 'auto' | 'en' | 'hinglish' | string;
  cookies_from_browser?: string;
  tts_engine?: string;
  voice_ref?: string;
  voice_ref_text?: string;
  qwen_model?: string;
  bgm?: string;
  no_sfx?: boolean;
  render?: boolean;
  review_sheet?: boolean;
  intent_prompt?: string;
}

export interface StudioSettingsResponse {
  settings: {
    default_cookie_browser: string;
    words_to_avoid: string;
    default_tts_engine: string;
    default_voice_ref: string;
    default_voice_ref_text: string;
    default_qwen_model: string;
    default_llm_provider: string;
  };
  env: {
    GEMINI_API_KEY: { set: boolean; masked: string };
    GROQ_API_KEY: { set: boolean; masked: string };
    OPENAI_API_KEY?: { set: boolean; masked: string };
    YOUTUBE_API_KEY?: { set: boolean; masked: string };
    OLLAMA_BASE_URL: string;
    OLLAMA_MODEL: string;
    GROQ_MODEL: string;
    DIRECTOR_MODEL: string;
  };
  voices: string[];
  storage: {
    repo_root: string;
    output_shorts: string;
    output_tmp: string;
    qwen_python: string;
    ai_cache?: string;
    d_cache: string;
    workspace_drive?: string;
    workspace_free_gb?: number;
    cache_drive?: string;
    cache_free_gb?: number;
    disk: HealthSnapshot['disk'];
  };
}

export interface LiveStreamItem {
  video_id: string;
  title: string;
  channel: string;
  game_tag: string;
  viewers: number;
  viewers_is_concurrent?: boolean;
  thumbnail: string;
  url: string;
  started_at: string;
  is_live: boolean;
}

export interface WatchlistData {
  games: string[];
  custom_queries: string[];
  channels: Array<{ name: string; handle: string; game: string }>;
}

export interface LiveRadarResponse {
  ok: boolean;
  streams: LiveStreamItem[];
  last_updated: number;
  cache_hit: boolean;
  cache_age_sec: number;
  source: string;
  games: string[];
  custom_queries: string[];
  watchers?: Array<{
    watch_id: string;
    url: string;
    streamer: string;
    status: string;
    job_id?: string | null;
  }>;
}

export type PublishPlatformId = 'youtube' | 'instagram' | 'webhook';

export type PublishStatusId = 'draft' | 'scheduled' | 'uploading' | 'published' | 'dry_run_ok' | 'failed' | 'canceled';

export interface PublishAccountInfo {
  platform: PublishPlatformId;
  label: string;
  configured: boolean;
  connected: boolean;
  channel_title?: string;
  username?: string;
  send_mode?: string;
  fields: Record<string, any>;
}

export interface PublishAccountsResponse {
  accounts: Record<PublishPlatformId, PublishAccountInfo>;
  oauth_callback_url: string;
}

export interface PublishJobRecord {
  id: string;
  clip_id: string;
  video_path: string;
  platform: PublishPlatformId;
  status: PublishStatusId;
  title: string;
  caption: string;
  tags: string[];
  hashtags: string[];
  visibility: 'public' | 'unlisted' | 'private';
  include_shorts_tag: boolean;
  scheduled_at?: number | null;
  publish_at_iso?: string | null;
  minutes_between_posts: number;
  daily_post_limit: number;
  dry_run: boolean;
  published_url: string;
  remote_id: string;
  error?: string | null;
  created_at: number;
  updated_at: number;
  published_at?: number | null;
}

export interface PublishQueueResponse {
  jobs: PublishJobRecord[];
  scheduled_count: number;
  counts: Record<string, number>;
  published_24h: Record<string, number>;
}

export interface StorageSummary {
  ok: boolean;
  shorts_bytes: number;
  shorts_mb: number;
  tmp_bytes: number;
  tmp_mb: number;
  orphan_bytes: number;
  orphan_mb: number;
  orphan_count: number;
  workspace_drive?: string;
  workspace_free_bytes?: number;
  workspace_free_gb?: number;
  cache_drive?: string;
  cache_free_bytes?: number;
  cache_free_gb?: number;
  f_free_bytes: number;
  f_free_gb: number;
}

export interface BulkDeleteResponse {
  ok: boolean;
  deleted_clips: string[];
  skipped_active: string[];
  deleted_file_count: number;
  freed_bytes: number;
  freed_mb: number;
  errors: string[];
}

export interface PurgeOrphansResponse {
  ok: boolean;
  deleted_items: number;
  deleted_file_count: number;
  freed_bytes: number;
  freed_mb: number;
  errors: string[];
}
