import React from 'react';
import { Composition, Still } from 'remotion';
import { ClipHavocShort } from './ClipHavocShort';
import { ReviewSheet, ReviewSheetPropsSchema, ReviewSheetProps } from './ReviewSheet';
import { ClipManifestSchema, ClipManifest } from './types';

const defaultManifest: ClipManifest = {
  videoSrc: 'job/source_clip.mp4',
  topVideoSrc: '',
  bottomVideoSrc: '',
  durationSec: 30,
  fps: 60,
  gameBadge: 'GTA 6',
  watermark: 'CLIPHAVOC',
  facecamCrop: { x: 0.0, y: 0.0, w: 0.25, h: 0.28, xPct: 0.0, yPct: 0.0, wPct: 0.25, hPct: 0.28 },
  faceSizePercent: 50,
  facePosition: 'top',
  gameplayCrop: { x: 0.22, y: 0.0, w: 0.56, h: 1.0, xPct: 0.22, yPct: 0.0, wPct: 0.56, hPct: 1.0 },
  words: [
    { text: 'BRO', start: 0.15, end: 0.45, style: 'normal' },
    { text: 'LOOK', start: 0.5, end: 0.9, style: 'normal' },
    { text: 'AT', start: 0.95, end: 1.1, style: 'normal' },
    { text: 'THAT', start: 1.15, end: 1.5, style: 'scream' },
  ],
  narratorTags: [],
  impacts: [],
  sfxCues: [],
  layoutRanges: [
    { start: 0.0, end: 30.0, layout: 'split_50_50', content: [0.0, 1.0] }
  ],
  climaxFreeze: { enabled: false, startTime: 0, emoji: '😂' },
  bgmSrc: '',
  bgmVolume: 0.055,
  campaign: '',
  hideLogos: false,
  showSafeZones: false,
  layoutPreset: 'split_50_50',
  textStyle: {
    baseColor: '#FFFFFF',
    highlightColor: '#FFD400',
    effect: 'normal',
  },
  preEffect: {
    enabled: false,
    preset: 'none',
    durationSec: 1.5,
    sourceOffsetSec: 0,
    zoomFrom: 1.05,
    zoomTo: 1.24,
    hookText: '',
    sfx: '',
  },
  mode: 'stream_clip',
};

export const Root: React.FC = () => {
  return (
    <>
      <Composition<any, any>
        id="ClipHavocShort"
        component={ClipHavocShort}
        width={1080}
        height={1920}
        fps={60}
        durationInFrames={1800}
        schema={ClipManifestSchema}
        defaultProps={defaultManifest}
        calculateMetadata={async ({ props }) => {
          const m = props as Partial<ClipManifest>;
          let durSec = m?.durationSec ?? 30;
          if (m?.mode === 'faceless_guide' && m?.storyBeats && m.storyBeats.length > 0) {
            const beatsDur = m.storyBeats.reduce((acc, b) => acc + (b.ttsDurationSec || 0), 0);
            if (beatsDur > 0) {
              durSec = beatsDur;
            }
          }
          const fpsVal = m?.fps ?? 60;
          let totalFrames = Math.max(60, Math.round(durSec * fpsVal));
          if (m?.preEffect?.enabled && m?.preEffect?.preset && m?.preEffect.preset !== 'none') {
            const preEffectFrames = Math.round((m.preEffect.durationSec ?? 1.5) * fpsVal);
            totalFrames += preEffectFrames;
          }
          return {
            durationInFrames: totalFrames,
            fps: fpsVal,
            width: 1080,
            height: 1920,
          };
        }}
      />
      <Composition<any, any>
        id="ReviewSheet"
        component={ReviewSheet}
        width={1920}
        height={1080}
        fps={60}
        durationInFrames={1}
        schema={ReviewSheetPropsSchema}
        defaultProps={defaultManifest}
      />
    </>
  );
};
