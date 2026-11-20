import React from 'react';
import { Composition } from 'remotion';
import { loadFont } from '@remotion/google-fonts/Montserrat';
import { ClipHavocShort } from './ClipHavocShort';
import { ClipManifestSchema, ClipManifest } from './types';

// Load Montserrat 900 Normal + Italic fonts
loadFont('normal', { weights: ['900'] });
loadFont('italic', { weights: ['900'] });

const defaultManifest: ClipManifest = {
  videoSrc: 'job/source_clip.mp4',
  topVideoSrc: '',
  bottomVideoSrc: '',
  durationSec: 30,
  fps: 60,
  gameBadge: 'GTA 6',
  watermark: 'CLIPHAVOC',
  facecamCrop: { xPct: 0.0, yPct: 0.0, wPct: 0.25, hPct: 0.28 },
  gameplayCrop: { xPct: 0.22, yPct: 0.0, wPct: 0.56, hPct: 1.0 },
  words: [
    { text: 'BRO', start: 0.15, end: 0.45, style: 'normal' },
    { text: 'CAR!!!', start: 1.15, end: 1.6, style: 'scream' },
    { text: 'SH*T', start: 2.1, end: 2.5, style: 'profanity' },
  ],
  narratorTags: [],
  impacts: [
    { time: 1.15, type: 'scream_zoom' },
    { time: 2.1, type: 'micro_shake' },
  ],
  sfxCues: [],
  climaxFreeze: { enabled: true, startTime: 28.5, emoji: '😂' },
  bgmSrc: 'job/bgm.wav',
  bgmVolume: 0.09,
  campaign: '',
  hideLogos: false,
};

export const Root: React.FC = () => {
  return (
    <Composition
      id="ClipHavocShort"
      component={ClipHavocShort}
      width={1080}
      height={1920}
      fps={60}
      durationInFrames={1800}
      schema={ClipManifestSchema}
      defaultProps={defaultManifest}
      calculateMetadata={async ({ props }) => {
        const durSec = props?.durationSec ?? 30;
        const fpsVal = props?.fps ?? 60;
        const totalFrames = Math.max(60, Math.round(durSec * fpsVal));
        return {
          durationInFrames: totalFrames,
          fps: fpsVal,
          width: 1080,
          height: 1920,
        };
      }}
    />
  );
};
