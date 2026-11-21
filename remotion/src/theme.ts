/**
 * remotion/src/theme.ts
 *
 * Universal 1080x1920 Short-Form Safe Zones and Layout Constants.
 * Safe zones prevent content, captions, and badges from colliding with
 * platform UI overlays (TikTok/YouTube Shorts/Reels side actions, bottom description/sound, top header).
 */

export const SAFE = {
  top: 288,
  bottom: 672,
  left: 96,
  right: 192,
} as const;

export const CENTER_W = 1080 - 2 * 192; // 696px

export const VIDEO_WIDTH = 1080;
export const VIDEO_HEIGHT = 1920;

export const PANE_W = 1080;
export const PANE_H = 960;
