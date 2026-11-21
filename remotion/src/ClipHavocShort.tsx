import React from 'react';
import {
  AbsoluteFill,
  interpolate,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
  Sequence,
  Freeze,
  OffthreadVideo,
} from 'remotion';
import { Video, Audio } from '@remotion/media';
import { ClipManifest } from './types';
import { loadFonts } from './fonts';
import { SAFE, PANE_W, PANE_H } from './theme';
import { getCaptionComponent } from './styles/captions';

// Ensure fonts are loaded with delayRender/continueRender safety
loadFonts();

export interface ClipHavocShortProps extends ClipManifest {
  overrideTime?: number;
  overrideFrame?: number;
  startFrameOffset?: number;
}

export const ClipHavocShort: React.FC<ClipHavocShortProps> = ({
  videoSrc = 'job/source_clip.mp4',
  topVideoSrc = '',
  bottomVideoSrc = '',
  durationSec = 30,
  fps = 60,
  gameBadge = 'GTA 6',
  watermark = 'CLIPHAVOC',
  facecamCrop = { xPct: 0.0, yPct: 0.0, wPct: 0.25, hPct: 0.28 },
  gameplayCrop = { xPct: 0.22, yPct: 0.0, wPct: 0.56, hPct: 1.0 },
  words = [],
  narratorTags = [],
  impacts = [],
  sfxCues = [],
  layoutRanges = [],
  styleConfig,
  climaxFreeze = { enabled: false, startTime: 0, emoji: '😂' },
  bgmSrc = '',
  bgmVolume = 0.055,
  campaign = '',
  hideLogos = false,
  showSafeZones = false,
  overrideTime,
  overrideFrame,
  startFrameOffset,
}) => {
  const currentFrameHook = useCurrentFrame();
  const width = 1080;
  const height = 1920;
  const frame = overrideFrame !== undefined ? overrideFrame : currentFrameHook;
  const currentTime = overrideTime !== undefined ? overrideTime : frame / fps;

  // In still preview mode (ReviewSheet), use OffthreadVideo with startFrom offset to seek exact frames.
  // In normal video rendering, keep Video from @remotion/media 100% untouched.
  const isStillMode = startFrameOffset !== undefined;
  const VideoComp: React.ComponentType<any> = isStillMode ? OffthreadVideo : Video;

  // 1. Resolve Style Configuration & Fallbacks
  const effectiveHideLogos =
    styleConfig?.branding?.hideLogos ?? (campaign.toLowerCase() === 'lacy' || hideLogos);
  const effectiveGameBadge = styleConfig?.branding?.gameBadge ?? gameBadge;
  const effectiveBadgeColor = styleConfig?.branding?.gameBadgeColor || '#FF66C4';
  const effectiveWatermark = styleConfig?.branding?.watermark ?? watermark;

  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";

  // Resolve active layout from layoutRanges or preset
  const activeRange = layoutRanges.find(
    (r) => r.start <= currentTime && currentTime <= r.end
  );
  const activeLayout = activeRange?.layout || styleConfig?.layout?.name || 'split_50_50';

  const isSplitLayout = activeLayout === 'split_50_50' || activeLayout === 'split_42_58';
  const splitSeamY = activeLayout === 'split_42_58' ? Math.round(height * 0.42) : 960;

  // Caption Y anchor: on the split seam for split layouts, or in the bottom safe band for fullscreen/pillarbox
  const defaultCaptionY = isSplitLayout ? splitSeamY : height - Math.round(SAFE.bottom * 0.7);
  const captionY = styleConfig?.layout?.captionY ?? defaultCaptionY;

  // Narrator tag Y anchor
  const narratorTagY = styleConfig?.layout?.narratorTagY ?? (captionY - 140);
  const narratorTagColor = styleConfig?.layout?.narratorTagColor || '#00F0FF';

  // Seam styling
  const seamColor = styleConfig?.layout?.seamColor || '#FFFFFF';
  const seamGlow =
    styleConfig?.layout?.seamGlow ||
    '0 0 16px rgba(255, 255, 255, 0.95), 0 0 4px #FFFFFF, 0 4px 10px rgba(0, 0, 0, 0.6)';
  const seamThickness = styleConfig?.layout?.seamThickness ?? 4;

  // Climax freeze detection (only when enabled with valid startTime)
  const isFrozen = Boolean(climaxFreeze?.enabled && climaxFreeze.startTime > 0 && currentTime >= climaxFreeze.startTime);

  // 2. Sidechain Audio Ducking & Volume Calculation
  let minBgmDuck = 1.0;
  let minGameplayDuck = 1.0;

  const hitTimes: number[] = [];
  for (const cue of sfxCues) {
    if (cue.time >= 0.5 && (cue.role === 'impact' || cue.role === 'comedy')) {
      hitTimes.push(cue.time);
    }
  }

  for (const ht of hitTimes) {
    const hitFrame = Math.round(ht * fps);
    const dist = Math.abs(frame - hitFrame);
    if (dist <= 18) {
      const bgmFactor = interpolate(dist, [0, 18], [0.25, 1.0], {
        extrapolateLeft: 'clamp',
        extrapolateRight: 'clamp',
      });
      minBgmDuck = Math.min(minBgmDuck, bgmFactor);

      const gpFactor = interpolate(dist, [0, 18], [0.82, 1.0], {
        extrapolateLeft: 'clamp',
        extrapolateRight: 'clamp',
      });
      minGameplayDuck = Math.min(minGameplayDuck, gpFactor);
    }
  }

  const currentBgmVolume = isFrozen ? 0 : bgmVolume * minBgmDuck;
  const currentGameplayVolume = minGameplayDuck;

  // 3. Steady Camera
  const facecamZoom = 1.0;

  // 4. Compute Cropping Geometry for 50/50 Split (1080x960 each pane)
  const paneW = PANE_W;
  const paneH = PANE_H;
  const srcW = 1920;
  const srcH = 1080;

  const fcCropW = Math.max(40, facecamCrop.wPct * srcW);
  const fcCropH = Math.max(40, facecamCrop.hPct * srcH);
  const fcScale = Math.max(paneW / fcCropW, paneH / fcCropH);
  const fcScaledW = srcW * fcScale;
  const fcScaledH = srcH * fcScale;
  const fcCenterSrcX = (facecamCrop.xPct + facecamCrop.wPct / 2) * fcScaledW;
  const fcCenterSrcY = (facecamCrop.yPct + facecamCrop.hPct / 2) * fcScaledH;
  const fcLeft = paneW / 2 - fcCenterSrcX;
  const fcTop = paneH / 2 - fcCenterSrcY;

  const gpCropW = Math.max(100, gameplayCrop.wPct * srcW);
  const gpCropH = Math.max(100, gameplayCrop.hPct * srcH);
  const gpScale = Math.max(paneW / gpCropW, paneH / gpCropH);
  const gpScaledW = srcW * gpScale;
  const gpScaledH = srcH * gpScale;
  const gpCenterSrcX = (gameplayCrop.xPct + gameplayCrop.wPct / 2) * gpScaledW;
  const gpCenterSrcY = (gameplayCrop.yPct + gameplayCrop.hPct / 2) * gpScaledH;
  const gpLeft = paneW / 2 - gpCenterSrcX;
  const gpTop = paneH / 2 - gpCenterSrcY;

  // Resolve caption component plugin
  const CaptionComponent = getCaptionComponent(styleConfig?.caption_style || styleConfig?.name);

  // Active narrator tag
  const activeNarratorTag = narratorTags.find(
    (t) => t.start <= currentTime && currentTime <= t.end
  );

  return (
    <AbsoluteFill
      style={{
        backgroundColor: '#000000',
        transform: 'none',
        transformOrigin: 'center center',
        overflow: 'hidden',
        fontFamily,
      }}
    >
      {/* ---------------- 1. AUDIO TRACKS ---------------- */}
      {bgmSrc && bgmSrc.trim() && bgmVolume > 0 && currentBgmVolume > 0 ? (
        <Audio src={staticFile(bgmSrc)} volume={currentBgmVolume} loop />
      ) : null}

      {/* Dynamic SFX Cues */}
      {sfxCues && sfxCues.length > 0
        ? sfxCues.map((cue, idx) => {
            const startF = Math.max(0, Math.round(cue.time * fps));
            const relFile = cue.sfxFile.startsWith('sfx/') ? cue.sfxFile : `sfx/${cue.sfxFile}`;
            return (
              <Sequence key={`sfx-cue-${idx}-${cue.time}`} from={startF} durationInFrames={120}>
                <Audio src={staticFile(relFile)} volume={cue.volume ?? 0.85} />
              </Sequence>
            );
          })
        : impacts
            .filter((imp) => imp.time >= 1.0)
            .map((imp, idx) => {
              const startF = Math.max(0, Math.round(imp.time * fps));
              const sfxFile =
                imp.type === 'scream_zoom'
                  ? 'sfx/impacts/sub_boom.wav'
                  : imp.type === 'flash_cut'
                  ? 'sfx/whooshes/whoosh.wav'
                  : 'sfx/impacts/sub_boom.wav';

              return (
                <Sequence key={`sfx-legacy-${idx}`} from={startF} durationInFrames={60}>
                  <Audio src={staticFile(sfxFile)} volume={0.85} />
                </Sequence>
              );
            })}

      {/* ---------------- 2. VIDEO PANELS (SPLIT, FULLSCREEN, OR BLURRED PILLARBOX) ---------------- */}
      <Freeze
        frame={Math.round((climaxFreeze?.startTime || 0) * fps)}
        active={Boolean(isFrozen)}
      >
        {isSplitLayout ? (
          <>
            {/* TOP PANE: TIGHT FACECAM ONLY (1080xsplitSeamY) */}
            <div
              style={{
                position: 'absolute',
                top: 0,
                left: 0,
                width: paneW,
                height: splitSeamY,
                overflow: 'hidden',
                backgroundColor: '#0A0A0A',
              }}
            >
              <div
                style={{
                  width: '100%',
                  height: '100%',
                  transform: `scale(${facecamZoom})`,
                  transformOrigin: 'center center',
                }}
              >
                {topVideoSrc && topVideoSrc.trim() ? (
                  <VideoComp
                    src={staticFile(topVideoSrc)}
                    volume={0}
                    trimBefore={startFrameOffset}
                    style={{
                      width: paneW,
                      height: splitSeamY,
                      objectFit: 'cover',
                    }}
                  />
                ) : (
                  <VideoComp
                    src={staticFile(videoSrc)}
                    volume={0}
                    trimBefore={startFrameOffset}
                    style={{
                      position: 'absolute',
                      left: `${fcLeft}px`,
                      top: `${fcTop}px`,
                      width: `${fcScaledW}px`,
                      height: `${fcScaledH}px`,
                      maxWidth: 'none',
                      maxHeight: 'none',
                      minWidth: 'none',
                      minHeight: 'none',
                      filter: 'contrast(1.06) saturate(1.08)',
                    }}
                  />
                )}
              </div>

              {/* Edge vignette on facecam pane */}
              <div
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  width: paneW,
                  height: splitSeamY,
                  background:
                    'radial-gradient(ellipse at center, rgba(0,0,0,0) 65%, rgba(0,0,0,0.28) 100%)',
                  pointerEvents: 'none',
                  zIndex: 5,
                }}
              />
            </div>

            {/* BOTTOM PANE: GAMEPLAY WITH SIDECHAIN DUCKING */}
            <div
              style={{
                position: 'absolute',
                top: splitSeamY,
                left: 0,
                width: paneW,
                height: height - splitSeamY,
                overflow: 'hidden',
                backgroundColor: '#050505',
              }}
            >
              {bottomVideoSrc && bottomVideoSrc.trim() ? (
                <VideoComp
                  src={staticFile(bottomVideoSrc)}
                  volume={currentGameplayVolume}
                  trimBefore={startFrameOffset}
                  style={{
                    width: paneW,
                    height: height - splitSeamY,
                    objectFit: 'cover',
                  }}
                />
              ) : (
                <VideoComp
                  src={staticFile(videoSrc)}
                  volume={currentGameplayVolume}
                  trimBefore={startFrameOffset}
                  style={{
                    position: 'absolute',
                    left: `${gpLeft}px`,
                    top: `${gpTop}px`,
                    width: `${gpScaledW}px`,
                    height: `${gpScaledH}px`,
                    maxWidth: 'none',
                    maxHeight: 'none',
                    minWidth: 'none',
                    minHeight: 'none',
                    filter: 'contrast(1.03) saturate(1.05)',
                  }}
                />
              )}
            </div>

            {/* Seam Dark Gradient & Divider Bar (zIndex 10 and 11 so captions at 25 sit cleanly above) */}
            <div
              style={{
                position: 'absolute',
                top: splitSeamY - 110,
                left: 0,
                width: paneW,
                height: 220,
                background:
                  'linear-gradient(to bottom, rgba(0,0,0,0) 0%, rgba(0,0,0,0.72) 50%, rgba(0,0,0,0) 100%)',
                zIndex: 10,
                pointerEvents: 'none',
              }}
            />

            <div
              style={{
                position: 'absolute',
                top: splitSeamY - Math.floor(seamThickness / 2),
                left: 0,
                width: paneW,
                height: seamThickness,
                backgroundColor: seamColor,
                boxShadow: seamGlow,
                zIndex: 11,
              }}
            />
          </>
        ) : activeLayout === 'blurred_pillarbox' ? (
          /* BLURRED PILLARBOX: 16:9 CONTENT OVER BLURRED 9:16 BED */
          <div style={{ position: 'absolute', top: 0, left: 0, width, height, overflow: 'hidden' }}>
            {/* Blurred Background */}
            <VideoComp
              src={staticFile(videoSrc)}
              volume={0}
              trimBefore={startFrameOffset}
              style={{
                position: 'absolute',
                top: 0,
                left: 0,
                width,
                height,
                objectFit: 'cover',
                filter: 'blur(24px) brightness(0.55)',
                transform: 'scale(1.1)',
              }}
            />
            {/* Foreground Center Video (height >= 42% = 806px) */}
            <div
              style={{
                position: 'absolute',
                top: '50%',
                left: 0,
                width,
                transform: 'translateY(-50%)',
                display: 'flex',
                justifyContent: 'center',
                alignItems: 'center',
                zIndex: 8,
              }}
            >
              <VideoComp
                src={staticFile(videoSrc)}
                volume={currentGameplayVolume}
                trimBefore={startFrameOffset}
                style={{
                  width: '100%',
                  maxHeight: Math.max(806, height * 0.42),
                  objectFit: 'contain',
                  boxShadow: '0 8px 32px rgba(0,0,0,0.85)',
                }}
              />
            </div>
          </div>
        ) : (
          /* FULLSCREEN */
          <div style={{ position: 'absolute', top: 0, left: 0, width, height, overflow: 'hidden' }}>
            <VideoComp
              src={staticFile(videoSrc)}
              volume={currentGameplayVolume}
              trimBefore={startFrameOffset}
              style={{
                width,
                height,
                objectFit: 'cover',
              }}
            />
          </div>
        )}
      </Freeze>

      {/* ---------------- 3. NARRATOR TAGS (ELECTRIC CYAN TYPEWRITER TEXT) ---------------- */}
      {activeNarratorTag && activeNarratorTag.text ? (
        <div
          style={{
            position: 'absolute',
            top: narratorTagY,
            left: 0,
            width: paneW,
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'center',
            zIndex: 30,
            pointerEvents: 'none',
          }}
        >
          <span
            style={{
              fontFamily,
              fontWeight: 900,
              fontSize: 38,
              color: narratorTagColor,
              textTransform: 'uppercase',
              letterSpacing: '0.04em',
              textShadow: `0 0 16px ${narratorTagColor}, 0 0 32px rgba(0, 240, 255, 0.6), 0 4px 12px rgba(0,0,0,0.95), -2px -2px 0 #000, 2px 2px 0 #000`,
            }}
          >
            {activeNarratorTag.text.replace(/^\*+|\*+$/g, '')}
          </span>
        </div>
      ) : null}

      {/* ---------------- 4. MODULAR CAPTION PLUGIN RENDERING ---------------- */}
      {!isFrozen && words.length > 0 ? (
        <CaptionComponent
          words={words}
          currentTime={currentTime}
          fps={fps}
          captionY={captionY}
          styleConfig={styleConfig}
          alphaSlotReveal={styleConfig?.typography?.alphaSlotReveal ?? false}
        />
      ) : null}

      {/* ---------------- 5. GAME BADGE (0.0s - 2.25s AT BOTTOM-CENTER) ---------------- */}
      {!effectiveHideLogos && Boolean(effectiveGameBadge && effectiveGameBadge.trim()) && currentTime <= 2.25 ? (
        <div
          style={{
            position: 'absolute',
            top: 1730,
            left: 0,
            width: paneW,
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'center',
            opacity: interpolate(currentTime, [1.9, 2.25], [1, 0], {
              extrapolateLeft: 'clamp',
              extrapolateRight: 'clamp',
            }),
            zIndex: 35,
            pointerEvents: 'none',
          }}
        >
          <span
            style={{
              fontFamily,
              fontWeight: 900,
              fontSize: 34,
              color: effectiveBadgeColor,
              letterSpacing: '3px',
              textTransform: 'uppercase',
              textShadow: `0 0 22px ${effectiveBadgeColor}, 0 0 44px rgba(255, 102, 196, 0.7), 0 4px 12px rgba(0,0,0,0.95)`,
            }}
          >
            {effectiveGameBadge}
          </span>
        </div>
      ) : null}

      {/* ---------------- 6. WATERMARK (LEFT-EDGE OF GAMEPLAY PANE) ---------------- */}
      {!effectiveHideLogos && Boolean(effectiveWatermark && effectiveWatermark.trim()) ? (
        <div
          style={{
            position: 'absolute',
            top: 1200,
            left: 34,
            zIndex: 30,
            pointerEvents: 'none',
          }}
        >
          <span
            style={{
              fontFamily,
              fontWeight: 900,
              fontSize: 22,
              color: '#FFFFFF',
              opacity: 0.35,
              letterSpacing: '2px',
              textTransform: 'uppercase',
              textShadow: '0 2px 8px rgba(0,0,0,0.8)',
            }}
          >
            {effectiveWatermark}
          </span>
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
