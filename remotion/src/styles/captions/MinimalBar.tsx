import React from 'react';
import { Word } from '../../types';
import { CaptionPluginProps } from './types';
import { CENTER_W } from '../../theme';

export const MinimalBar: React.FC<CaptionPluginProps> = ({
  words = [],
  currentTime,
  fps,
  captionX = 540,
  captionY = 960,
  styleConfig,
  alphaSlotReveal = true,
}) => {
  const fontFamily = styleConfig?.typography?.fontFamily || "'Inter', sans-serif";
  const baseFontSize = styleConfig?.typography?.baseFontSize || 72;
  const activeWordColor = styleConfig?.typography?.activeWordColor || '#FFE600';
  const inactiveWordColor = styleConfig?.typography?.inactiveWordColor || '#FFFFFF';
  const accentColor = styleConfig?.typography?.accentColor || '#FFE600';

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
        position: 'absolute',
        top: captionY,
        left: captionX,
        width: CENTER_W,
        transform: 'translate(-50%, -50%)',
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
        padding: '20px 40px',
        overflow: 'visible',
        zIndex: 25,
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 16,
          maxWidth: CENTER_W,
          boxSizing: 'border-box',
          backgroundColor: 'rgba(12, 14, 20, 0.92)',
          borderLeft: `6px solid ${accentColor}`,
          borderRadius: 14,
          padding: '16px 28px',
          boxShadow: '0 8px 24px rgba(0, 0, 0, 0.65)',
        }}
      >
        {activeWordsToDisplay.map((w, i) => {
          const isCurrent = w.start <= currentTime && currentTime <= w.end;
          const isSpoken = currentTime >= w.start;

          // Alpha slot reveal: unspoken words in the line render at opacity: 0
          const opacity = alphaSlotReveal ? (isSpoken ? 1 : 0) : 1;
          const color = isCurrent ? activeWordColor : inactiveWordColor;

          return (
            <span
              key={`mb-word-${activeChunkIndex}-${i}-${w.text}`}
              style={{
                fontFamily,
                fontWeight: 800,
                fontSize: baseFontSize,
                color,
                letterSpacing: '-0.01em',
                textTransform: 'uppercase',
                display: 'inline-block',
                lineHeight: 1.15,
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
