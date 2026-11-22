import React from 'react';
import { interpolate, spring } from 'remotion';
import { Word } from '../../types';
import { CaptionPluginProps } from './types';
import { CENTER_W } from '../../theme';

export const GlowPill: React.FC<CaptionPluginProps> = ({
  words = [],
  currentTime,
  fps,
  captionX = 540,
  captionY = 960,
  styleConfig,
  alphaSlotReveal = true,
}) => {
  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 76;
  const screamFontSize = styleConfig?.typography?.screamFontSize || 84;
  const activeWordColor = styleConfig?.typography?.activeWordColor || '#FFFFFF';
  const inactiveWordColor = styleConfig?.typography?.inactiveWordColor || 'rgba(255, 255, 255, 0.65)';
  const accentColor = styleConfig?.typography?.accentColor || '#FFE600';

  // Find active word index
  const activeWordIdx = words.findIndex(
    (w) => w.start <= currentTime && currentTime <= w.end + 0.1
  );

  if (activeWordIdx < 0) {
    return null;
  }

  // ±1 word context (slice from max(0, activeWordIdx - 1) to min(words.length, activeWordIdx + 2))
  const startIdx = Math.max(0, activeWordIdx - 1);
  const endIdx = Math.min(words.length, activeWordIdx + 2);
  const contextWords = words.slice(startIdx, endIdx);

  // Auto-scale font down if total line length exceeds standard width to guarantee fit within CENTER_W (696px)
  const totalChars = contextWords.reduce((acc, w) => acc + w.text.length, 0);
  const pillScale = totalChars > 20 ? 0.76 : totalChars > 15 ? 0.84 : totalChars > 11 ? 0.90 : 1.0;
  const scaledBaseFontSize = Math.round(baseFontSize * pillScale);
  const scaledScreamFontSize = Math.round(screamFontSize * pillScale);

  return (
    <div
      style={{
        position: 'absolute',
        top: captionY,
        left: captionX,
        width: CENTER_W,
        transform: 'translate(-50%, -50%)',
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '20px 24px',
        overflow: 'visible',
        zIndex: 25,
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          maxWidth: CENTER_W,
          width: '100%',
          display: 'flex',
          justifyContent: 'center',
          alignItems: 'center',
          gap: 14,
          overflow: 'visible',
          boxSizing: 'border-box',
        }}
      >
        {contextWords.map((w, i) => {
          const globalIdx = startIdx + i;
          const isCurrent = globalIdx === activeWordIdx;
          const isSpoken = currentTime >= w.start;
          const isScream = w.style === 'scream';

          // Alpha slot reveal: unspoken upcoming context words rendered at opacity: 0
          const opacity = alphaSlotReveal ? (isSpoken ? (isCurrent ? 1 : 0.6) : 0) : isCurrent ? 1 : 0.6;

          const wordElapsed = Math.max(0, (currentTime - w.start) * fps);
          const popSpring = isCurrent
            ? spring({
                frame: wordElapsed,
                fps,
                config: { damping: 16, mass: 0.5, stiffness: 240 },
              })
            : 1.0;

          const scale = isCurrent ? interpolate(popSpring, [0, 1], [0.94, 1.04]) : 1.0;
          const fontSize = isScream ? scaledScreamFontSize : scaledBaseFontSize;

          if (isCurrent) {
            return (
              <div
                key={`glow-pill-${globalIdx}-${w.text}`}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  background: 'rgba(20, 24, 34, 0.85)',
                  border: `2px solid ${accentColor}`,
                  borderRadius: 32,
                  padding: '10px 24px',
                  boxShadow: `0 0 20px ${accentColor}66, 0 4px 16px rgba(0,0,0,0.85)`,
                  transform: `scale(${scale})`,
                  transformOrigin: 'center center',
                  opacity,
                }}
              >
                <span
                  style={{
                    fontFamily,
                    fontWeight: 900,
                    fontSize,
                    color: activeWordColor,
                    letterSpacing: '-0.02em',
                    textTransform: 'uppercase',
                    lineHeight: 1.1,
                    textShadow: `0 0 16px ${accentColor}`,
                  }}
                >
                  {w.text}
                </span>
              </div>
            );
          }

          return (
            <span
              key={`glow-ctx-${globalIdx}-${w.text}`}
              style={{
                fontFamily,
                fontWeight: 800,
                fontSize: Math.round(fontSize * 0.88),
                color: inactiveWordColor,
                letterSpacing: '-0.01em',
                textTransform: 'uppercase',
                opacity,
                lineHeight: 1.1,
                display: 'inline-flex',
                alignItems: 'center',
                backgroundColor: 'rgba(14, 18, 26, 0.72)',
                padding: '6px 14px',
                borderRadius: 18,
                border: '1px solid rgba(255, 255, 255, 0.08)',
                textShadow:
                  '0 0 10px #000000, 0 2px 8px rgba(0,0,0,0.95), -1px -1px 0 #000, 1px -1px 0 #000, -1px 1px 0 #000, 1px 1px 0 #000',
              }}
            >
              {w.text}
            </span>
          );
        })}
      </div>
    </div>
  );
};
