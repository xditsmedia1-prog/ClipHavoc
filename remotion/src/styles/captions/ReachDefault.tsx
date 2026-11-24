import React from 'react';
import { Word } from '../../types';
import { CaptionPluginProps } from './types';
import { getWordTypographyStyle } from '../../presets/layoutPresets';

export const ReachDefault: React.FC<CaptionPluginProps> = ({
  words = [],
  currentTime,
  fps,
  maxWidth = 860,
  textStyle,
  styleConfig,
  alphaSlotReveal = false,
}) => {
  // Typography styling from preset
  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 82;
  const screamFontSize = styleConfig?.typography?.screamFontSize || 90;
  const bounceOnActive = styleConfig?.typography?.bounceOnActive ?? true;
  const strokeWidth = styleConfig?.typography?.strokeWidth ?? 3;

  const baseColor = textStyle?.baseColor || styleConfig?.typography?.inactiveWordColor || '#FFFFFF';
  const highlightColor = textStyle?.highlightColor || styleConfig?.typography?.accentColor || styleConfig?.typography?.activeWordColor || '#FFD400';
  const effect = textStyle?.effect || 'normal';

  // 1. Chunking with Gap Protection & Punctuation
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
  const activeChunkIndex = React.useMemo(() => {
    return chunks.findIndex((c) => {
      const chunkStart = c[0].start;
      const chunkEnd = c[c.length - 1].end;
      return currentTime >= chunkStart && currentTime <= chunkEnd + 0.15;
    });
  }, [chunks, currentTime]);

  const activeWordsToDisplay = activeChunkIndex >= 0 ? chunks[activeChunkIndex] : [];

  if (activeWordsToDisplay.length === 0) {
    return null;
  }

  const totalChars = activeWordsToDisplay.reduce((acc, w) => acc + w.text.length, 0);
  const wordCount = activeWordsToDisplay.length;
  // Auto-scale font down if line exceeds standard width to guarantee fit within maxWidth
  const fontScale =
    totalChars > 20 || wordCount >= 4
      ? 0.74
      : totalChars > 15
      ? 0.83
      : totalChars > 11
      ? 0.90
      : 1.0;

  return (
    <div
      key={`reach-chunk-${activeChunkIndex}`}
      style={{
        width: '100%',
        maxWidth,
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '16px 20px',
        overflow: 'visible',
        pointerEvents: 'none',
        boxSizing: 'border-box',
      }}
    >
      <div
        style={{
          maxWidth: '100%',
          width: '100%',
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          alignItems: 'center',
          gap: 14,
          lineHeight: 1.15,
          overflow: 'visible',
          boxSizing: 'border-box',
        }}
      >
        {activeWordsToDisplay.map((w, i) => {
          const isCurrent = w.start <= currentTime && currentTime <= w.end;
          const isScream = w.style === 'scream';
          const isProfanity = w.style === 'profanity';
          const isSpoken = currentTime >= w.start;

          // Alpha slot reveal: unspoken words in the line render at opacity: 0
          const opacity = alphaSlotReveal ? (isSpoken ? 1 : 0) : 1;

          const wordElapsed = Math.max(0, (currentTime - w.start) * fps);
          const popScale =
            isCurrent && bounceOnActive
              ? 1.0 + Math.max(0, 0.05 * Math.exp(-wordElapsed * 0.15))
              : 1.0;

          const baseSize = isScream ? screamFontSize : baseFontSize;
          const fontSize = Math.round(baseSize * fontScale);

          const wordStyle = getWordTypographyStyle({
            isCurrent,
            isScream,
            isProfanity,
            baseColor,
            highlightColor,
            effect,
            currentTime,
            strokeWidth,
          });

          return (
            <span
              key={`word-${activeChunkIndex}-${i}-${w.text}`}
              style={{
                fontFamily,
                fontWeight: 900,
                fontStyle: 'normal',
                fontSize,
                transform: `scale(${popScale})`,
                transformOrigin: 'center center',
                letterSpacing: '-0.02em',
                textTransform: 'uppercase',
                display: 'inline-block',
                lineHeight: 1.15,
                opacity,
                ...wordStyle,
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
