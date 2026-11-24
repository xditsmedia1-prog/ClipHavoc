import React from 'react';
import { spring, interpolate } from 'remotion';
import { Word } from '../../types';
import { CaptionPluginProps } from './types';
import { getWordTypographyStyle } from '../../presets/layoutPresets';

export const ViralPop: React.FC<CaptionPluginProps> = ({
  words = [],
  currentTime,
  fps,
  maxWidth = 860,
  textStyle,
  styleConfig,
  alphaSlotReveal = false,
}) => {
  const fontFamily = styleConfig?.typography?.fontFamily || "'Montserrat', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 96;
  const screamFontSize = styleConfig?.typography?.screamFontSize || 108;
  const strokeWidth = styleConfig?.typography?.strokeWidth ?? 4;

  const baseColor = textStyle?.baseColor || styleConfig?.typography?.inactiveWordColor || '#FFFFFF';
  const highlightColor = textStyle?.highlightColor || styleConfig?.typography?.accentColor || styleConfig?.typography?.activeWordColor || '#FFD400';
  const effect = textStyle?.effect || 'normal';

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
        width: '100%',
        maxWidth,
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '12px 20px',
        overflow: 'visible',
        pointerEvents: 'none',
        boxSizing: 'border-box',
      }}
    >
      <div
        style={{
          maxWidth: '100%',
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

          const fontSize = isScream ? screamFontSize : baseFontSize;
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
              key={`vp-word-${activeChunkIndex}-${i}-${w.text}`}
              style={{
                fontFamily,
                fontWeight: 900,
                fontSize,
                transform: `scale(${scale})`,
                transformOrigin: 'center center',
                letterSpacing: '-0.02em',
                textTransform: 'uppercase',
                display: 'inline-block',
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
