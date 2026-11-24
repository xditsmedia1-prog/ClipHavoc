import React from 'react';

export type LayoutPresetId =
  | 'split_50_50'
  | 'split_30_70'
  | 'blurred_pillarbox'
  | 'full_game'
  | 'full_cam';

export interface AnchorConfig {
  topPx: number;
  maxWidthPx: number;
}

export interface LayoutPreset {
  id: LayoutPresetId;
  name: string;
  description: string;
  framing: {
    type: 'split' | 'blurred_pillarbox' | 'full_game' | 'full_cam';
    splitRatio?: string;
    splitPct?: number;
    seamY?: number;
  };
  hookAnchor: AnchorConfig;
  captionAnchor: AnchorConfig;
}

/**
 * Locked Layout Preset Registry.
 * Subtitle and hook-title placement are strictly locked to framing presets.
 * All anchors are strictly inside the 1080x1920 safe zone:
 * (clear of top 180px, bottom 380px, and right 140px).
 */
export const LAYOUT_PRESETS: Record<LayoutPresetId, LayoutPreset> = {
  split_50_50: {
    id: 'split_50_50',
    name: '50 / 50 Split',
    description: 'Balanced 50/50 Cam Top & Gameplay Bottom with Seam Lock',
    framing: {
      type: 'split',
      splitRatio: '50/50',
      splitPct: 0.5,
      seamY: 960,
    },
    hookAnchor: {
      topPx: 230,
      maxWidthPx: 860,
    },
    captionAnchor: {
      topPx: 960,
      maxWidthPx: 860,
    },
  },
  split_30_70: {
    id: 'split_30_70',
    name: '30 / 70 Split',
    description: '30% Cam Header + 70% Action Gameplay Seam Lock',
    framing: {
      type: 'split',
      splitRatio: '30/70',
      splitPct: 0.3,
      seamY: 576,
    },
    hookAnchor: {
      topPx: 210,
      maxWidthPx: 860,
    },
    captionAnchor: {
      topPx: 576,
      maxWidthPx: 860,
    },
  },
  blurred_pillarbox: {
    id: 'blurred_pillarbox',
    name: 'Blurred Pillarbox',
    description: '16:9 Center Content with Full-Bleed Blur Backdrop',
    framing: {
      type: 'blurred_pillarbox',
    },
    hookAnchor: {
      topPx: 340,
      maxWidthPx: 860,
    },
    captionAnchor: {
      topPx: 1440,
      maxWidthPx: 860,
    },
  },
  full_game: {
    id: 'full_game',
    name: 'Full Game',
    description: '100% Vertical Fill Action Gameplay',
    framing: {
      type: 'full_game',
    },
    hookAnchor: {
      topPx: 260,
      maxWidthPx: 840,
    },
    captionAnchor: {
      topPx: 1380,
      maxWidthPx: 840,
    },
  },
  full_cam: {
    id: 'full_cam',
    name: 'Full Cam',
    description: '100% Vertical Fill Streamer Facecam',
    framing: {
      type: 'full_cam',
    },
    hookAnchor: {
      topPx: 260,
      maxWidthPx: 840,
    },
    captionAnchor: {
      topPx: 1380,
      maxWidthPx: 840,
    },
  },
};

export function getLayoutPreset(id?: string): LayoutPreset {
  if (!id) return LAYOUT_PRESETS.split_50_50;
  if (id in LAYOUT_PRESETS) return LAYOUT_PRESETS[id as LayoutPresetId];

  const normalized = id.toLowerCase().replace(/[^a-z0-9_]/g, '_');
  if (normalized === 'split_42_58' || normalized === 'split_30_70') {
    return LAYOUT_PRESETS.split_30_70;
  }
  if (normalized === 'fullscreen_gameplay' || normalized === 'smart_switch') {
    return LAYOUT_PRESETS.full_game;
  }
  if (normalized === 'fullscreen_cam') {
    return LAYOUT_PRESETS.full_cam;
  }
  return LAYOUT_PRESETS.split_50_50;
}

export interface ResolveWordStyleOptions {
  isCurrent: boolean;
  isScream?: boolean;
  isProfanity?: boolean;
  baseColor?: string;
  highlightColor?: string;
  effect?: 'normal' | 'shiny';
  currentTime?: number;
  strokeWidth?: number;
}

/**
 * Resolves word typography styling strictly according to manifest.textStyle:
 * - baseColor (default #FFFFFF)
 * - highlightColor (default #FFD400)
 * - effect: "normal" (crisp bold stroke + clean drop shadow)
 *        or "shiny" (glossy metallic gradient fill + subtle animated sheen sweep)
 */
export function getWordTypographyStyle({
  isCurrent,
  isScream = false,
  isProfanity = false,
  baseColor = '#FFFFFF',
  highlightColor = '#FFD400',
  effect = 'normal',
  currentTime = 0,
  strokeWidth = 3,
}: ResolveWordStyleOptions): React.CSSProperties {
  const currentAccent = isProfanity ? '#FF2A2A' : isScream ? '#39FF14' : highlightColor;

  if (effect === 'shiny') {
    // Subtle sheen sweep cycle every 2.4s
    const sheenProgress = ((currentTime * 1.25) % 2.4) / 2.4;
    const sheenPos = Math.round(sheenProgress * 280 - 80);

    const metallicGradient = isCurrent
      ? `linear-gradient(115deg, ${currentAccent} 0%, ${currentAccent} 35%, #FFFFFF 50%, ${currentAccent} 65%, ${currentAccent} 100%)`
      : `linear-gradient(115deg, ${baseColor} 0%, ${baseColor} 38%, #FFFFFF 50%, ${baseColor} 62%, ${baseColor} 100%)`;

    return {
      backgroundImage: metallicGradient,
      backgroundSize: '220% 100%',
      backgroundPosition: `${sheenPos}% 0%`,
      WebkitBackgroundClip: 'text',
      WebkitTextFillColor: 'transparent',
      filter: isCurrent
        ? `drop-shadow(0 0 18px ${currentAccent}) drop-shadow(0 2px 0 #000000) drop-shadow(0 -2px 0 #000000) drop-shadow(2px 0 0 #000000) drop-shadow(-2px 0 0 #000000) drop-shadow(0 4px 10px rgba(0,0,0,0.95))`
        : `drop-shadow(0 2px 0 #000000) drop-shadow(0 -2px 0 #000000) drop-shadow(2px 0 0 #000000) drop-shadow(-2px 0 0 #000000) drop-shadow(0 4px 10px rgba(0,0,0,0.95))`,
    };
  }

  // Normal: Crisp bold stroke + clean drop shadow
  return {
    color: isCurrent ? currentAccent : baseColor,
    WebkitTextStroke: `${strokeWidth}px #000000`,
    paintOrder: 'stroke fill',
    textShadow: isCurrent
      ? `0 0 20px ${currentAccent}, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000`
      : '0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000',
  };
}
