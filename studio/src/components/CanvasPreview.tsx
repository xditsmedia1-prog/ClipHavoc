import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Pause, Play, RotateCcw, Shield, Volume2, VolumeX } from 'lucide-react';
import { CAPTION_STYLES, SAMPLE_PREVIEW_WORDS, normalizeCaptionStyleId } from '../presets';
import { CaptionStyleId, ClipSegment, CropBox, LayoutPresetId, ModeId, Word } from '../types';

interface CanvasPreviewProps {
  captionStyle: CaptionStyleId | string;
  layoutPreset: LayoutPresetId | string;
  faceSizePercent?: number;
  facePosition?: 'top' | 'bottom';
  facecamCrop?: CropBox | null;
  gameplayCrop?: CropBox | null;
  words?: Word[];
  mode?: ModeId | string;
  hookText?: string;
  gameBadge?: string;
  labelA?: string;
  labelB?: string;
  sourceFrameUrl?: string | null;
  sourceVideoUrl?: string | null;
  sourceVideoBUrl?: string | null;
  trimStartSec?: number;
  trimEndSec?: number;
  playbackSpeed?: number;
  segments?: ClipSegment[];
  externalTime?: number;
  onTimeUpdate?: (t: number) => void;
  isPlayingExternal?: boolean;
  onPlayingChange?: (playing: boolean) => void;
  showSafeZones: boolean;
  onToggleSafeZones: () => void;
  compact?: boolean;
}

const CANVAS_W = 1080;
const CANVAS_H = 1920;

const SAFE_ZONES = {
  top: 288,
  bottom: 672,
  left: 96,
  right: 192,
};

type DrawableMedia = HTMLImageElement | HTMLVideoElement;

function getMediaDims(media: DrawableMedia): { width: number; height: number } {
  if (typeof HTMLVideoElement !== 'undefined' && media instanceof HTMLVideoElement) {
    return { width: media.videoWidth || 1920, height: media.videoHeight || 1080 };
  }
  const img = media as HTMLImageElement;
  return { width: img.naturalWidth || 1920, height: img.naturalHeight || 1080 };
}

function drawCoverMedia(
  ctx: CanvasRenderingContext2D,
  media: DrawableMedia,
  crop: CropBox,
  dx: number,
  dy: number,
  dw: number,
  dh: number
) {
  const { width: iw, height: ih } = getMediaDims(media);
  const cx = (crop.x ?? crop.xPct ?? 0) * iw;
  const cy = (crop.y ?? crop.yPct ?? 0) * ih;
  const cw = Math.max(20, (crop.w ?? crop.wPct ?? 0.5) * iw);
  const ch = Math.max(20, (crop.h ?? crop.hPct ?? 0.5) * ih);

  const srcRatio = cw / ch;
  const dstRatio = dw / dh;
  let sx = cx;
  let sy = cy;
  let sw = cw;
  let sh = ch;

  if (srcRatio > dstRatio) {
    sw = ch * dstRatio;
    sx = cx + (cw - sw) / 2;
  } else {
    sh = cw / dstRatio;
    sy = cy + (ch - sh) / 2;
  }
  ctx.drawImage(media, sx, sy, sw, sh, dx, dy, dw, dh);
}

