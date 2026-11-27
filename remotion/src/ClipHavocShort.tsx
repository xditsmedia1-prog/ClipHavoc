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
  Series,
} from 'remotion';
import { Video, Audio } from '@remotion/media';
import { ClipManifest, StyleConfig, TextStyle, PreEffect, Word, StoryBeat, ComparisonConfig } from './types';
import { getLayoutPreset } from './presets/layoutPresets';
import { loadFonts } from './fonts';
import { SAFE, PANE_W, PANE_H } from './theme';
import { getCaptionComponent } from './styles/captions';
import { getPreEffectDefinition } from './preEffects/registry';

// Ensure fonts are loaded with delayRender/continueRender safety
loadFonts();

export interface ClipHavocShortProps extends ClipManifest {
  overrideTime?: number;
  overrideFrame?: number;
  startFrameOffset?: number;
}

interface FacelessGuideBeatProps {
  beat: StoryBeat;
  fps: number;
  defaultVideoSrc: string;
  captionAnchor: { topPx: number; maxWidthPx: number };
  textStyle: TextStyle;
  styleConfig?: StyleConfig;
  fontFamily: string;
}

const FacelessGuideBeat: React.FC<FacelessGuideBeatProps> = ({
  beat,
  fps,
  defaultVideoSrc,
  captionAnchor,
  textStyle,
  styleConfig,
  fontFamily,
}) => {
  const frame = useCurrentFrame();
  const currentTime = frame / fps;
  const CaptionComponent = getCaptionComponent(styleConfig?.caption_style || styleConfig?.name);

  const videoSrc = beat.sourceSrc && beat.sourceSrc.trim() ? beat.sourceSrc : defaultVideoSrc;
  const trimStart = Math.max(0, Math.round((beat.sourceStart || 0) * fps));

  const words: Word[] = (beat.words && beat.words.length > 0)
    ? beat.words.map((w: any) => ({
        text: w.text || w.word || '',
        start: Number(w.start) || 0,
        end: Number(w.end) || 0,
        style: (w.style || 'normal') as 'normal' | 'scream' | 'profanity',
      }))
    : beat.line
    ? beat.line.split(/\s+/).map((word, idx, arr) => {
        const beatDur = beat.ttsDurationSec || 1.0;
        const wordDur = beatDur / Math.max(1, arr.length);
        return {
          text: word,
          start: idx * wordDur,
          end: (idx + 1) * wordDur,
          style: 'normal' as const,
        };
      })
    : [];

  return (
    <div style={{ position: 'absolute', top: 0, left: 0, width: 1080, height: 1920, overflow: 'hidden' }}>
      {/* Ducked gameplay video (volume 0.18) */}
      <OffthreadVideo
        src={staticFile(videoSrc)}
        volume={0.18}
        trimBefore={trimStart}
        style={{
          width: 1080,
          height: 1920,
          objectFit: 'cover',
        }}
      />

      {/* TTS Narration Audio */}
      {beat.ttsAudio && beat.ttsAudio.trim() ? (
        <Audio src={staticFile(beat.ttsAudio)} volume={1.0} />
      ) : null}

      {/* Beat Captions */}
      {words.length > 0 ? (
        <div
          style={{
            position: 'absolute',
            left: 540,
            top: captionAnchor.topPx,
            transform: 'translate(-50%, -50%)',
            width: '100%',
            maxWidth: captionAnchor.maxWidthPx,
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'center',
            zIndex: 25,
            pointerEvents: 'none',
            boxSizing: 'border-box',
          }}
        >
          <CaptionComponent
            words={words}
            currentTime={currentTime}
            fps={fps}
            maxWidth={captionAnchor.maxWidthPx}
            textStyle={textStyle}
            styleConfig={styleConfig}
            alphaSlotReveal={styleConfig?.typography?.alphaSlotReveal ?? false}
          />
        </div>
      ) : null}
    </div>
  );
};

