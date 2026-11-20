import React from 'react';
import {
  AbsoluteFill,
  interpolate,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
  Sequence,
  Freeze
} from 'remotion';
import { Video, Audio } from '@remotion/media';
import { ClipManifest, Word, SfxCue } from './types';

export const ClipHavocShort: React.FC<ClipManifest> = ({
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
  styleConfig,
  climaxFreeze = { enabled: false, startTime: 0, emoji: '😂' },
  bgmSrc = '',
  bgmVolume = 0.055,
  campaign = '',
  hideLogos = false,
}) => {
  const frame = useCurrentFrame();
  const { width, height } = useVideoConfig();
  const currentTime = frame / fps;

  // 1. Resolve Style Configuration & Fallbacks
  const effectiveHideLogos =
    styleConfig?.branding?.hideLogos ?? (campaign.toLowerCase() === 'lacy' || hideLogos);
  const effectiveGameBadge = styleConfig?.branding?.gameBadge ?? gameBadge;
  const effectiveBadgeColor = styleConfig?.branding?.gameBadgeColor || '#FF66C4';
  const effectiveWatermark = styleConfig?.branding?.watermark ?? watermark;

  // Typography styling from preset
  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 82;
  const screamFontSize = styleConfig?.typography?.screamFontSize || 90;
  const activeWordColor = styleConfig?.typography?.activeWordColor || '#FFFFFF';
  const inactiveWordColor = styleConfig?.typography?.inactiveWordColor || '#FFFFFF';
  const screamColor = styleConfig?.typography?.screamColor || '#39FF14';
  const screamFontItalic = styleConfig?.typography?.screamFontItalic ?? true;
  const profanityColor = styleConfig?.typography?.profanityColor || '#FF3333';
  const bounceOnActive = styleConfig?.typography?.bounceOnActive ?? true;
  const strokeWidth = styleConfig?.typography?.strokeWidth ?? 3;

  const activeWordGlow =
    styleConfig?.typography?.activeWordGlow ||
    '0 0 20px rgba(255, 235, 59, 0.85), 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';
  const screamGlow =
    styleConfig?.typography?.screamGlow ||
    '0 0 28px #39FF14, 0 0 45px #FFE600, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';
  const profanityGlow =
    styleConfig?.typography?.profanityGlow ||
    '0 0 24px #FF0000, 0 0 44px rgba(255, 0, 0, 0.8), 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';
  const normalGlow =
    styleConfig?.typography?.normalGlow ||
    '0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';

  // Layout styling from preset
  const seamColor = styleConfig?.layout?.seamColor || '#FFFFFF';
  const seamGlow =
    styleConfig?.layout?.seamGlow ||
    '0 0 16px rgba(255, 255, 255, 0.95), 0 0 4px #FFFFFF, 0 4px 10px rgba(0, 0, 0, 0.6)';
  const seamThickness = styleConfig?.layout?.seamThickness ?? 4;
  const captionY = styleConfig?.layout?.captionY ?? 960;
  const narratorTagY = styleConfig?.layout?.narratorTagY ?? 850;
  const narratorTagColor = styleConfig?.layout?.narratorTagColor || '#00F0FF';

  // Climax freeze detection
  const isFrozen = climaxFreeze?.enabled && currentTime >= climaxFreeze.startTime;
  const freezeEmoji = climaxFreeze?.emoji || styleConfig?.pacing?.climaxFreezeEmoji || '💀';

  // 2. Sidechain Audio Ducking & Volume Calculation
  // Whenever an impact/comedy SFX cue hits, duck BGM down to ~25% and subtly dip gameplay audio (~82%) across an 18-frame window
  let minBgmDuck = 1.0;
  let minGameplayDuck = 1.0;

  const hitTimes: number[] = [];
  for (const cue of sfxCues) {
    if (cue.time >= 0.5 && (cue.role === 'impact' || cue.role === 'comedy')) {
      hitTimes.push(cue.time);
    }
  }
  for (const imp of impacts) {
    if (imp.time >= 1.0 && (imp.type === 'scream_zoom' || imp.type === 'micro_shake')) {
      if (!hitTimes.some((t) => Math.abs(t - imp.time) < 0.2)) {
        hitTimes.push(imp.time);
      }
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

  // 3. Micro-shakes, zooms, and flashes from active impacts (GUARD: Never fire before t = 1.0s)
  let shakeX = 0;
  let shakeY = 0;
  let shakeRot = 0;
  let zoomScale = 1.0;
  let flashOpacity = 0.0;
  let facecamZoom = 1.0;

  if (currentTime >= 1.0) {
    // Process legacy impacts
    for (const impact of impacts) {
      if (impact.time < 1.0) continue;
      const impactFrame = Math.round(impact.time * fps);
      const diff = frame - impactFrame;

      if (diff >= 0 && diff < 30) {
        if (impact.type === 'micro_shake' && diff < 24) {
          const decay = Math.max(0, 1 - diff / 18);
          shakeX += Math.sin(diff * 3.4) * 16 * decay;
          shakeY += Math.cos(diff * 4.2) * 14 * decay;
          shakeRot += Math.sin(diff * 2.6) * 1.8 * decay;
        } else if (impact.type === 'scream_zoom') {
          if (diff < 22) {
            const decay = Math.max(0, 1 - diff / 22);
            zoomScale = Math.max(zoomScale, 1.0 + 0.12 * decay);
            shakeX += Math.sin(diff * 5.0) * 8 * decay;
            shakeY += Math.cos(diff * 4.0) * 8 * decay;
          }
          const progress = diff / 30;
          const bounce = Math.sin((1 - progress) * (Math.PI / 2));
          facecamZoom = Math.max(facecamZoom, 1.0 + 0.07 * bounce);
        } else if (impact.type === 'flash_cut' && !effectiveHideLogos && diff < 24) {
          const decay = Math.max(0, 1 - diff / 12);
          flashOpacity = Math.max(flashOpacity, 0.9 * decay);
          zoomScale = Math.max(zoomScale, 1.0 + 0.06 * decay);
        }
      }
    }

    // Also trigger micro-shakes/scream zooms from sfxCues with role == 'impact'
    for (const cue of sfxCues) {
      if (cue.time < 1.0 || cue.role !== 'impact') continue;
      const cueFrame = Math.round(cue.time * fps);
      const diff = frame - cueFrame;
      if (diff >= 0 && diff < 24) {
        const decay = Math.max(0, 1 - diff / 22);
        zoomScale = Math.max(zoomScale, 1.0 + 0.10 * decay);
        shakeX += Math.sin(diff * 4.5) * 7 * decay;
        shakeY += Math.cos(diff * 3.8) * 7 * decay;
        const progress = diff / 26;
        const bounce = Math.sin((1 - progress) * (Math.PI / 2));
        facecamZoom = Math.max(facecamZoom, 1.0 + 0.06 * bounce);
      }
    }
  }

  // 4. Compute Cropping Geometry for 50/50 Split (1080x960 each pane)
  const paneW = 1080;
  const paneH = 960;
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

  // 5. Active Subtitle Words with Gap Protection & Punctuation-Aware Chunking
  // Splits on gaps > 0.35s, punctuation marks (. ? ! ,), or max 4 words per chunk
  const chunks = React.useMemo(() => {
    const result: Word[][] = [];
    let currentChunk: Word[] = [];

    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      if (currentChunk.length === 0) {
        currentChunk.push(w);
      } else {
        const prevWord = currentChunk[currentChunk.length - 1];
        const gap = w.start - prevWord.end;
        const endsPunct = /[.?!,]$/.test(prevWord.text.trim());
        if (gap > 0.35 || currentChunk.length >= 4 || (currentChunk.length >= 2 && endsPunct)) {
          result.push(currentChunk);
          currentChunk = [w];
        } else {
          currentChunk.push(w);
        }
      }
    }
    if (currentChunk.length > 0) {
      result.push(currentChunk);
    }
    return result;
  }, [words]);

  // Find active chunk strictly within [chunk.start, chunk.end + 0.15s]
  const activeChunk = React.useMemo(() => {
    return chunks.find((c) => {
      const chunkStart = c[0].start;
      const chunkEnd = c[c.length - 1].end;
      return currentTime >= chunkStart && currentTime <= chunkEnd + 0.15;
    });
  }, [chunks, currentTime]);

  const activeWordsToDisplay = activeChunk || [];

  // Narrator Tags
  const activeNarratorTag = narratorTags.find(
    (t) => t.start <= currentTime && currentTime <= t.end
  );

  return (
    <AbsoluteFill
      style={{
        backgroundColor: '#000000',
        transform:
          currentTime >= 1.0
            ? `translate(${shakeX}px, ${shakeY}px) rotate(${shakeRot}deg) scale(${zoomScale})`
            : 'none',
        transformOrigin: 'center center',
        overflow: 'hidden',
        fontFamily,
      }}
    >
      {/* ---------------- 1. AUDIO TRACKS ---------------- */}
      {/* Background Music with Sidechain Ducking */}
      {bgmSrc && bgmSrc.trim() && bgmVolume > 0 && currentBgmVolume > 0 ? (
        <Audio src={staticFile(bgmSrc)} volume={currentBgmVolume} loop />
      ) : null}

      {/* Dynamic SFX Cues from audio-aware catalog */}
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
        : // Fallback to legacy impacts
          impacts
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

      {/* ---------------- 2. 50/50 VIDEO PANELS ---------------- */}
      <Freeze
        frame={Math.round((climaxFreeze?.startTime || 0) * fps)}
        active={Boolean(isFrozen)}
      >
        {/* TOP PANE: TIGHT FACECAM ONLY (1080x960, y: 0..960) */}
        <div
          style={{
            position: 'absolute',
            top: 0,
            left: 0,
            width: paneW,
            height: paneH,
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
              <Video
                src={staticFile(topVideoSrc)}
                style={{
                  width: paneW,
                  height: paneH,
                  objectFit: 'cover',
                }}
              />
            ) : (
              <Video
                src={staticFile(videoSrc)}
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

          {/* Soft radial edge vignette on facecam pane (corners only) */}
          <div
            style={{
              position: 'absolute',
              top: 0,
              left: 0,
              width: paneW,
              height: paneH,
              background:
                'radial-gradient(ellipse at center, rgba(0,0,0,0) 65%, rgba(0,0,0,0.28) 100%)',
              pointerEvents: 'none',
              zIndex: 5,
            }}
          />
        </div>

        {/* BOTTOM PANE: GAMEPLAY WITH DYNAMIC SIDECHAIN VOLUME DUCKING (1080x960, y: 960..1920) */}
        <div
          style={{
            position: 'absolute',
            top: paneH,
            left: 0,
            width: paneW,
            height: paneH,
            overflow: 'hidden',
            backgroundColor: '#050505',
          }}
        >
          {bottomVideoSrc && bottomVideoSrc.trim() ? (
            <Video
              src={staticFile(bottomVideoSrc)}
              volume={currentGameplayVolume}
              style={{
                width: paneW,
                height: paneH,
                objectFit: 'cover',
              }}
            />
          ) : (
            <Video
              src={staticFile(videoSrc)}
              volume={currentGameplayVolume}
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
      </Freeze>

      {/* ---------------- 3. DARK GRADIENT & WHITE SEAM DIVIDER ---------------- */}
      <div
        style={{
          position: 'absolute',
          top: captionY - 110,
          left: 0,
          width: paneW,
          height: 220,
          background:
            'linear-gradient(to bottom, rgba(0,0,0,0) 0%, rgba(0,0,0,0.72) 50%, rgba(0,0,0,0) 100%)',
          zIndex: 12,
          pointerEvents: 'none',
        }}
      />

      <div
        style={{
          position: 'absolute',
          top: captionY - Math.floor(seamThickness / 2),
          left: 0,
          width: paneW,
          height: seamThickness,
          backgroundColor: seamColor,
          boxShadow: seamGlow,
          zIndex: 14,
        }}
      />

      {/* ---------------- 4. NARRATOR TAGS (ELECTRIC CYAN TYPEWRITER TEXT AT y = 850) ---------------- */}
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

      {/* ---------------- 5. CENTER-SEAM CAPTIONS ---------------- */}
      {!isFrozen && activeWordsToDisplay.length > 0 ? (
        <div
          style={{
            position: 'absolute',
            top: captionY,
            left: (paneW - 940) / 2,
            width: 940,
            maxWidth: 940,
            transform: 'translateY(-50%)',
            display: 'flex',
            flexWrap: 'wrap',
            justifyContent: 'center',
            alignItems: 'center',
            gap: 16,
            zIndex: 25,
            pointerEvents: 'none',
          }}
        >
          {(() => {
            const totalChars = activeWordsToDisplay.reduce((acc, w) => acc + w.text.length, 0);
            const fontScale = totalChars > 22 ? 0.72 : totalChars > 16 ? 0.85 : 1.0;

            return activeWordsToDisplay.map((w, i) => {
              const isCurrent = w.start <= currentTime && currentTime <= w.end;
              const isScream = w.style === 'scream';
              const isProfanity = w.style === 'profanity';

              const wordElapsed = Math.max(0, (currentTime - w.start) * fps);
              const popScale =
                isCurrent && bounceOnActive
                  ? 1.0 + Math.max(0, 0.16 * Math.exp(-wordElapsed * 0.15))
                  : 1.0;

              let color = inactiveWordColor;
              let glow = normalGlow;
              let fontStyle: 'normal' | 'italic' = 'normal';
              let transformSkew = 'none';
              const baseSize = isScream ? screamFontSize : baseFontSize;
              const fontSize = Math.round(baseSize * fontScale);

              if (isScream) {
                color = isCurrent ? screamColor : '#FFE600';
                fontStyle = screamFontItalic ? 'italic' : 'normal';
                transformSkew = screamFontItalic ? 'skewX(-10deg)' : 'none';
                glow = screamGlow;
              } else if (isProfanity) {
                color = profanityColor;
                glow = profanityGlow;
              } else if (isCurrent) {
                color = activeWordColor;
                glow = activeWordGlow;
              } else {
                color = inactiveWordColor;
                glow = normalGlow;
              }

              return (
                <span
                  key={`word-${i}-${w.start}`}
                  style={{
                    fontFamily,
                    fontWeight: 900,
                    fontStyle,
                    fontSize,
                    color,
                    textShadow: glow,
                    transform: `${transformSkew} scale(${popScale})`,
                    transition: 'transform 0.05s ease-out',
                    letterSpacing: '-0.02em',
                    textTransform: 'uppercase',
                    display: 'inline-block',
                  }}
                >
                  {w.text}
                </span>
              );
            });
          })()}
        </div>
      ) : null}

      {/* ---------------- 6. CLIMAX FREEZE EMOJI POP ---------------- */}
      {isFrozen ? (
        <div
          style={{
            position: 'absolute',
            top: 0,
            left: 0,
            width: width,
            height: height,
            backgroundColor: 'rgba(0, 0, 0, 0.35)',
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'flex-start',
            zIndex: 40,
            pointerEvents: 'none',
          }}
        >
          <div
            style={{
              position: 'absolute',
              top: 785,
              fontSize: 130,
              transform: `scale(${1.0 + Math.sin((currentTime - climaxFreeze.startTime) * 8) * 0.1})`,
              filter: 'drop-shadow(0 16px 32px rgba(0,0,0,0.9))',
            }}
          >
            {freezeEmoji}
          </div>
        </div>
      ) : null}

      {/* ---------------- 7. LIGHT-LEAK / FLASH OVERLAY (GUARD: Never on Frame 0) ---------------- */}
      {flashOpacity > 0 && currentTime >= 1.0 ? (
        <div
          style={{
            position: 'absolute',
            top: 0,
            left: 0,
            width: width,
            height: height,
            backgroundColor: '#FFFFFF',
            opacity: flashOpacity,
            pointerEvents: 'none',
            zIndex: 50,
          }}
        />
      ) : null}

      {/* ---------------- 8. GAME BADGE (0.0s - 2.25s AT BOTTOM-CENTER; HIDDEN IN REACH / PRESET) ---------------- */}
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

      {/* ---------------- 9. WATERMARK (LEFT-EDGE OF GAMEPLAY PANE; HIDDEN IN REACH / PRESET) ---------------- */}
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