function roundRectPath(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number
) {
  const rad = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

export const CanvasPreview: React.FC<CanvasPreviewProps> = ({
  captionStyle,
  layoutPreset,
  faceSizePercent,
  facePosition = 'top',
  facecamCrop,
  gameplayCrop,
  words,
  mode = 'stream_clip',
  hookText = '',
  gameBadge = 'GTA 6',
  labelA = 'BEFORE',
  labelB = 'AFTER',
  sourceFrameUrl,
  sourceVideoUrl,
  sourceVideoBUrl,
  trimStartSec,
  trimEndSec,
  playbackSpeed = 1.0,
  segments,
  externalTime,
  onTimeUpdate,
  isPlayingExternal,
  onPlayingChange,
  showSafeZones,
  onToggleSafeZones,
  compact = false,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const videoARef = useRef<HTMLVideoElement | null>(null);
  const videoBRef = useRef<HTMLVideoElement | null>(null);

  const [imgLoaded, setImgLoaded] = useState(false);
  const [videoAReady, setVideoAReady] = useState(false);
  const [videoBReady, setVideoBReady] = useState(false);
  const [videoAError, setVideoAError] = useState(false);
  const [videoDur, setVideoDur] = useState(0);

  const [internalPlaying, setInternalPlaying] = useState(!sourceVideoUrl);
  const isPlaying = isPlayingExternal !== undefined ? isPlayingExternal : internalPlaying;
  const setIsPlaying = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) => {
      if (typeof next === 'function') {
        const val = next(isPlaying);
        setInternalPlaying(val);
        onPlayingChange?.(val);
      } else {
        setInternalPlaying(next);
        onPlayingChange?.(next);
      }
    },
    [isPlaying, onPlayingChange]
  );

  const [isMuted, setIsMuted] = useState(false);
  const initialStart = segments && segments.length > 0 ? segments[0].start : trimStartSec ?? (sourceVideoUrl ? 0 : 0.7);
  const [currentTime, setCurrentTime] = useState(initialStart);
  const playTimeRef = useRef(initialStart);
  const activeSegIdxRef = useRef(0);
  const lastEmitTsRef = useRef(0);
  const onTimeUpdateRef = useRef(onTimeUpdate);
  onTimeUpdateRef.current = onTimeUpdate;

  const isDemoMode = !sourceVideoUrl;

  const activeWords = useMemo<Word[]>(() => {
    const raw = words && words.length > 0 ? words : isDemoMode ? SAMPLE_PREVIEW_WORDS : [];
    return raw
      .map((w) => ({
        text: String(w.text || w.word || '').trim().toUpperCase(),
        start: Number(w.start || 0),
        end: Number(w.end || Number(w.start || 0) + 0.35),
        style: w.style || 'normal',
      }))
      .filter((w) => w.text.length > 0);
  }, [words, isDemoMode]);

  const playIntervals = useMemo<ClipSegment[]>(() => {
    if (segments && segments.length > 0) {
      return segments.filter((s) => Number(s.end) > Number(s.start) + 0.05);
    }
    if (trimEndSec !== undefined && trimEndSec > (trimStartSec ?? 0) + 0.05) {
      return [{ id: '__trim__', start: trimStartSec ?? 0, end: trimEndSec }];
    }
    return [];
  }, [segments, trimStartSec, trimEndSec]);

  const playIntervalsRef = useRef(playIntervals);
  playIntervalsRef.current = playIntervals;

  const totalDur = useMemo(() => {
    if (videoDur > 0) return videoDur;
    if (trimEndSec !== undefined && trimEndSec > 0) return Math.max(trimEndSec, 1);
    if (activeWords.length === 0) return 8.0;
    const last = activeWords[activeWords.length - 1];
    return isDemoMode ? Math.max(4.0, Math.min(20.0, last.end + 0.6)) : Math.max(4.0, last.end + 0.6);
  }, [videoDur, trimEndSec, activeWords, isDemoMode]);

  const emitTime = useCallback((t: number, force = false) => {
    const now = performance.now();
    if (force || now - lastEmitTsRef.current >= 33) {
      lastEmitTsRef.current = now;
      setCurrentTime(t);
      onTimeUpdateRef.current?.(t);
    }
  }, []);

  // Load fallback JPEG frame image
  useEffect(() => {
    if (!sourceFrameUrl) {
      imgRef.current = null;
      setImgLoaded(false);
      return;
    }
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      imgRef.current = img;
      setImgLoaded(true);
    };
    img.onerror = () => {
      imgRef.current = null;
      setImgLoaded(false);
    };
    img.src = sourceFrameUrl;
  }, [sourceFrameUrl]);

  // Reset video state when source URL changes
  useEffect(() => {
    setVideoAReady(false);
    setVideoAError(false);
    setVideoDur(0);
    activeSegIdxRef.current = 0;
    if (!sourceVideoUrl) {
      setInternalPlaying(true);
    } else if (isPlayingExternal === undefined) {
      setInternalPlaying(false);
    }
  }, [sourceVideoUrl, isPlayingExternal]);

  useEffect(() => {
    setVideoBReady(false);
  }, [sourceVideoBUrl]);

  // Sync playbackSpeed & mute on HTML5 <video> elements
  useEffect(() => {
    const effSpeed = Math.max(0.5, Math.min(2.0, Number(playbackSpeed || 1.0)));
    if (videoARef.current) {
      videoARef.current.playbackRate = effSpeed;
      videoARef.current.muted = isMuted;
    }
    if (videoBRef.current) {
      videoBRef.current.playbackRate = effSpeed;
      videoBRef.current.muted = true;
    }
  }, [playbackSpeed, isMuted, sourceVideoUrl, sourceVideoBUrl]);

  // Keep scrubber bounded cleanly whenever duration shrinks in demo mode
  useEffect(() => {
    if (isDemoMode && playTimeRef.current > totalDur) {
      const clamped = activeWords[0]?.start ?? 0;
      playTimeRef.current = clamped;
      setCurrentTime(clamped);
    }
  }, [isDemoMode, totalDur, activeWords]);

  // Core Canvas 2D frame painter (imperative for zero-overhead 60fps rendering)
  const drawFrameRef = useRef<(t: number) => void>(() => {});
  drawFrameRef.current = (t: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const normLayout =
      layoutPreset === 'blurred_pillarbox' ? 'blurred' : layoutPreset || 'split_50_50';
    const isSplit =
      mode === 'comparison_split' ||
      normLayout === 'split_50_50' ||
      normLayout === 'split_30_70';

    const defaultFacePct = normLayout === 'split_30_70' ? 30 : 50;
    const effFacePct =
      faceSizePercent !== undefined
        ? Math.max(20, Math.min(60, faceSizePercent))
        : defaultFacePct;
    const facePaneH = Math.round(CANVAS_H * (effFacePct / 100));
    const seamY =
      mode === 'comparison_split'
        ? faceSizePercent !== undefined
          ? facePaneH
          : Math.round(CANVAS_H * 0.5)
        : facePosition === 'bottom'
        ? CANVAS_H - facePaneH
        : facePaneH;

    const normStyleId = normalizeCaptionStyleId(captionStyle);
    const styleSpec = CAPTION_STYLES.find((s) => s.id === normStyleId) || CAPTION_STYLES[0];

    ctx.clearRect(0, 0, CANVAS_W, CANVAS_H);
    ctx.fillStyle = '#07080D';
    ctx.fillRect(0, 0, CANVAS_W, CANVAS_H);

    const vidA =
      videoAReady &&
      videoARef.current &&
      videoARef.current.readyState >= 2 &&
      videoARef.current.videoWidth > 0
        ? videoARef.current
        : null;
    const vidB =
      videoBReady &&
      videoBRef.current &&
      videoBRef.current.readyState >= 2 &&
      videoBRef.current.videoWidth > 0
        ? videoBRef.current
        : null;
    const frameImg = imgLoaded ? imgRef.current : null;
    const mediaA: DrawableMedia | null = vidA || frameImg;
    const mediaB: DrawableMedia | null = vidB || vidA || frameImg;

    const fcBox: CropBox = facecamCrop || { x: 0.74, y: 0.02, w: 0.25, h: 0.3 };
    const gpBox: CropBox = gameplayCrop || { x: 0.08, y: 0.0, w: 0.58, h: 1.0 };
    const fullBox: CropBox = { x: 0, y: 0, w: 1, h: 1 };

    // 1. Background Video Layout Panes
    if (isSplit) {
      const topY = facePosition === 'bottom' && mode !== 'comparison_split' ? seamY : 0;
      const topH = facePosition === 'bottom' && mode !== 'comparison_split' ? CANVAS_H - seamY : seamY;
      const botY = facePosition === 'bottom' && mode !== 'comparison_split' ? 0 : seamY;
      const botH = facePosition === 'bottom' && mode !== 'comparison_split' ? seamY : CANVAS_H - seamY;

      // Facecam / Top Pane
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, topY, CANVAS_W, topH);
      ctx.clip();
      if (mediaA) {
        drawCoverMedia(ctx, mediaA, mode === 'comparison_split' ? fullBox : fcBox, 0, topY, CANVAS_W, topH);
      } else {
        const gTop = ctx.createLinearGradient(0, topY, CANVAS_W, topY + topH);
        gTop.addColorStop(0, '#1C1D2E');
        gTop.addColorStop(0.5, '#27243E');
        gTop.addColorStop(1, '#12131C');
        ctx.fillStyle = gTop;
        ctx.fillRect(0, topY, CANVAS_W, topH);
        const cx = CANVAS_W * 0.5;
        const cy = topY + topH * 0.48;
        ctx.fillStyle = 'rgba(255,255,255,0.08)';
        ctx.beginPath();
        ctx.arc(cx, cy - 70, 125, 0, Math.PI * 2);
        ctx.fill();
        ctx.beginPath();
        ctx.ellipse(cx, cy + 165, 220, 140, 0, Math.PI, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = 'rgba(255,255,255,0.34)';
        ctx.font = '700 30px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText(
          mode === 'comparison_split' ? `CLIP A (${labelA})` : `FACECAM (${effFacePct}%)`,
          cx,
          topY + topH * 0.52
        );
      }
      ctx.restore();

      // Gameplay / Bottom Pane
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, botY, CANVAS_W, botH);
      ctx.clip();
      if (mode === 'comparison_split' ? mediaB : mediaA) {
        const botMedia = (mode === 'comparison_split' ? mediaB : mediaA)!;
        drawCoverMedia(ctx, botMedia, mode === 'comparison_split' ? fullBox : gpBox, 0, botY, CANVAS_W, botH);
      } else {
        const gBot = ctx.createLinearGradient(0, botY, CANVAS_W, botY + botH);
        gBot.addColorStop(0, '#0F1A2B');
        gBot.addColorStop(0.5, '#192236');
        gBot.addColorStop(1, '#090D16');
        ctx.fillStyle = gBot;
        ctx.fillRect(0, botY, CANVAS_W, botH);

        ctx.strokeStyle = 'rgba(245, 158, 11, 0.14)';
        ctx.lineWidth = 3;
        const offset = (t * 45) % 120;
        for (let gy = botY + offset; gy < botY + botH; gy += 120) {
          ctx.beginPath();
          ctx.moveTo(0, gy);
          ctx.lineTo(CANVAS_W, gy);
          ctx.stroke();
        }
        ctx.fillStyle = 'rgba(255,255,255,0.28)';
        ctx.font = '700 32px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText(
          mode === 'comparison_split' ? `CLIP B (${labelB})` : `GAMEPLAY (${100 - effFacePct}%)`,
          CANVAS_W * 0.5,
          botY + botH * 0.54
        );
      }
      ctx.restore();

      // Dark subtle gradient & hairline seam matching ClipHavocShort.tsx
      const seamGrad = ctx.createLinearGradient(0, seamY - 110, 0, seamY + 110);
      seamGrad.addColorStop(0, 'rgba(0,0,0,0)');
      seamGrad.addColorStop(0.5, 'rgba(0,0,0,0.68)');
      seamGrad.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = seamGrad;
      ctx.fillRect(0, seamY - 110, CANVAS_W, 220);

      ctx.save();
      ctx.fillStyle = '#FFFFFF';
      ctx.shadowColor = 'rgba(255,255,255,0.9)';
      ctx.shadowBlur = 16;
      ctx.fillRect(0, seamY - 2, CANVAS_W, 4);
      ctx.restore();

      if (mode === 'comparison_split') {
        const drawPillBadge = (label: string, y: number, borderColor: string, textColor: string) => {
          ctx.save();
          ctx.font = '900 30px Montserrat, Inter, sans-serif';
          const tw = ctx.measureText(label).width;
          const bw = tw + 60;
          const bh = 56;
          const bx = (CANVAS_W - bw) / 2;
          ctx.fillStyle = 'rgba(0,0,0,0.78)';
          roundRectPath(ctx, bx, y, bw, bh, 16);
          ctx.fill();
          ctx.strokeStyle = borderColor;
          ctx.lineWidth = 3;
          ctx.stroke();
          ctx.fillStyle = textColor;
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(label.toUpperCase(), CANVAS_W / 2, y + bh / 2);
          ctx.restore();
        };
        if (labelA) drawPillBadge(labelA, 220, 'rgba(255,255,255,0.85)', '#FFFFFF');
        if (labelB) drawPillBadge(labelB, seamY + 42, '#FFD400', '#FFD400');
      }
    } else if (normLayout === 'blurred') {
      if (mediaA) {
        ctx.save();
        ctx.filter = 'blur(26px) brightness(0.45)';
        drawCoverMedia(ctx, mediaA, fullBox, -80, -80, CANVAS_W + 160, CANVAS_H + 160);
        ctx.restore();
        ctx.drawImage(mediaA, 0, (CANVAS_H - 608) / 2, CANVAS_W, 608);
      } else {
        const gBlur = ctx.createRadialGradient(540, 960, 120, 540, 960, 980);
        gBlur.addColorStop(0, '#20263A');
        gBlur.addColorStop(1, '#08090F');
        ctx.fillStyle = gBlur;
        ctx.fillRect(0, 0, CANVAS_W, CANVAS_H);
        ctx.fillStyle = '#121826';
        ctx.fillRect(0, 656, CANVAS_W, 608);
        ctx.strokeStyle = 'rgba(255,255,255,0.14)';
        ctx.lineWidth = 2;
        ctx.strokeRect(0, 656, CANVAS_W, 608);
        ctx.fillStyle = 'rgba(255,255,255,0.42)';
        ctx.font = '700 34px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('16:9 CENTERED ON BLUR BED', CANVAS_W / 2, 960);
      }
    } else if (normLayout === 'full_cam') {
      if (mediaA) {
        drawCoverMedia(ctx, mediaA, fcBox, 0, 0, CANVAS_W, CANVAS_H);
      } else {
        const gCam = ctx.createLinearGradient(0, 0, 0, CANVAS_H);
        gCam.addColorStop(0, '#1C1D2E');
        gCam.addColorStop(0.5, '#27243E');
        gCam.addColorStop(1, '#12131C');
        ctx.fillStyle = gCam;
        ctx.fillRect(0, 0, CANVAS_W, CANVAS_H);
        ctx.fillStyle = 'rgba(255,255,255,0.34)';
        ctx.font = '700 34px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('FULLSCREEN FACECAM (9:16)', CANVAS_W / 2, 820);
      }
    } else {
      if (mediaA) {
        drawCoverMedia(ctx, mediaA, gpBox, 0, 0, CANVAS_W, CANVAS_H);
      } else {
        const gFull = ctx.createLinearGradient(0, 0, 0, CANVAS_H);
        gFull.addColorStop(0, '#101A2C');
        gFull.addColorStop(0.5, '#1B253A');
        gFull.addColorStop(1, '#090C14');
        ctx.fillStyle = gFull;
        ctx.fillRect(0, 0, CANVAS_W, CANVAS_H);
        ctx.strokeStyle = 'rgba(56, 189, 248, 0.14)';
        ctx.lineWidth = 3;
        const offset = (t * 50) % 140;
        for (let gy = offset; gy < CANVAS_H; gy += 140) {
          ctx.beginPath();
          ctx.moveTo(0, gy);
          ctx.lineTo(CANVAS_W, gy);
          ctx.stroke();
        }
        ctx.fillStyle = 'rgba(255,255,255,0.34)';
        ctx.font = '700 34px Inter, sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText(
          mode === 'faceless_guide' ? 'FACELESS GUIDE (FULL GAME)' : 'FULLSCREEN GAMEPLAY (9:16)',
          CANVAS_W / 2,
          820
        );
      }
    }

    // 2. Dynamic Hook / Caption Positions matching ClipHavocShort.tsx
    const safeMinY = SAFE_ZONES.top + 60;
    const safeMaxY = CANVAS_H - SAFE_ZONES.bottom - 40;
    let captionY = 1380;
    let hookY = 260;

    if (isSplit) {
      if (facePosition === 'bottom' && mode !== 'comparison_split') {
        captionY = Math.max(safeMinY, Math.min(seamY - 100, safeMaxY));
        hookY = Math.max(safeMinY, Math.min(390, captionY - 140));
      } else {
        captionY = Math.max(safeMinY, Math.min(safeMaxY, seamY));
        hookY = Math.min(safeMaxY, Math.max(safeMinY, captionY + 135));
      }
    } else if (normLayout === 'blurred') {
      captionY = 1440;
      hookY = 340;
    }

    // 3. Optional Hook Pill Preview
    if (hookText && hookText.trim()) {
      ctx.save();
      const txt = hookText.trim().toUpperCase();
      ctx.font = '900 38px Montserrat, Inter, sans-serif';
      const tw = Math.min(800, ctx.measureText(txt).width + 52);
      const bh = 68;
      ctx.fillStyle = '#FFFFFF';
      roundRectPath(ctx, (CANVAS_W - tw) / 2, hookY - bh / 2, tw, bh, 18);
      ctx.fill();
      ctx.fillStyle = '#09090B';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(txt, CANVAS_W / 2, hookY, 760);
      ctx.restore();
    }

    // 4. 60fps Animated Kinetic Captions
    if (activeWords.length > 0) {
      if (styleSpec.pillMode) {
        let activeIdx = activeWords.findIndex((w) => w.start <= t && t <= w.end + 0.12);
        if (activeIdx < 0) activeIdx = 0;
        const startI = Math.max(0, activeIdx - 1);
        const endI = Math.min(activeWords.length, activeIdx + 2);
        const ctxWords = activeWords.slice(startI, endI);

        ctx.save();
        ctx.font = `900 ${styleSpec.fontSizePx}px Montserrat, Inter, sans-serif`;
        const measured = ctxWords.map((w, idx) => {
          const isCur = startI + idx === activeIdx;
          const tw = ctx.measureText(w.text).width;
          const padX = isCur ? 38 : 22;
          return { word: w, isCur, boxW: tw + padX * 2 };
        });
        const gap = 16;
        const totalW = measured.reduce((acc, m) => acc + m.boxW, 0) + gap * (measured.length - 1);
        let curX = (CANVAS_W - totalW) / 2;

        measured.forEach((m) => {
          const isScream = m.word.style === 'scream';
          const accent = isScream ? styleSpec.screamColor : styleSpec.highlightColor;
          const boxH = m.isCur ? 112 : 88;
          const by = captionY - boxH / 2;

          ctx.save();
          if (m.isCur) {
            ctx.fillStyle = 'rgba(20, 24, 34, 0.90)';
            ctx.strokeStyle = accent;
            ctx.lineWidth = 3;
            ctx.shadowColor = accent;
            ctx.shadowBlur = 22;
          } else {
            ctx.fillStyle = 'rgba(14, 18, 26, 0.72)';
            ctx.strokeStyle = 'rgba(255,255,255,0.12)';
            ctx.lineWidth = 2;
          }
          roundRectPath(ctx, curX, by, m.boxW, boxH, m.isCur ? 32 : 18);
          ctx.fill();
          ctx.stroke();

          ctx.shadowBlur = m.isCur ? 14 : 0;
          ctx.fillStyle = m.isCur ? '#FFFFFF' : 'rgba(255,255,255,0.68)';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.font = `900 ${m.isCur ? styleSpec.fontSizePx : Math.round(styleSpec.fontSizePx * 0.85)}px Montserrat, Inter, sans-serif`;
          ctx.fillText(m.word.text, curX + m.boxW / 2, captionY + 2);
          ctx.restore();

          curX += m.boxW + gap;
        });
        ctx.restore();
      } else {
        const maxPerChunk = styleSpec.id === 'viral_pop' ? 2 : 3;
        const chunks: Word[][] = [];
        let cur: Word[] = [];
        for (const w of activeWords) {
          if (cur.length === 0) {
            cur.push(w);
          } else {
            const prev = cur[cur.length - 1];
            const gap = w.start - prev.end;
            const punct = /[.?!,]$/.test(prev.text);
            if (gap > 0.32 || cur.length >= maxPerChunk || punct) {
              chunks.push(cur);
              cur = [w];
            } else {
              cur.push(w);
            }
          }
        }
        if (cur.length) chunks.push(cur);

        let activeChunk = chunks.find((c) => t >= c[0].start && t <= c[c.length - 1].end + 0.16);
        if (!activeChunk) {
          activeChunk = isDemoMode ? chunks[0] || [] : [];
        }

        if (activeChunk.length > 0) {
          const totalChars = activeChunk.reduce((s, w) => s + w.text.length, 0);
          const autoScale = totalChars > 18 ? 0.78 : totalChars > 13 ? 0.88 : 1.0;

          ctx.save();
          const items = activeChunk.map((w) => {
            const isCur = w.start <= t && t <= w.end;
            const isScream = w.style === 'scream';
            const fSize = Math.round((isScream ? styleSpec.fontSizePx * 1.08 : styleSpec.fontSizePx) * autoScale);
            ctx.font = `900 ${fSize}px Montserrat, Inter, sans-serif`;
            const tw = ctx.measureText(w.text).width;
            const elapsed = Math.max(0, t - w.start);
            const pop = isCur ? 1.0 + Math.max(0, 0.12 * Math.exp(-elapsed * 9)) : 1.0;
            return { w, isCur, isScream, fSize, tw, pop };
          });

          const gap = 22;
          const rowW = items.reduce((a, b) => a + b.tw, 0) + gap * Math.max(0, items.length - 1);
          let drawX = (CANVAS_W - rowW) / 2;

          items.forEach((it) => {
            const centerX = drawX + it.tw / 2;
            ctx.save();
            ctx.translate(centerX, captionY);
            ctx.scale(it.pop, it.pop);
            ctx.font = `900 ${it.fSize}px Montserrat, Inter, sans-serif`;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';

            const color =
              it.w.style === 'profanity'
                ? '#FF2A2A'
                : it.isScream
                ? styleSpec.screamColor
                : it.isCur
                ? styleSpec.highlightColor
                : styleSpec.baseColor;

            ctx.lineJoin = 'round';
            ctx.miterLimit = 2;
            ctx.lineWidth = Math.max(8, styleSpec.strokeWidth * 3.2);
            ctx.strokeStyle = '#000000';
            ctx.strokeText(it.w.text, 0, 0);

            if (it.isCur || it.isScream) {
              ctx.shadowColor = color;
              ctx.shadowBlur = 22;
            }
            ctx.fillStyle = color;
            ctx.fillText(it.w.text, 0, 0);
            ctx.restore();

            drawX += it.tw + gap;
          });
          ctx.restore();
        }
      }
    }

    // 5. Optional Gaming Hype badge preview
    if (styleSpec.badges && gameBadge.trim()) {
      ctx.save();
      ctx.font = '900 32px Montserrat, Inter, sans-serif';
      ctx.fillStyle = '#FF66C4';
      ctx.shadowColor = '#FF66C4';
      ctx.shadowBlur = 18;
      ctx.textAlign = 'center';
      ctx.fillText(gameBadge.trim().toUpperCase(), CANVAS_W / 2, 1730);
      ctx.restore();
    }

    // 6. Preview-Only Safe Area Overlay Toggle
    if (showSafeZones) {
      ctx.save();
      ctx.fillStyle = 'rgba(239, 68, 68, 0.16)';
      ctx.fillRect(0, 0, CANVAS_W, SAFE_ZONES.top);
      ctx.fillRect(CANVAS_W - SAFE_ZONES.right, SAFE_ZONES.top, SAFE_ZONES.right, CANVAS_H - SAFE_ZONES.top - SAFE_ZONES.bottom);
      ctx.fillRect(0, CANVAS_H - SAFE_ZONES.bottom, CANVAS_W, SAFE_ZONES.bottom);

      ctx.strokeStyle = '#00F0FF';
      ctx.lineWidth = 5;
      ctx.setLineDash([18, 12]);
      ctx.strokeRect(
        SAFE_ZONES.left,
        SAFE_ZONES.top,
        CANVAS_W - SAFE_ZONES.left - SAFE_ZONES.right,
        CANVAS_H - SAFE_ZONES.top - SAFE_ZONES.bottom
      );

      ctx.setLineDash([]);
      ctx.font = '700 26px JetBrains Mono, monospace';
      ctx.fillStyle = 'rgba(255,255,255,0.85)';
      ctx.textAlign = 'center';
      ctx.fillText('TOP SAFE ZONE (PREVIEW ONLY)', CANVAS_W / 2, 150);
      ctx.fillText('SAFE INNER BOUNDS', CANVAS_W / 2, SAFE_ZONES.top + 38);
      ctx.fillText('BOTTOM DESCRIPTION / REELS UI', CANVAS_W / 2, CANVAS_H - 320);
      ctx.restore();
    }
  };

  // Repaint immediately whenever any visual prop changes
  useEffect(() => {
    drawFrameRef.current(playTimeRef.current);
  }, [
    captionStyle,
    layoutPreset,
    faceSizePercent,
    facePosition,
    facecamCrop,
    gameplayCrop,
    activeWords,
    mode,
    hookText,
    gameBadge,
    labelA,
    labelB,
    imgLoaded,
    videoAReady,
    videoBReady,
    showSafeZones,
  ]);

  const seekToTime = useCallback(
    (rawT: number, emitImmediate = true) => {
      const clamped = Math.max(0, Math.min(totalDur, rawT));
      playTimeRef.current = clamped;
      const intervals = playIntervalsRef.current;
      if (intervals.length > 0) {
        const idx = intervals.findIndex((s) => clamped >= s.start - 0.05 && clamped <= s.end + 0.05);
        if (idx >= 0) activeSegIdxRef.current = idx;
      }
      const vidA = videoARef.current;
      if (vidA && !videoAError && vidA.readyState >= 1) {
        try {
          if (Math.abs(vidA.currentTime - clamped) > 0.02) {
            vidA.currentTime = clamped;
          }
        } catch {
          // ignore seek before ready
        }
      }
      const vidB = videoBRef.current;
      if (vidB && vidB.readyState >= 1) {
        try {
          if (Math.abs(vidB.currentTime - clamped) > 0.02) {
            vidB.currentTime = clamped;
          }
        } catch {
          // ignore
        }
      }
      drawFrameRef.current(clamped);
      if (emitImmediate) {
        emitTime(clamped, true);
      }
    },
    [totalDur, videoAError, emitTime]
  );

  // Sync externalTime changes (filmstrip scrub, word click, arrow nudge)
  useEffect(() => {
    if (externalTime === undefined || Number.isNaN(externalTime)) return;
    if (Math.abs(externalTime - playTimeRef.current) > 0.03) {
      seekToTime(externalTime, false);
      setCurrentTime(externalTime);
    }
  }, [externalTime, seekToTime]);

  // HTML5 <video> events (metadata, ready, seeked, error)
  useEffect(() => {
    const vidA = videoARef.current;
    if (!vidA || !sourceVideoUrl) return;

    const handleLoadedMeta = () => {
      const d = Number.isFinite(vidA.duration) ? vidA.duration : 0;
      if (d > 0) setVideoDur(d);
      vidA.playbackRate = Math.max(0.5, Math.min(2.0, Number(playbackSpeed || 1.0)));
      vidA.muted = isMuted;
      const startTarget =
        externalTime !== undefined
          ? externalTime
          : playIntervalsRef.current[0]?.start ?? trimStartSec ?? 0;
      const bounded = d > 0 ? Math.max(0, Math.min(d - 0.02, startTarget)) : Math.max(0, startTarget);
      playTimeRef.current = bounded;
      try {
        vidA.currentTime = bounded;
      } catch {
        // ignore
      }
    };

    const handleCanDraw = () => {
      if (vidA.videoWidth > 0) {
        setVideoAReady(true);
        drawFrameRef.current(vidA.currentTime || playTimeRef.current);
      }
    };

    const handleSeeked = () => {
      if (vidA.videoWidth > 0) {
        setVideoAReady(true);
      }
      drawFrameRef.current(vidA.currentTime);
    };

    const handleError = () => {
      setVideoAError(true);
      setVideoAReady(false);
    };

    vidA.addEventListener('loadedmetadata', handleLoadedMeta);
    vidA.addEventListener('loadeddata', handleCanDraw);
    vidA.addEventListener('canplay', handleCanDraw);
    vidA.addEventListener('seeked', handleSeeked);
    vidA.addEventListener('error', handleError);

    return () => {
      vidA.removeEventListener('loadedmetadata', handleLoadedMeta);
      vidA.removeEventListener('loadeddata', handleCanDraw);
      vidA.removeEventListener('canplay', handleCanDraw);
      vidA.removeEventListener('seeked', handleSeeked);
      vidA.removeEventListener('error', handleError);
    };
  }, [sourceVideoUrl]);

  useEffect(() => {
    const vidB = videoBRef.current;
    if (!vidB || !sourceVideoBUrl) return;
    const handleCanDrawB = () => {
      if (vidB.videoWidth > 0) {
        setVideoBReady(true);
        try {
          vidB.currentTime = playTimeRef.current;
        } catch {
          // ignore
        }
        drawFrameRef.current(playTimeRef.current);
      }
    };
    const handleSeekedB = () => {
      drawFrameRef.current(playTimeRef.current);
    };
    vidB.addEventListener('loadeddata', handleCanDrawB);
    vidB.addEventListener('canplay', handleCanDrawB);
    vidB.addEventListener('seeked', handleSeekedB);
    return () => {
      vidB.removeEventListener('loadeddata', handleCanDrawB);
      vidB.removeEventListener('canplay', handleCanDrawB);
      vidB.removeEventListener('seeked', handleSeekedB);
    };
  }, [sourceVideoBUrl]);

  // 60fps Playback Loop: requestVideoFrameCallback + requestAnimationFrame
  useEffect(() => {
    const vidA = videoARef.current;
    const vidB = videoBRef.current;
    const useVideoDriver = Boolean(sourceVideoUrl && vidA && !videoAError);

    if (!isPlaying) {
      if (vidA && !vidA.paused) {
        vidA.pause();
      }
      if (vidB && !vidB.paused) {
        vidB.pause();
      }
      if (useVideoDriver && vidA) {
        playTimeRef.current = vidA.currentTime;
        emitTime(vidA.currentTime, true);
        drawFrameRef.current(vidA.currentTime);
      }
      return;
    }

    if (useVideoDriver && vidA) {
      const intervals = playIntervalsRef.current;
      if (intervals.length > 0) {
        const curIdx = Math.min(activeSegIdxRef.current, intervals.length - 1);
        const curSeg = intervals[curIdx];
        const tNow = vidA.currentTime;
        if (tNow >= curSeg.end - 0.04 || tNow < curSeg.start - 0.08) {
          const matchIdx = intervals.findIndex((s) => tNow >= s.start - 0.05 && tNow < s.end - 0.04);
          if (matchIdx >= 0) {
            activeSegIdxRef.current = matchIdx;
          } else {
            activeSegIdxRef.current = 0;
            vidA.currentTime = intervals[0].start;
            if (vidB && vidB.readyState >= 1) vidB.currentTime = intervals[0].start;
          }
        }
      } else if (totalDur > 0 && vidA.currentTime >= totalDur - 0.04) {
        vidA.currentTime = 0;
        if (vidB && vidB.readyState >= 1) vidB.currentTime = 0;
      }

      const startPlay = async () => {
        try {
          vidA.muted = isMuted;
          await vidA.play();
        } catch {
          try {
            vidA.muted = true;
            setIsMuted(true);
            await vidA.play();
          } catch {
            // fallback handled cleanly if browser blocks playback
          }
        }
        if (vidB && sourceVideoBUrl) {
          try {
            vidB.muted = true;
            vidB.currentTime = vidA.currentTime;
            await vidB.play();
          } catch {
            // ignore
          }
        }
      };
      void startPlay();

      let rafId = 0;
      let vfcId = 0;
      let cancelled = false;
      const vidAny = vidA as any;
      const hasVfc = typeof vidAny.requestVideoFrameCallback === 'function';

      const stepPlayback = () => {
        if (cancelled) return;
        let t = vidA.currentTime;
        const ivs = playIntervalsRef.current;
        if (ivs.length > 0) {
          const idx = Math.max(0, Math.min(activeSegIdxRef.current, ivs.length - 1));
          const seg = ivs[idx];
          if (t >= seg.end - 0.025) {
            const nextIdx = (idx + 1) % ivs.length;
            activeSegIdxRef.current = nextIdx;
            const nextStart = ivs[nextIdx].start;
            vidA.currentTime = nextStart;
            if (vidB && vidB.readyState >= 1) vidB.currentTime = nextStart;
            t = nextStart;
            emitTime(t, true);
          }
        } else if (vidA.ended || (totalDur > 0 && t >= totalDur - 0.02)) {
          vidA.currentTime = 0;
          if (vidB && vidB.readyState >= 1) vidB.currentTime = 0;
          t = 0;
          emitTime(t, true);
        }

        if (vidB && vidB.readyState >= 1 && Math.abs(vidB.currentTime - t) > 0.12) {
          vidB.currentTime = t;
        }

        playTimeRef.current = t;
        drawFrameRef.current(t);
        emitTime(t, false);
      };

      const onVfc = () => {
        if (cancelled) return;
        stepPlayback();
        vfcId = vidAny.requestVideoFrameCallback(onVfc);
      };
      if (hasVfc) {
        vfcId = vidAny.requestVideoFrameCallback(onVfc);
      }

      const onRaf = () => {
        if (cancelled) return;
        stepPlayback();
        rafId = requestAnimationFrame(onRaf);
      };
      rafId = requestAnimationFrame(onRaf);

      return () => {
        cancelled = true;
        cancelAnimationFrame(rafId);
        if (hasVfc && typeof vidAny.cancelVideoFrameCallback === 'function') {
          try {
            vidAny.cancelVideoFrameCallback(vfcId);
          } catch {
            // ignore
          }
        }
      };
    }

    // Fallback 60fps requestAnimationFrame timer (Create Clips demo mode or unavailable video)
    let rafId = 0;
    let lastTs = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - lastTs) / 1000) * Math.max(0.5, Math.min(2.0, playbackSpeed || 1.0));
      lastTs = now;
      let nextT = playTimeRef.current + dt;
      const ivs = playIntervalsRef.current;
      if (ivs.length > 0) {
        const idx = Math.max(0, Math.min(activeSegIdxRef.current, ivs.length - 1));
        const seg = ivs[idx];
        if (nextT >= seg.end) {
          const nextIdx = (idx + 1) % ivs.length;
          activeSegIdxRef.current = nextIdx;
          nextT = ivs[nextIdx].start;
        }
      } else if (nextT >= totalDur) {
        nextT = isDemoMode ? activeWords[0]?.start ?? 0 : 0;
      }
      playTimeRef.current = nextT;
      drawFrameRef.current(nextT);
      emitTime(nextT, false);
      rafId = requestAnimationFrame(tick);
    };
    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [isPlaying, sourceVideoUrl, sourceVideoBUrl, videoAError, totalDur, isDemoMode, activeWords, playbackSpeed, isMuted, emitTime]);

  return (
    <div className="flex flex-col items-center gap-2.5 w-full">
      {/* 9:16 Phone Canvas Stage */}
      <div
        className={`relative rounded-2xl overflow-hidden border border-white/15 bg-black shadow-2xl ${
          compact ? 'w-[220px]' : 'w-[260px]'
        } aspect-[9/16]`}
      >
        {sourceVideoUrl && (
          <video
            ref={videoARef}
            src={sourceVideoUrl}
            crossOrigin="anonymous"
            playsInline
            preload="auto"
            muted={isMuted}
            aria-hidden="true"
            tabIndex={-1}
            style={{
              position: 'absolute',
              width: 2,
              height: 2,
              opacity: 0.001,
              pointerEvents: 'none',
              overflow: 'hidden',
            }}
          />
        )}
        {sourceVideoBUrl && mode === 'comparison_split' && (
          <video
            ref={videoBRef}
            src={sourceVideoBUrl}
            crossOrigin="anonymous"
            playsInline
            preload="auto"
            muted
            aria-hidden="true"
            tabIndex={-1}
            style={{
              position: 'absolute',
              width: 2,
              height: 2,
              opacity: 0.001,
              pointerEvents: 'none',
              overflow: 'hidden',
            }}
          />
        )}

        <canvas
          ref={canvasRef}
          width={CANVAS_W}
          height={CANVAS_H}
          className="w-full h-full block"
        />

        {/* Top floating Safe Area pill */}
        <button
          type="button"
          onClick={onToggleSafeZones}
          title="Preview-only safe area guide (never burned into final MP4)"
          className={`absolute top-2.5 right-2.5 px-2.5 py-1 rounded-full text-[10px] font-semibold flex items-center gap-1 border backdrop-blur-md transition ${
            showSafeZones
              ? 'bg-cyan-500/25 border-cyan-400 text-cyan-200'
              : 'bg-black/65 border-white/15 text-zinc-300 hover:text-white'
          }`}
        >
          <Shield className="w-3 h-3" />
          Safe Area
        </button>

        {showSafeZones && (
          <div className="absolute bottom-2 left-1/2 -translate-x-1/2 px-2 py-0.5 rounded bg-black/80 border border-cyan-400/40 text-[9px] font-mono text-cyan-300 whitespace-nowrap">
            Preview only • Never burned into MP4
          </div>
        )}
      </div>

      {/* Zero-cost Scrubber, Play/Pause & Mute/Unmute */}
      <div className="w-full max-w-[260px] flex items-center gap-1.5 bg-dark-control/80 border border-white/10 rounded-xl px-2 py-1.5">
        <button
          type="button"
          onClick={() => setIsPlaying((p) => !p)}
          className="p-1.5 rounded-lg bg-white/5 hover:bg-white/15 text-zinc-100 transition"
          title={isPlaying ? 'Pause preview (Space)' : 'Play preview (Space)'}
        >
          {isPlaying ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
        </button>
        <button
          type="button"
          onClick={() => setIsMuted((m) => !m)}
          className={`p-1.5 rounded-lg transition ${
            isMuted
              ? 'bg-red-500/15 text-red-300 hover:bg-red-500/25'
              : 'bg-white/5 text-zinc-200 hover:bg-white/15'
          }`}
          title={isMuted ? 'Unmute audio' : 'Mute audio'}
          aria-label={isMuted ? 'Unmute audio' : 'Mute audio'}
        >
          {isMuted ? <VolumeX className="w-3.5 h-3.5" /> : <Volume2 className="w-3.5 h-3.5" />}
        </button>
        <input
          type="range"
          min={0}
          max={Math.max(0.5, totalDur)}
          step={0.05}
          value={Math.min(Math.max(0.5, totalDur), currentTime)}
          onChange={(e) => {
            const val = parseFloat(e.target.value);
            seekToTime(val, true);
          }}
          className="flex-1 accent-amber-500 h-1.5 cursor-pointer min-w-0"
        />
        <span className="text-[11px] font-mono-numbers text-zinc-400 w-10 text-right shrink-0">
          {currentTime.toFixed(1)}s
        </span>
        <button
          type="button"
          onClick={() => {
            const resetT = playIntervals[0]?.start ?? 0;
            activeSegIdxRef.current = 0;
            seekToTime(resetT, true);
          }}
          className="p-1 rounded hover:bg-white/10 text-zinc-400 hover:text-white shrink-0"
          title="Jump to start"
        >
          <RotateCcw className="w-3 h-3" />
        </button>
      </div>
    </div>
  );
};
