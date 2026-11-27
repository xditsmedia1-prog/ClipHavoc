import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Pause, Play, RotateCcw, Shield } from 'lucide-react';
import { CAPTION_STYLES, SAMPLE_PREVIEW_WORDS, normalizeCaptionStyleId } from '../presets';
import { CaptionStyleId, CropBox, LayoutPresetId, ModeId, Word } from '../types';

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

function drawCoverImage(
  ctx: CanvasRenderingContext2D,
  img: HTMLImageElement,
  crop: CropBox,
  dx: number,
  dy: number,
  dw: number,
  dh: number
) {
  const iw = img.naturalWidth || 1920;
  const ih = img.naturalHeight || 1080;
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
  ctx.drawImage(img, sx, sy, sw, sh, dx, dy, dw, dh);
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
  showSafeZones,
  onToggleSafeZones,
  compact = false,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const [imgLoaded, setImgLoaded] = useState(false);
  const [isPlaying, setIsPlaying] = useState(true);
  const [currentTime, setCurrentTime] = useState(0.7);
  const playTimeRef = useRef(0.7);

  const activeWords = useMemo<Word[]>(() => {
    const raw = words && words.length > 0 ? words : SAMPLE_PREVIEW_WORDS;
    return raw.map((w) => ({
      text: String(w.text || w.word || '').trim().toUpperCase(),
      start: Number(w.start || 0),
      end: Number(w.end || (Number(w.start || 0) + 0.35)),
      style: w.style || 'normal',
    })).filter((w) => w.text.length > 0);
  }, [words]);

  const totalDur = useMemo(() => {
    if (activeWords.length === 0) return 8.0;
    const last = activeWords[activeWords.length - 1];
    return Math.max(4.0, Math.min(20.0, last.end + 0.6));
  }, [activeWords]);

  // Keep scrubber bounded cleanly whenever trim/speed shrinks totalDur while paused
  useEffect(() => {
    if (playTimeRef.current > totalDur) {
      const clamped = activeWords[0]?.start ?? 0;
      playTimeRef.current = clamped;
      setCurrentTime(clamped);
    }
  }, [totalDur, activeWords]);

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

  useEffect(() => {
    if (!isPlaying) return;
    let rafId = 0;
    let lastTs = performance.now();

    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - lastTs) / 1000);
      lastTs = now;
      playTimeRef.current += dt;
      if (playTimeRef.current >= totalDur) {
        playTimeRef.current = activeWords[0]?.start ?? 0;
      }
      setCurrentTime(playTimeRef.current);
      rafId = requestAnimationFrame(tick);
    };
    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [isPlaying, totalDur, activeWords]);

  // Paint frame on Canvas 2D whenever state updates (60fps during playback, 0ms on prop changes)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const t = currentTime;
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
        ? (faceSizePercent !== undefined ? facePaneH : Math.round(CANVAS_H * 0.5))
        : facePosition === 'bottom'
        ? CANVAS_H - facePaneH
        : facePaneH;

    const normStyleId = normalizeCaptionStyleId(captionStyle);
    const styleSpec =
      CAPTION_STYLES.find((s) => s.id === normStyleId) || CAPTION_STYLES[0];

    ctx.clearRect(0, 0, CANVAS_W, CANVAS_H);
    ctx.fillStyle = '#07080D';
    ctx.fillRect(0, 0, CANVAS_W, CANVAS_H);

    const frameImg = imgLoaded ? imgRef.current : null;
    const fcBox: CropBox = facecamCrop || { x: 0.74, y: 0.02, w: 0.25, h: 0.3 };
    const gpBox: CropBox = gameplayCrop || { x: 0.08, y: 0.0, w: 0.58, h: 1.0 };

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
      if (frameImg) {
        drawCoverImage(ctx, frameImg, mode === 'comparison_split' ? gpBox : fcBox, 0, topY, CANVAS_W, topH);
      } else {
        const gTop = ctx.createLinearGradient(0, topY, CANVAS_W, topY + topH);
        gTop.addColorStop(0, '#1C1D2E');
        gTop.addColorStop(0.5, '#27243E');
        gTop.addColorStop(1, '#12131C');
        ctx.fillStyle = gTop;
        ctx.fillRect(0, topY, CANVAS_W, topH);
        // Subtle stylized silhouette for facecam pane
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
      if (frameImg) {
        drawCoverImage(ctx, frameImg, gpBox, 0, botY, CANVAS_W, botH);
      } else {
        const gBot = ctx.createLinearGradient(0, botY, CANVAS_W, botY + botH);
        gBot.addColorStop(0, '#0F1A2B');
        gBot.addColorStop(0.5, '#192236');
        gBot.addColorStop(1, '#090D16');
        ctx.fillStyle = gBot;
        ctx.fillRect(0, botY, CANVAS_W, botH);

        // Moving subtle horizon lines so motion reads cleanly at 60fps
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

      // Comparison A/B badges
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
      if (frameImg) {
        ctx.save();
        ctx.filter = 'blur(26px) brightness(0.45)';
        drawCoverImage(ctx, frameImg, { x: 0, y: 0, w: 1, h: 1 }, -80, -80, CANVAS_W + 160, CANVAS_H + 160);
        ctx.restore();
        ctx.drawImage(frameImg, 0, (CANVAS_H - 608) / 2, CANVAS_W, 608);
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
      if (frameImg) {
        drawCoverImage(ctx, frameImg, fcBox, 0, 0, CANVAS_W, CANVAS_H);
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
      // full_game
      if (frameImg) {
        drawCoverImage(ctx, frameImg, gpBox, 0, 0, CANVAS_W, CANVAS_H);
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
        // Glow Pill: active word in glass pill + +/-1 context words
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
        // Chunked kinetic stroke captions (viral_pop, gaming_hype, reach_zero_logo)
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
        if (!activeChunk) activeChunk = chunks[0] || [];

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

          // Thick black outline matching Remotion stroke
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

    // 5. Optional Gaming Hype badge preview (matching gaming_hype preset)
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

    // 6. Preview-Only Safe Area Overlay Toggle (NEVER burned into final MP4)
    if (showSafeZones) {
      ctx.save();
      // Shaded blocked TikTok / Reels UI regions
      ctx.fillStyle = 'rgba(239, 68, 68, 0.16)';
      ctx.fillRect(0, 0, CANVAS_W, SAFE_ZONES.top); // Top bar
      ctx.fillRect(CANVAS_W - SAFE_ZONES.right, SAFE_ZONES.top, SAFE_ZONES.right, CANVAS_H - SAFE_ZONES.top - SAFE_ZONES.bottom); // Right action rail
      ctx.fillRect(0, CANVAS_H - SAFE_ZONES.bottom, CANVAS_W, SAFE_ZONES.bottom); // Bottom UI overlay

      // Dashed cyan safe inner rectangle
      ctx.strokeStyle = '#00F0FF';
      ctx.lineWidth = 5;
      ctx.setLineDash([18, 12]);
      ctx.strokeRect(
        SAFE_ZONES.left,
        SAFE_ZONES.top,
        CANVAS_W - SAFE_ZONES.left - SAFE_ZONES.right,
        CANVAS_H - SAFE_ZONES.top - SAFE_ZONES.bottom
      );

      // Tiny preview-only labels
      ctx.setLineDash([]);
      ctx.font = '700 26px JetBrains Mono, monospace';
      ctx.fillStyle = 'rgba(255,255,255,0.85)';
      ctx.textAlign = 'center';
      ctx.fillText('TOP SAFE ZONE (PREVIEW ONLY)', CANVAS_W / 2, 150);
      ctx.fillText('SAFE INNER BOUNDS', CANVAS_W / 2, SAFE_ZONES.top + 38);
      ctx.fillText('BOTTOM DESCRIPTION / REELS UI', CANVAS_W / 2, CANVAS_H - 320);
      ctx.restore();
    }
  }, [
    currentTime,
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
    showSafeZones,
  ]);

  return (
    <div className="flex flex-col items-center gap-2.5 w-full">
      {/* 9:16 Phone Canvas Stage */}
      <div
        className={`relative rounded-2xl overflow-hidden border border-white/15 bg-black shadow-2xl ${
          compact ? 'w-[220px]' : 'w-[260px]'
        } aspect-[9/16]`}
      >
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

      {/* Zero-cost Scrubber & Play/Pause */}
      <div className="w-full max-w-[260px] flex items-center gap-2 bg-dark-control/80 border border-white/10 rounded-xl px-2.5 py-1.5">
        <button
          type="button"
          onClick={() => setIsPlaying((p) => !p)}
          className="p-1.5 rounded-lg bg-white/5 hover:bg-white/15 text-zinc-100 transition"
          title={isPlaying ? 'Pause preview' : 'Play preview'}
        >
          {isPlaying ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
        </button>
        <input
          type="range"
          min={0}
          max={totalDur}
          step={0.05}
          value={currentTime}
          onChange={(e) => {
            const val = parseFloat(e.target.value);
            playTimeRef.current = val;
            setCurrentTime(val);
          }}
          className="flex-1 accent-amber-500 h-1.5 cursor-pointer"
        />
        <span className="text-[11px] font-mono-numbers text-zinc-400 w-10 text-right">
          {currentTime.toFixed(1)}s
        </span>
        <button
          type="button"
          onClick={() => {
            playTimeRef.current = 0;
            setCurrentTime(0);
          }}
          className="p-1 rounded hover:bg-white/10 text-zinc-400 hover:text-white"
          title="Reset preview"
        >
          <RotateCcw className="w-3 h-3" />
        </button>
      </div>
    </div>
  );
};
