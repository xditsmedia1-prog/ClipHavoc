import React from 'react';
import { Freeze } from 'remotion';
import { z } from 'zod';
import { ClipManifestSchema, ClipManifest } from './types';
import { ClipHavocShort } from './ClipHavocShort';
import { SAFE } from './theme';

export const ReviewSheetPropsSchema = z.union([
  ClipManifestSchema,
  z.object({
    manifest: ClipManifestSchema,
    frameTimes: z.array(z.number()).optional(),
  }),
]);

export type ReviewSheetProps = z.infer<typeof ReviewSheetPropsSchema>;

export const SafeZoneOverlay: React.FC = () => {
  const safeLeft = SAFE.left;
  const safeTop = SAFE.top;
  const safeWidth = 1080 - SAFE.left - SAFE.right;
  const safeHeight = 1920 - SAFE.top - SAFE.bottom;

  return (
    <div
      style={{
        position: 'absolute',
        top: 0,
        left: 0,
        width: 1080,
        height: 1920,
        pointerEvents: 'none',
        zIndex: 100,
      }}
    >
      {/* Dashed Safe Box */}
      <div
        style={{
          position: 'absolute',
          top: safeTop,
          left: safeLeft,
          width: safeWidth,
          height: safeHeight,
          border: '3px dashed #00F0FF',
          boxSizing: 'border-box',
          boxShadow: '0 0 12px rgba(0, 240, 255, 0.4)',
        }}
      >
        <div
          style={{
            position: 'absolute',
            top: 8,
            left: 12,
            backgroundColor: 'rgba(0, 240, 255, 0.25)',
            color: '#00F0FF',
            padding: '2px 8px',
            borderRadius: 4,
            fontSize: 22,
            fontFamily: 'sans-serif',
            fontWeight: 800,
            letterSpacing: '1px',
          }}
        >
          SAFE BOUNDS ({safeWidth}x{safeHeight})
        </div>
      </div>

      {/* Top Header Exclusion Zone */}
      <div
        style={{
          position: 'absolute',
          top: 0,
          left: 0,
          width: 1080,
          height: safeTop,
          backgroundColor: 'rgba(255, 50, 50, 0.12)',
          borderBottom: '2px dashed rgba(255, 50, 50, 0.7)',
        }}
      >
        <span
          style={{
            position: 'absolute',
            bottom: 6,
            left: 16,
            color: '#FF6666',
            fontSize: 20,
            fontFamily: 'sans-serif',
            fontWeight: 700,
          }}
        >
          TOP SYSTEM SAFE (288px)
        </span>
      </div>

      {/* Bottom Platform UI Exclusion Zone */}
      <div
        style={{
          position: 'absolute',
          bottom: 0,
          left: 0,
          width: 1080,
          height: SAFE.bottom,
          backgroundColor: 'rgba(255, 50, 50, 0.12)',
          borderTop: '2px dashed rgba(255, 50, 50, 0.7)',
        }}
      >
        <span
          style={{
            position: 'absolute',
            top: 6,
            left: 16,
            color: '#FF6666',
            fontSize: 20,
            fontFamily: 'sans-serif',
            fontWeight: 700,
          }}
        >
          BOTTOM CAPTION/SOUND UI (672px)
        </span>
      </div>

      {/* Right Interaction Rail Exclusion Zone */}
      <div
        style={{
          position: 'absolute',
          top: safeTop,
          right: 0,
          width: SAFE.right,
          height: safeHeight,
          backgroundColor: 'rgba(255, 200, 0, 0.12)',
          borderLeft: '2px dashed rgba(255, 200, 0, 0.7)',
        }}
      >
        <span
          style={{
            position: 'absolute',
            top: 16,
            right: 8,
            color: '#FFDD44',
            fontSize: 18,
            fontFamily: 'sans-serif',
            fontWeight: 700,
            writingMode: 'vertical-rl',
          }}
        >
          RIGHT ACTION RAIL (192px)
        </span>
      </div>
    </div>
  );
};

