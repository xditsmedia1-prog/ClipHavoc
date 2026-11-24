import React from 'react';
import {
  AbsoluteFill,
  interpolate,
  staticFile,
  useCurrentFrame,
  Freeze,
  OffthreadVideo,
} from 'remotion';
import { Audio } from '@remotion/media';
import { PreEffect } from '../types';
import { AnchorConfig } from '../presets/layoutPresets';

export interface PreEffectProps {
  preEffect: PreEffect;
  videoSrc: string;
  fps: number;
  durationInFrames: number;
  hookAnchor: AnchorConfig;
  fontFamily: string;
  defaultHookText?: string;
}

export type PreEffectComponent = React.FC<PreEffectProps>;

export interface PreEffectDefinition {
  id: string;
  name: string;
  description: string;
  component: PreEffectComponent;
}

/**
 * Preset: none
 * Empty intro pass-through.
 */
const NoneEffect: React.FC<PreEffectProps> = () => null;

/**
 * Preset: bw_zoom_freeze (Cold Open)
 * Freezes the source video at sourceOffsetSec, zooms smoothly from zoomFrom to zoomTo,
 * applies high-contrast monochrome (grayscale(100%) contrast(1.18)), subtle dark vignette,
 * optional hook text overlay inside hookAnchor safe zone, and optional SFX cue.
 */
const BWZoomFreezeEffect: React.FC<PreEffectProps> = ({
  preEffect,
  videoSrc,
  fps,
  durationInFrames,
  hookAnchor,
  fontFamily,
  defaultHookText = '',
}) => {
  const frame = useCurrentFrame();
  const freezeFrame = Math.max(0, Math.round((preEffect.sourceOffsetSec || 0) * fps));
  const zoomFrom = preEffect.zoomFrom ?? 1.05;
  const zoomTo = preEffect.zoomTo ?? 1.24;

  const scale = interpolate(frame, [0, Math.max(1, durationInFrames)], [zoomFrom, zoomTo], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  const rawHook = preEffect.hookText?.trim() ? preEffect.hookText.trim() : (defaultHookText || '').trim();
  const displayHook = rawHook.replace(/^\*+|\*+$/g, '');

  const sfxPath = preEffect.sfx && preEffect.sfx.trim()
    ? (preEffect.sfx.startsWith('sfx/') ? preEffect.sfx : `sfx/${preEffect.sfx}`)
    : '';

  const innerVideo = React.createElement(
    'div',
    {
      style: {
        position: 'absolute',
        top: 0,
        left: 0,
        width: '100%',
        height: '100%',
        transform: `scale(${scale})`,
        transformOrigin: 'center center',
        filter: 'grayscale(100%) contrast(1.18)',
        overflow: 'hidden',
      },
    },
    React.createElement(OffthreadVideo, {
      src: staticFile(videoSrc),
      volume: 0,
      style: {
        width: '100%',
        height: '100%',
        objectFit: 'cover',
      },
    })
  );

  return React.createElement(
    AbsoluteFill,
    { style: { backgroundColor: '#000000', overflow: 'hidden' } },
    // 1. Optional SFX cue (fails silently if file missing or error)
    sfxPath
      ? React.createElement(Audio, {
          src: staticFile(sfxPath),
          onError: () => undefined,
        })
      : null,
    // 2. Frozen source video with scale zoom & monochrome
    React.createElement(Freeze, {
      frame: freezeFrame,
      children: innerVideo,
    }),
    // 3. Subtle dark vignette overlay
    React.createElement('div', {
      style: {
        position: 'absolute',
        inset: 0,
        background: 'radial-gradient(ellipse at center, rgba(0,0,0,0) 40%, rgba(0,0,0,0.72) 100%)',
        pointerEvents: 'none',
        zIndex: 5,
      },
    }),
    // 4. Optional Hook Text Overlay (positioned inside locked preset.hookAnchor safe zone)
    displayHook
      ? React.createElement(
          'div',
          {
            style: {
              position: 'absolute',
              left: 540,
              top: hookAnchor.topPx,
              transform: 'translate(-50%, -50%)',
              width: '100%',
              maxWidth: hookAnchor.maxWidthPx,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              zIndex: 10,
              pointerEvents: 'none',
              padding: '0 20px',
              boxSizing: 'border-box',
            },
          },
          React.createElement(
            'div',
            {
              style: {
                backgroundColor: '#FFFFFF',
                borderRadius: 20,
                padding: '16px 28px',
                boxShadow: '0 12px 36px rgba(0,0,0,0.65)',
                textAlign: 'center',
                maxWidth: '100%',
              },
            },
            React.createElement(
              'span',
              {
                style: {
                  fontFamily: fontFamily || "'Montserrat', sans-serif",
                  fontWeight: 900,
                  fontSize: 44,
                  color: '#09090B',
                  textTransform: 'uppercase',
                  letterSpacing: '-0.01em',
                  lineHeight: 1.15,
                  wordBreak: 'break-word',
                },
              },
              displayHook
            )
          )
        )
      : null
  );
};

/**
 * Extensible Pre-Effect Registry
 */
export const PRE_EFFECT_REGISTRY: Record<string, PreEffectDefinition> = {
  none: {
    id: 'none',
    name: 'None',
    description: 'No intro pre-effect',
    component: NoneEffect,
  },
  bw_zoom_freeze: {
    id: 'bw_zoom_freeze',
    name: 'B&W Zoom Freeze',
    description: 'Monochrome zoom on freeze frame with vignette and hook text',
    component: BWZoomFreezeEffect,
  },
};

export const getPreEffectDefinition = (presetId?: string): PreEffectDefinition => {
  if (presetId && PRE_EFFECT_REGISTRY[presetId]) {
    return PRE_EFFECT_REGISTRY[presetId];
  }
  return PRE_EFFECT_REGISTRY.none;
};
