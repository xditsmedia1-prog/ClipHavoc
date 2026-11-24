import React from 'react';
import { Word } from '../../types';
import { CaptionPluginProps } from './types';

export const MinimalBar: React.FC<CaptionPluginProps> = ({
  words = [],
  currentTime,
  fps,
  maxWidth = 860,
  textStyle,
  styleConfig,
  alphaSlotReveal = true,
}) => {
  const fontFamily = styleConfig?.typography?.fontFamily || "'Inter', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 72;
  const activeWordColor = textStyle?.highlightColor || styleConfig?.typography?.activeWordColor || '#FFE600';
  const inactiveWordColor = textStyle?.baseColor || styleConfig?.typography?.inactiveWordColor || '#FFFFFF';
  const accentColor = textStyle?.highlightColor || styleConfig?.typography?.accentColor || '#FFE600';

  // Chunking 3-4 words per sentence bar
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
        if (gap > 0.35 || currentChunk.length >= 4 || endsPunct) {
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
      return currentTime >= chunkStart && currentTime <= chunkEnd + 0.15;
    });
  }, [chunks, currentTime]);

  const activeWordsToDisplay = activeChunkIndex >= 0 ? chunks[activeChunkIndex] : [];

  if (activeWordsToDisplay.length === 0) {
    return null;
  }

  return (
    <div
      key={`minbar-chunk-${activeChunkIndex}`}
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
          gap: 16,
          backgroundColor: 'rgba(9, 9, 11, 0.88)',
          borderLeft: `4px solid ${accentColor}`,
          borderRadius: 8,
          padding: '14px 28px',
          boxShadow: '0 8px 32px rgba(0,0,0,0.7)',
          boxSizing: 'border-box',
        }}
      >
        {activeWordsToDisplay.map((w, i) => {
          const isCurrent = w.start <= currentTime && currentTime <= w.end;
          const isSpoken = currentTime >= w.start;
          const opacity = alphaSlotReveal ? (isSpoken ? 1 : 0.45) : 1;

          return (
            <span
              key={`minbar-word-${activeChunkIndex}-${i}-${w.text}`}
              style={{
                fontFamily,
                fontWeight: 800,
                fontSize: baseFontSize,
                color: isCurrent ? activeWordColor : inactiveWordColor,
                opacity,
                textTransform: 'uppercase',
                letterSpacing: '-0.01em',
                lineHeight: 1.15,
                transition: 'color 0.1s ease',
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