export const ReviewSheet: React.FC<ReviewSheetProps> = (props) => {
  const isDirectManifest = 'videoSrc' in props && Array.isArray((props as any).words);
  const manifest: ClipManifest = isDirectManifest
    ? (props as unknown as ClipManifest)
    : ((props as any).manifest || (props as unknown as ClipManifest));
  const frameTimes = ('frameTimes' in props && Array.isArray((props as any).frameTimes))
    ? (props as any).frameTimes
    : undefined;
  const dur = manifest.durationSec || 30;
  const fps = manifest.fps || 60;

  // Default 5 key sample times: Hook, Early, Mid, Climax, Late
  const defaultTimes = [
    { label: 'HOOK (1.0s)', time: Math.min(1.0, dur * 0.05) },
    { label: 'EARLY SETUP', time: Math.min(dur * 0.25, dur - 1.0) },
    { label: 'MID-CLIP CONFLICT', time: Math.min(dur * 0.5, dur - 1.0) },
    { label: 'CLIMAX REACTION', time: Math.min(dur * 0.78, dur - 0.5) },
    { label: 'OUTRO / LATE', time: Math.min(dur * 0.94, dur - 0.2) },
  ];

  const timesToRender: Array<{ label: string; time: number }> =
    frameTimes && Array.isArray(frameTimes) && frameTimes.length > 0
      ? frameTimes.map((t: number, idx: number) => ({ label: `FRAME ${idx + 1} (${t.toFixed(1)}s)`, time: t }))
      : defaultTimes;

  // Review Sheet Canvas: 1920x1080 with dark backdrop
  // Dynamically calculate card scale so all 5 cards fit completely inside 1920px width
  const numCards = 5;
  const paddingX = 28;
  const gap = 16;
  const availableW = 1920 - paddingX * 2 - gap * (numCards - 1); // 1800px
  const cardW = Math.floor(availableW / numCards); // 360px
  const cardScale = cardW / 1080; // 0.3333333333333333
  const cardH = Math.round(1920 * cardScale); // 640px

  return (
    <div
      style={{
        width: 1920,
        height: 1080,
        backgroundColor: '#090B10',
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: 'center',
        padding: `24px ${paddingX}px`,
        boxSizing: 'border-box',
        fontFamily: 'sans-serif',
      }}
    >
      {/* Header bar */}
      <div
        style={{
          width: '100%',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: 16,
          borderBottom: '1px solid rgba(255, 255, 255, 0.15)',
          paddingBottom: 10,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
          <span style={{ color: '#00F0FF', fontSize: 24, fontWeight: 900, letterSpacing: '2px' }}>
            CLIPHAVOC REVIEW SHEET
          </span>
          <span style={{ color: '#94A3B8', fontSize: 16 }}>
            Preset: <b style={{ color: '#FFFFFF' }}>{manifest.styleConfig?.name || 'reach_zero_logo'}</b> | Layout: <b style={{ color: '#FFFFFF' }}>{manifest.layoutPreset || 'split_50_50'}</b> | Dur: {dur.toFixed(1)}s @ {fps}fps
          </span>
        </div>
        {manifest.showSafeZones ? (
          <div style={{ display: 'flex', gap: 18, fontSize: 14, color: '#CBD5E1' }}>
            <span style={{ color: '#00F0FF' }}>■ Cyan: 792x960 Safe Content</span>
            <span style={{ color: '#FF6666' }}>■ Red: Platform UI Exclusions</span>
            <span style={{ color: '#FFDD44' }}>■ Yellow: Right Action Rail</span>
          </div>
        ) : null}
      </div>

      {/* Frame Cards Row */}
      <div
        style={{
          width: '100%',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: `${gap}px`,
        }}
      >
        {timesToRender.slice(0, 5).map((item: { label: string; time: number }, idx: number) => {
          const sampleFrame = Math.max(0, Math.min(Math.round(dur * fps) - 1, Math.round(item.time * fps)));

          return (
            <div
              key={`sheet-card-${idx}`}
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: 8,
              }}
            >
              {/* Thumbnail Container */}
              <div
                style={{
                  width: cardW,
                  height: cardH,
                  borderRadius: 12,
                  overflow: 'hidden',
                  position: 'relative',
                  backgroundColor: '#000000',
                  boxShadow: '0 8px 24px rgba(0, 0, 0, 0.8), 0 0 0 1px rgba(255, 255, 255, 0.1)',
                }}
              >
                <div
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: 1080,
                    height: 1920,
                    transform: `scale(${cardScale})`,
                    transformOrigin: 'top left',
                  }}
                >
                  <ClipHavocShort
                    {...manifest}
                    overrideTime={item.time}
                    overrideFrame={sampleFrame}
                    startFrameOffset={sampleFrame}
                    showSafeZones={false}
                  />
                  {manifest.showSafeZones ? <SafeZoneOverlay /> : null}
                </div>
              </div>

              {/* Timestamp / Label */}
              <div
                style={{
                  backgroundColor: 'rgba(255, 255, 255, 0.08)',
                  padding: '4px 12px',
                  borderRadius: 6,
                  color: '#FFFFFF',
                  fontSize: 13,
                  fontWeight: 700,
                  letterSpacing: '0.5px',
                  border: '1px solid rgba(255, 255, 255, 0.12)',
                }}
              >
                {item.label}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
