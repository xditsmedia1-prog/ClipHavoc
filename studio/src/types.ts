import { ClipManifest, Word, StyleConfig, LayoutRange, Crop, HookCard, Backdrop, TextStyle, PreEffect } from '@remotion-src/types';
import { LayoutPresetId, LayoutPreset } from '@remotion-src/presets/layoutPresets';

export interface ProjectSummary {
  id: string;
  title: string;
  streamer: string;
  duration: number;
  fps: number;
  preset: string;
  words_count: number;
  sheet_url: string | null;
  video_url: string | null;
  has_sheet: boolean;
  has_video: boolean;
  audio_qa: AudioQA | null;
  modified_at: string;
  modified_timestamp: number;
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

export interface PresetItem {
  id: string;
  name: string;
  caption_style: string;
  description: string;
  config: StyleConfig;
}

export interface JobEvent {
  job_id: string;
  action: string;
  stage: 'ingest' | 'transcribe' | 'direct' | 'cut' | 'render' | 'master';
  progress: number;
  frame: number;
  total_frames: number;
  eta: string;
  log: string;
  done: boolean;
  error?: string | null;
  qa_result?: AudioQA | null;
  output_video?: string | null;
  sheet_url?: string | null;
}

export type { ClipManifest, Word, StyleConfig, LayoutRange, Crop, HookCard, Backdrop, TextStyle, PreEffect, LayoutPresetId, LayoutPreset };