const MainClipContent: React.FC<ClipHavocShortProps> = ({
  videoSrc = 'job/source_clip.mp4',
  topVideoSrc = '',
  bottomVideoSrc = '',
  durationSec = 30,
  fps = 60,
  gameBadge = 'GTA 6',
  watermark = 'CLIPHAVOC',
  mode,
  storyBeats = [],
  comparison,
  facecamCrop = { x: 0.0, y: 0.0, w: 0.25, h: 0.28, xPct: 0.0, yPct: 0.0, wPct: 0.25, hPct: 0.28 },
  faceSizePercent,
  facePosition = 'top',
  gameplayCrop = { x: 0.22, y: 0.0, w: 0.56, h: 1.0, xPct: 0.22, yPct: 0.0, wPct: 0.56, hPct: 1.0 },
  words = [],
  narratorTags = [],
  impacts = [],
  sfxCues = [],
  layoutRanges = [],
  layoutPreset = 'split_50_50',
  textStyle,
  styleConfig,
  climaxFreeze = { enabled: false, startTime: 0, emoji: '😂' },
  bgmSrc = '',
  bgmVolume = 0.055,
  campaign = '',
  hideLogos = false,
  showSafeZones = false,
  hookCard,
  backdrop,
  overrideTime,
  overrideFrame,
  startFrameOffset,
}) => {
  const currentFrameHook = useCurrentFrame();
  const width = 1080;
  const height = 1920;
  const frame = overrideFrame !== undefined ? overrideFrame : currentFrameHook;
  const currentTime = overrideTime !== undefined ? overrideTime : frame / fps;

  // Use native Video in browser Player for smooth 60fps playback; OffthreadVideo in Node CLI for frame-accuracy
  const VideoComp: React.ComponentType<any> = typeof window !== 'undefined' ? Video : OffthreadVideo;

  // 1. Resolve Locked Framing Preset & Anchors from Single Registry
  const activeRange = layoutRanges.find(
    (r) => r.start <= currentTime && currentTime <= r.end
  );
  const rawPresetKey =
    layoutPreset ||
    styleConfig?.layout?.name ||
    activeRange?.layout ||
    'split_50_50';
  const preset = getLayoutPreset(rawPresetKey);

  const isSplitLayout = preset.framing.type === 'split';
  const defaultFacePct = preset.id === 'split_30_70' ? 30 : 50;
  const resolvedFaceSizePct =
    faceSizePercent !== undefined && faceSizePercent >= 10 && faceSizePercent <= 90
      ? faceSizePercent
      : preset.framing.splitPct
      ? Math.round(preset.framing.splitPct * 100)
      : defaultFacePct;
  const facePaneH = Math.round(height * (resolvedFaceSizePct / 100));
  const splitSeamY =
    facePosition === 'bottom'
      ? height - facePaneH
      : preset.framing.seamY && faceSizePercent === undefined
      ? preset.framing.seamY
      : facePaneH;

  const srcW = 1920;
  const srcH = 1080;
  const normCropVal = (val: number | undefined, fallback: number, dim: number): number => {
    if (val === undefined || Number.isNaN(val)) return fallback;
    return val > 1.0 ? val / dim : val;
  };
  const resolvedFacecam = facecamCrop
    ? {
        x: normCropVal(facecamCrop.x ?? facecamCrop.xPct, 0.0, srcW),
        y: normCropVal(facecamCrop.y ?? facecamCrop.yPct, 0.0, srcH),
        w: Math.max(0.05, normCropVal(facecamCrop.w ?? facecamCrop.wPct, 0.25, srcW)),
        h: Math.max(0.05, normCropVal(facecamCrop.h ?? facecamCrop.hPct, 0.28, srcH)),
      }
    : null;
  const resolvedGameplay = {
    x: normCropVal(gameplayCrop?.x ?? gameplayCrop?.xPct, 0.22, srcW),
    y: normCropVal(gameplayCrop?.y ?? gameplayCrop?.yPct, 0.0, srcH),
    w: Math.max(0.1, normCropVal(gameplayCrop?.w ?? gameplayCrop?.wPct, 0.56, srcW)),
    h: Math.max(0.1, normCropVal(gameplayCrop?.h ?? gameplayCrop?.hPct, 1.0, srcH)),
  };

  // Safe vertical bounds inside 1080x1920 canvas
  const safeMinY = SAFE.top + 60; // 348px
  const safeMaxY = height - SAFE.bottom - 40; // 1208px

  // Dynamic collision-free hookY and captionY:
  // - Push hookY BELOW top facecams so hooks never cover streamer's face or top system bar.
  // - Push captionY ABOVE bottom facecams so captions never collide with bottom facecam.
  const baseHookAnchor = preset.hookAnchor;
  const baseCaptionAnchor = preset.captionAnchor;

  let dynamicCaptionY = baseCaptionAnchor.topPx;
  let dynamicHookY = baseHookAnchor.topPx;

  if (isSplitLayout) {
    if (facePosition === 'bottom') {
      // Bottom facecam starts at splitSeamY
      dynamicCaptionY = Math.max(safeMinY, Math.min(splitSeamY - 100, safeMaxY));
      dynamicHookY = Math.max(safeMinY, Math.min(390, dynamicCaptionY - 140));
    } else {
      // Top facecam spans 0..splitSeamY; captions lock near seam, hook sits cleanly below top facecam & seam
      dynamicCaptionY = Math.max(safeMinY, Math.min(safeMaxY, splitSeamY));
      dynamicHookY = Math.min(safeMaxY, Math.max(safeMinY, dynamicCaptionY + 135));
    }
  } else if (preset.framing.type === 'full_game') {
    if (resolvedFacecam) {
      const fcTopPx = resolvedFacecam.y * height;
      const fcBottomPx = (resolvedFacecam.y + resolvedFacecam.h) * height;
      if (resolvedFacecam.y + resolvedFacecam.h <= 0.52) {
        dynamicHookY = Math.min(safeMaxY, Math.max(baseHookAnchor.topPx, fcBottomPx + 80));
      } else if (resolvedFacecam.y >= 0.45) {
        dynamicCaptionY = Math.max(safeMinY, Math.min(baseCaptionAnchor.topPx, fcTopPx - 95));
        dynamicHookY = Math.max(safeMinY, Math.min(baseHookAnchor.topPx, dynamicCaptionY - 150));
      }
    }
    dynamicHookY = Math.max(safeMinY, Math.min(safeMaxY, dynamicHookY));
    dynamicCaptionY = Math.max(safeMinY, Math.min(height - 320, dynamicCaptionY));
  }

  const hookAnchor = {
    topPx: hookCard?.y ?? dynamicHookY,
    maxWidthPx: hookCard?.maxWidth ?? baseHookAnchor.maxWidthPx,
  };
  const captionAnchor = {
    topPx: dynamicCaptionY,
    maxWidthPx: baseCaptionAnchor.maxWidthPx,
  };

  // Narrator tag Y anchor stays clear of top facecam and active captions
  const narratorTagY = isSplitLayout
    ? facePosition === 'bottom'
      ? Math.max(safeMinY, dynamicCaptionY - 135)
      : Math.min(safeMaxY, dynamicCaptionY + 125)
    : dynamicHookY;
  const narratorTagColor = styleConfig?.layout?.narratorTagColor || '#00F0FF';

  // Resolved textStyle with defaults
  const effectiveTextStyle = React.useMemo<TextStyle>(() => {
    return {
      baseColor: textStyle?.baseColor || styleConfig?.typography?.inactiveWordColor || '#FFFFFF',
      highlightColor:
        textStyle?.highlightColor ||
        styleConfig?.typography?.accentColor ||
        styleConfig?.typography?.activeWordColor ||
        '#FFD400',
      effect: textStyle?.effect || 'normal',
    };
  }, [textStyle, styleConfig]);

  // 2. Resolve Branding Configuration & Fallbacks
  const effectiveHideLogos =
    styleConfig?.branding?.hideLogos ?? (campaign.toLowerCase() === 'lacy' || hideLogos);
  const effectiveGameBadge = styleConfig?.branding?.gameBadge ?? gameBadge;
  const effectiveBadgeColor = styleConfig?.branding?.gameBadgeColor || '#FF66C4';
  const effectiveWatermark = styleConfig?.branding?.watermark ?? watermark;

  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";

  // Effective styleConfig with bound accent highlight color across all caption presets
  const effectiveStyleConfig = React.useMemo<StyleConfig | undefined>(() => {
    if (!styleConfig) return undefined;
    const typo = styleConfig.typography;
    const accent = typo?.accentColor || typo?.activeWordColor || '#FFE600';
    return {
      ...styleConfig,
      typography: {
        fontFamily: typo?.fontFamily || fontFamily,
        baseFontSize: typo?.baseFontSize ?? 82,
        screamFontSize: typo?.screamFontSize ?? 90,
        activeWordColor: accent,
        inactiveWordColor: typo?.inactiveWordColor || '#FFFFFF',
        accentColor: accent,
        screamColor: typo?.screamColor || '#39FF14',
        screamFontItalic: typo?.screamFontItalic ?? true,
        profanityColor: typo?.profanityColor || '#FF2A2A',
        strokeWidth: typo?.strokeWidth ?? 3,
        bounceOnActive: typo?.bounceOnActive ?? true,
        alphaSlotReveal: typo?.alphaSlotReveal ?? false,
        activeWordGlow:
          typo?.activeWordGlow ||
          `0 0 20px ${accent}, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000`,
        screamGlow:
          typo?.screamGlow ||
          '0 0 28px #39FF14, 0 0 45px #FFE600, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000',
        profanityGlow:
          typo?.profanityGlow ||
          '0 0 24px #FF0000, 0 0 44px rgba(255, 0, 0, 0.8), 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000',
        normalGlow:
          typo?.normalGlow ||
          '0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000',
      },
    };
  }, [styleConfig, fontFamily]);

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

  // 4. Compute Cropping Geometry for Split Panes (supports 50/50 and 30/70)
  const paneW = PANE_W;
  const paneH = PANE_H;
  const actualFacePaneH = isSplitLayout ? facePaneH : paneH;
  const actualGamePaneH = isSplitLayout ? height - facePaneH : paneH;

  const fcRef = resolvedFacecam || { x: 0.0, y: 0.0, w: 0.25, h: 0.28 };
  const fcCropW = Math.max(40, fcRef.w * srcW);
  const fcCropH = Math.max(40, fcRef.h * srcH);
  const fcScale = Math.max(paneW / fcCropW, actualFacePaneH / fcCropH);
  const fcScaledW = srcW * fcScale;
  const fcScaledH = srcH * fcScale;
  const fcCenterSrcX = (fcRef.x + fcRef.w / 2) * fcScaledW;
  const fcCenterSrcY = (fcRef.y + fcRef.h / 2) * fcScaledH;
  const fcLeft = paneW / 2 - fcCenterSrcX;
  const fcTop = actualFacePaneH / 2 - fcCenterSrcY;

  const gpCropW = Math.max(100, resolvedGameplay.w * srcW);
  const gpCropH = Math.max(100, resolvedGameplay.h * srcH);
  const gpScale = Math.max(paneW / gpCropW, actualGamePaneH / gpCropH);
  const gpScaledW = srcW * gpScale;
  const gpScaledH = srcH * gpScale;
  const gpCenterSrcX = (resolvedGameplay.x + resolvedGameplay.w / 2) * gpScaledW;
  const gpCenterSrcY = (resolvedGameplay.y + resolvedGameplay.h / 2) * gpScaledH;
  const gpLeft = paneW / 2 - gpCenterSrcX;
  const gpTop = actualGamePaneH / 2 - gpCenterSrcY;

  // Resolve caption component plugin
  const CaptionComponent = getCaptionComponent(styleConfig?.caption_style || styleConfig?.name);

  // Active narrator tag
  const activeNarratorTag = narratorTags.find(
    (t) => t.start <= currentTime && currentTime <= t.end
  );

  return (
    <div
      style={{
        position: 'absolute',
        top: 0,
        left: 0,
        width: '100%',
        height: '100%',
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

      {/* ---------------- 2. VIDEO PANELS (FACELESS_GUIDE, COMPARISON, SPLIT, FULLSCREEN, OR BLURRED PILLARBOX) ---------------- */}
      {mode === 'faceless_guide' && storyBeats && storyBeats.length > 0 ? (
        <Series>
          {storyBeats.map((beat, bIdx) => {
            const beatFrames = Math.max(1, Math.round((beat.ttsDurationSec || 1.0) * fps));
            return (
              <Series.Sequence key={beat.id || `beat-${bIdx}`} durationInFrames={beatFrames}>
                <FacelessGuideBeat
                  beat={beat}
                  fps={fps}
                  defaultVideoSrc={videoSrc}
                  captionAnchor={captionAnchor}
                  textStyle={effectiveTextStyle}
                  styleConfig={effectiveStyleConfig}
                  fontFamily={fontFamily}
                />
              </Series.Sequence>
            );
          })}
        </Series>
      ) : (
        <Freeze
          frame={Math.round((climaxFreeze?.startTime || 0) * fps)}
          active={Boolean(isFrozen)}
        >
          {mode === 'comparison_split' || comparison ? (
            /* LOCKED SPLIT 50/50 COMPARISON MODE */
            <>
              {/* TOP PANE: CLIP A (1080xsplitSeamY) */}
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
                <VideoComp
                  src={staticFile(comparison?.topSrc || topVideoSrc || videoSrc)}
                  volume={
                    comparison?.audioSource === 'top'
                      ? 1.0
                      : comparison?.audioSource === 'bottom'
                      ? 0.0
                      : comparison?.audioSource === 'tts'
                      ? 0.18
                      : 0.5
                  }
                  trimBefore={startFrameOffset}
                  objectFit="cover"
                  style={{
                    width: paneW,
                    height: splitSeamY,
                  }}
                />
                {/* Safe zone top label badge */}
                {comparison?.topLabel ? (
                  <div
                    style={{
                      position: 'absolute',
                      top: 220,
                      left: '50%',
                      transform: 'translateX(-50%)',
                      backgroundColor: 'rgba(0, 0, 0, 0.78)',
                      border: '2px solid rgba(255, 255, 255, 0.85)',
                      borderRadius: 16,
                      padding: '8px 26px',
                      boxShadow: '0 8px 24px rgba(0, 0, 0, 0.65)',
                      zIndex: 20,
                      pointerEvents: 'none',
                    }}
                  >
                    <span
                      style={{
                        fontFamily,
                        fontWeight: 900,
                        fontSize: 28,
                        color: '#FFFFFF',
                        letterSpacing: '2px',
                        textTransform: 'uppercase',
                        textShadow: '0 2px 8px rgba(0, 0, 0, 0.9)',
                      }}
                    >
                      {comparison.topLabel}
                    </span>
                  </div>
                ) : null}
              </div>

              {/* BOTTOM PANE: CLIP B (1080xsplitSeamY) */}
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
                <VideoComp
                  src={staticFile(comparison?.bottomSrc || bottomVideoSrc || videoSrc)}
                  volume={
                    comparison?.audioSource === 'bottom'
                      ? 1.0
                      : comparison?.audioSource === 'top'
                      ? 0.0
                      : comparison?.audioSource === 'tts'
                      ? 0.18
                      : 0.5
                  }
                  trimBefore={startFrameOffset}
                  objectFit="cover"
                  style={{
                    width: paneW,
                    height: height - splitSeamY,
                  }}
                />
                {/* Safe zone bottom label badge */}
                {comparison?.bottomLabel ? (
                  <div
                    style={{
                      position: 'absolute',
                      top: 40,
                      left: '50%',
                      transform: 'translateX(-50%)',
                      backgroundColor: 'rgba(0, 0, 0, 0.78)',
                      border: '2px solid #FFD400',
                      borderRadius: 16,
                      padding: '8px 26px',
                      boxShadow: '0 8px 24px rgba(0, 0, 0, 0.65)',
                      zIndex: 20,
                      pointerEvents: 'none',
                    }}
                  >
                    <span
                      style={{
                        fontFamily,
                        fontWeight: 900,
                        fontSize: 28,
                        color: '#FFD400',
                        letterSpacing: '2px',
                        textTransform: 'uppercase',
                        textShadow: '0 2px 8px rgba(0, 0, 0, 0.9)',
                      }}
                    >
                      {comparison.bottomLabel}
                    </span>
                  </div>
                ) : null}
              </div>

              {/* Optional TTS Narration track for comparison_split */}
              {comparison?.audioSource === 'tts' && comparison?.ttsAudio ? (
                <Audio src={staticFile(comparison.ttsAudio)} volume={1.0} />
              ) : null}

              {/* Seam Dark Gradient & Divider Bar */}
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
          ) : isSplitLayout ? (
          <>
            {/* FACECAM PANE (Top 0..splitSeamY or Bottom splitSeamY..height) - Edge-to-edge cover, ZERO grey gap */}
            <div
              style={{
                position: 'absolute',
                top: facePosition === 'bottom' ? splitSeamY : 0,
                left: 0,
                width: paneW,
                height: facePaneH,
                overflow: 'hidden',
                backgroundColor: '#000000',
              }}
            >
              <div
                style={{
                  position: 'relative',
                  width: '100%',
                  height: '100%',
                  overflow: 'hidden',
                  transform: `scale(${facecamZoom})`,
                  transformOrigin: 'center center',
                }}
              >
                {topVideoSrc && topVideoSrc.trim() ? (
                  <VideoComp
                    src={staticFile(topVideoSrc)}
                    volume={0}
                    trimBefore={startFrameOffset}
                    objectFit="cover"
                    style={{
                      width: '100%',
                      height: '100%',
                      objectFit: 'cover',
                      display: 'block',
                    }}
                  />
                ) : (
                  <VideoComp
                    src={staticFile(videoSrc)}
                    volume={0}
                    trimBefore={startFrameOffset}
                    objectFit="cover"
                    style={{
                      position: 'absolute',
                      left: `${fcLeft}px`,
                      top: `${fcTop}px`,
                      width: `${fcScaledW}px`,
                      height: `${fcScaledH}px`,
                      objectFit: 'cover',
                      maxWidth: 'none',
                      maxHeight: 'none',
                      minWidth: 0,
                      minHeight: 0,
                      filter: 'contrast(1.06) saturate(1.08)',
                    }}
                  />
                )}
              </div>
            </div>

            {/* GAMEPLAY PANE WITH SIDECHAIN DUCKING */}
            <div
              style={{
                position: 'absolute',
                top: facePosition === 'bottom' ? 0 : splitSeamY,
                left: 0,
                width: paneW,
                height: height - facePaneH,
                overflow: 'hidden',
                backgroundColor: '#000000',
              }}
            >
              {bottomVideoSrc && bottomVideoSrc.trim() ? (
                <VideoComp
                  src={staticFile(bottomVideoSrc)}
                  volume={currentGameplayVolume}
                  trimBefore={startFrameOffset}
                  objectFit="cover"
                  style={{
                    width: '100%',
                    height: '100%',
                    objectFit: 'cover',
                    display: 'block',
                  }}
                />
              ) : (
                <VideoComp
                  src={staticFile(videoSrc)}
                  volume={currentGameplayVolume}
                  trimBefore={startFrameOffset}
                  objectFit="cover"
                  style={{
                    position: 'absolute',
                    left: `${gpLeft}px`,
                    top: `${gpTop}px`,
                    width: `${gpScaledW}px`,
                    height: `${gpScaledH}px`,
                    objectFit: 'cover',
                    maxWidth: 'none',
                    maxHeight: 'none',
                    minWidth: 0,
                    minHeight: 0,
                    filter: 'contrast(1.03) saturate(1.05)',
                  }}
                />
              )}
            </div>

            {/* Crisp Hairline Seam Divider (Zero Grey Gap Bar) */}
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
        ) : preset.framing.type === 'blurred_pillarbox' ? (
          /* BLURRED PILLARBOX: 16:9 CONTENT OVER FULL-BLEED BLURRED BED (ZERO BLACK BARS) */
          <div style={{ position: 'absolute', top: 0, left: 0, width, height, overflow: 'hidden' }}>
            {/* Blurred Background Bed */}
            {backdrop?.mode === 'solid_black' ? (
              <div style={{ position: 'absolute', top: 0, left: 0, width: '100%', height: '100%', backgroundColor: '#000000' }} />
            ) : (
              <div style={{ position: 'absolute', top: 0, left: 0, overflow: 'hidden', width: '100%', height: '100%' }}>
                <VideoComp
                  src={staticFile(videoSrc)}
                  volume={0}
                  trimBefore={startFrameOffset}
                  objectFit="cover"
                  style={{
                    width: '100%',
                    height: '100%',
                    filter: `blur(${backdrop?.blurPx ?? 32}px) brightness(${backdrop?.brightness ?? 0.45})`,
                    transform: `scale(${backdrop?.scale ?? 1.22})`,
                  }}
                />
              </div>
            )}
            {/* Foreground Center 16:9 Video Box */}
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
                objectFit="contain"
                style={{
                  width: '100%',
                  maxHeight: 608,
                  boxShadow: '0 24px 60px rgba(0,0,0,0.65)',
                }}
              />
            </div>
          </div>
        ) : preset.framing.type === 'full_cam' ? (
          /* FULL CAM: 100% Vertical Fill Facecam */
          <div style={{ position: 'absolute', top: 0, left: 0, width, height, overflow: 'hidden' }}>
            {topVideoSrc && topVideoSrc.trim() ? (
              <VideoComp
                src={staticFile(topVideoSrc)}
                volume={0}
                trimBefore={startFrameOffset}
                objectFit="cover"
                style={{
                  width: '100%',
                  height: '100%',
                }}
              />
            ) : (
              <div
                style={{
                  width: '100%',
                  height: '100%',
                  position: 'relative',
                  overflow: 'hidden',
                }}
              >
                <VideoComp
                  src={staticFile(videoSrc)}
                  volume={0}
                  trimBefore={startFrameOffset}
                  style={{
                    position: 'absolute',
                    left: `${fcLeft * (height / paneH)}px`,
                    top: `${fcTop * (height / paneH)}px`,
                    width: `${fcScaledW * (height / paneH)}px`,
                    height: `${fcScaledH * (height / paneH)}px`,
                    maxWidth: 'none',
                    maxHeight: 'none',
                    filter: 'contrast(1.06) saturate(1.08)',
                  }}
                />
              </div>
            )}
          </div>
        ) : (
          /* FULL GAMEPLAY (100% Vertical Fill Gameplay) */
          <div style={{ position: 'absolute', top: 0, left: 0, width, height, overflow: 'hidden' }}>
            {bottomVideoSrc && bottomVideoSrc.trim() ? (
              <VideoComp
                src={staticFile(bottomVideoSrc)}
                volume={currentGameplayVolume}
                trimBefore={startFrameOffset}
                objectFit="cover"
                style={{
                  width,
                  height,
                }}
              />
            ) : (
              <VideoComp
                src={staticFile(videoSrc)}
                volume={currentGameplayVolume}
                trimBefore={startFrameOffset}
                objectFit="cover"
                style={{
                  width,
                  height,
                }}
              />
            )}
          </div>
        )}
      </Freeze>
    )}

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

      {/* ---------------- 3.5 VISUAL HOOK CARD (LOCKED TO PRESET HOOK ANCHOR) ---------------- */}
      {hookCard && hookCard.enabled && (hookCard.durationSec <= 0 || currentTime <= hookCard.durationSec) ? (
        <div
          style={{
            position: 'absolute',
            left: 540,
            top: hookAnchor.topPx,
            transform: 'translate(-50%, -50%)',
            width: '100%',
            maxWidth: hookAnchor.maxWidthPx,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 26,
            pointerEvents: 'none',
            padding: '0 20px',
            boxSizing: 'border-box',
          }}
        >
          <div
            style={{
              backgroundColor: hookCard.bgColor || '#FFFFFF',
              borderRadius: hookCard.borderRadius ?? 20,
              padding: '16px 28px',
              boxShadow: '0 12px 36px rgba(0,0,0,0.45)',
              textAlign: 'center',
              maxWidth: '100%',
              border: hookCard.bgColor === '#FFFFFF' ? 'none' : '1px solid rgba(255,255,255,0.15)',
            }}
          >
            <span
              style={{
                fontFamily: "'Montserrat', 'Inter', sans-serif",
                fontWeight: 900,
                fontSize: hookCard.fontSize ?? 42,
                color: hookCard.textColor || '#09090B',
                textTransform: 'uppercase',
                letterSpacing: '-0.01em',
                lineHeight: 1.15,
                wordBreak: 'break-word',
              }}
            >
              {hookCard.text}
            </span>
          </div>
        </div>
      ) : null}

      {/* ---------------- 4. MODULAR CAPTION PLUGIN (LOCKED TO PRESET CAPTION ANCHOR) ---------------- */}
      {!isFrozen && mode !== 'faceless_guide' && words.length > 0 ? (
        <div
          style={{
            position: 'absolute',
            left: 540,
            top: captionAnchor.topPx,
            transform: 'translate(-50%, -50%)',
            width: '100%',
            maxWidth: captionAnchor.maxWidthPx,
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'center',
            zIndex: 25,
            pointerEvents: 'none',
            boxSizing: 'border-box',
          }}
        >
          <CaptionComponent
            words={words}
            currentTime={currentTime}
            fps={fps}
            maxWidth={captionAnchor.maxWidthPx}
            textStyle={effectiveTextStyle}
            styleConfig={effectiveStyleConfig}
            alphaSlotReveal={effectiveStyleConfig?.typography?.alphaSlotReveal ?? false}
          />
        </div>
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

      {/* ---------------- 7. DEBUG SAFE ZONES (OFF BY DEFAULT) ---------------- */}
      {showSafeZones ? (
        <div
          style={{
            position: 'absolute',
            top: SAFE.top,
            left: SAFE.left,
            width: width - SAFE.left - SAFE.right,
            height: height - SAFE.top - SAFE.bottom,
            border: '3px dashed #00F0FF',
            boxSizing: 'border-box',
            pointerEvents: 'none',
            zIndex: 100,
          }}
        />
      ) : null}
    </div>
  );
};

export const ClipHavocShort: React.FC<ClipHavocShortProps> = (props) => {
  const {
    preEffect,
    fps = 60,
    durationSec = 30,
    videoSrc = 'job/source_clip.mp4',
    narratorTags = [],
    hookCard,
    layoutPreset = 'split_50_50',
    styleConfig,
    overrideFrame,
    overrideTime,
    mode,
    storyBeats,
    comparison,
  } = props;

  const hasPreEffect = Boolean(
    preEffect?.enabled && preEffect?.preset && preEffect.preset !== 'none'
  );
  const preEffectFrames = hasPreEffect
    ? Math.round((preEffect?.durationSec ?? 1.5) * fps)
    : 0;

  const beatsDurationSec =
    mode === 'faceless_guide' && storyBeats && storyBeats.length > 0
      ? storyBeats.reduce((acc, b) => acc + (b.ttsDurationSec || 0), 0)
      : 0;
  const effectiveDurationSec = beatsDurationSec > 0 ? beatsDurationSec : durationSec;
  const mainDurationFrames = Math.max(60, Math.round(effectiveDurationSec * fps));

  const effectiveVideoSrc =
    (mode === 'faceless_guide' && storyBeats && storyBeats[0]?.sourceSrc)
      ? storyBeats[0].sourceSrc
      : (mode === 'comparison_split' && comparison?.topSrc)
      ? comparison.topSrc
      : videoSrc;

  const rawPresetKey =
    layoutPreset ||
    styleConfig?.layout?.name ||
    'split_50_50';
  const preset = getLayoutPreset(rawPresetKey);
  const hookAnchor = preset.hookAnchor;
  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";
  const defaultHook =
    narratorTags[0]?.text ||
    (hookCard?.enabled ? hookCard?.text : '') ||
    (storyBeats && storyBeats[0]?.line ? storyBeats[0].line : '') ||
    '';

  // If overrideTime or overrideFrame is explicitly passed (e.g. still review sheet or thumbnail preview):
  if (overrideTime !== undefined || overrideFrame !== undefined) {
    if (overrideFrame !== undefined && hasPreEffect && overrideFrame < preEffectFrames) {
      const PreEffectComp = getPreEffectDefinition(preEffect?.preset).component;
      return (
        <PreEffectComp
          preEffect={preEffect!}
          videoSrc={effectiveVideoSrc}
          fps={fps}
          durationInFrames={preEffectFrames}
          hookAnchor={hookAnchor}
          fontFamily={fontFamily}
          defaultHookText={defaultHook}
        />
      );
    }
    // Still preview of the main content
    const adjustedFrame =
      overrideFrame !== undefined
        ? (hasPreEffect ? Math.max(0, overrideFrame - preEffectFrames) : overrideFrame)
        : undefined;
    return <MainClipContent {...props} durationSec={effectiveDurationSec} overrideFrame={adjustedFrame} />;
  }

  if (hasPreEffect) {
    const PreEffectComp = getPreEffectDefinition(preEffect?.preset).component;
    return (
      <Series>
        <Series.Sequence durationInFrames={preEffectFrames}>
          <PreEffectComp
            preEffect={preEffect!}
            videoSrc={effectiveVideoSrc}
            fps={fps}
            durationInFrames={preEffectFrames}
            hookAnchor={hookAnchor}
            fontFamily={fontFamily}
            defaultHookText={defaultHook}
          />
        </Series.Sequence>
        <Series.Sequence durationInFrames={mainDurationFrames}>
          <MainClipContent {...props} durationSec={effectiveDurationSec} />
        </Series.Sequence>
      </Series>
    );
  }

  return <MainClipContent {...props} durationSec={effectiveDurationSec} />;
};
