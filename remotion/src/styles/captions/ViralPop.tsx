import React from 'react';
import { spring, interpolate } from 'remotion';
import { Word } from '../../types';
import { CaptionPluginProps } from './types';
import { CENTER_W } from '../../theme';

export const ViralPop: React.FC<CaptionPluginProps> = ({
  words = [],
  currentTime,
  fps,
  captionX = 540,
  captionY = 960,
  styleConfig,
  alphaSlotReveal = false,
}) => {
  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 96;
  const screamFontSize = styleConfig?.typography?.screamFontSize || 108;
  const activeWordColor = styleConfig?.typography?.activeWordColor || styleConfig?.typography?.accentColor || '#FFE600';
  const inactiveWordColor = styleConfig?.typography?.inactiveWordColor || '#FFFFFF';
  const profanityColor = styleConfig?.typography?.profanityColor || '#FF2A2A';
  const strokeWidth = styleConfig?.typography?.strokeWidth ?? 4;

  const activeWordGlow =
    styleConfig?.typography?.activeWordGlow ||
    '0 0 24px rgba(255, 230, 0, 0.9), 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';
  const screamGlow =
    styleConfig?.typography?.screamGlow ||
    '0 0 28px #FF2A2A, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';
  const profanityGlow =
    styleConfig?.typography?.profanityGlow ||
    '0 0 24px #FF2A2A, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';
  const normalGlow =
    styleConfig?.typography?.normalGlow ||
    '0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000';

  // Chunks words into 1-2 words per punch-burst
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
        if (gap > 0.28 || currentChunk.length >= 2 || endsPunct) {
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

  const activeChunkIndex = React.useMemo(() => {
    return chunks.findIndex((c) => {
      const chunkStart = c[0].start;
      const chunkEnd = c[c.length - 1].end;
      return currentTime >= chunkStart && currentTime <= chunkEnd + 0.12;
    });
  }, [chunks, currentTime]);

  const activeWordsToDisplay = activeChunkIndex >= 0 ? chunks[activeChunkIndex] : [];

  if (activeWordsToDisplay.length === 0) {
    return null;
  }

  return (
    <div
      key={`viral-pop-chunk-${activeChunkIndex}`}
      style={{
        position: 'absolute',
        top: captionY,
        left: captionX,
        width: CENTER_W,
        transform: 'translate(-50%, -50%)',
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '20px 32px',
        overflow: 'visible',
        zIndex: 25,
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          maxWidth: CENTER_W,
          width: '100%',
          boxSizing: 'border-box',
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          alignItems: 'center',
          gap: 20,
          lineHeight: 1.1,
          overflow: 'visible',
        }}
      >
        {activeWordsToDisplay.map((w, i) => {
          const isCurrent = w.start <= currentTime && currentTime <= w.end;
          const isScream = w.style === 'scream';
          const isProfanity = w.style === 'profanity';
          const isSpoken = currentTime >= w.start;

          const opacity = alphaSlotReveal ? (isSpoken ? 1 : 0) : 1;

          const wordFrame = Math.max(0, (currentTime - w.start) * fps);
          const springVal = spring({
            frame: wordFrame,
            fps,
            config: { damping: 14, mass: 0.6, stiffness: 220 },
          });

          const scale = isCurrent
            ? interpolate(springVal, [0, 1], [0.88, 1.08], {
                extrapolateLeft: 'clamp',
                extrapolateRight: 'clamp',
              })
            : 1.0;

          let color = inactiveWordColor;
          let glow = normalGlow;
          const fontSize = isScream ? screamFontSize : baseFontSize;

          if (isProfanity) {
            color = profanityColor;
            glow = profanityGlow;
          } else if (isCurrent) {
            color = activeWordColor;
            glow = isScream ? screamGlow : activeWordGlow;
          } else {
            color = inactiveWordColor;
            glow = normalGlow;
          }

          return (
            <span
              key={`vp-word-${activeChunkIndex}-${i}-${w.text}`}
              style={{
                fontFamily,
                fontWeight: 900,
                fontSize,
                color,
                textShadow: glow,
                WebkitTextStroke: `${strokeWidth}px #000000`,
                paintOrder: 'stroke fill',
                transform: `scale(${scale})`,
                transformOrigin: 'center center',
                letterSpacing: '-0.02em',
                textTransform: 'uppercase',
                display: 'inline-block',
                opacity,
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
