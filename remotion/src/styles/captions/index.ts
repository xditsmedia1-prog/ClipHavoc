import React from 'react';
import { CaptionPluginProps } from './types';
import { ReachDefault } from './ReachDefault';
import { ViralPop } from './ViralPop';
import { GlowPill } from './GlowPill';
import { MinimalBar } from './MinimalBar';
import { CleanAuthority } from './CleanAuthority';

export * from './types';
export * from './ReachDefault';
export * from './ViralPop';
export * from './GlowPill';
export * from './MinimalBar';
export * from './CleanAuthority';

export const CAPTION_REGISTRY: Record<string, React.FC<CaptionPluginProps>> = {
  reach_default: ReachDefault,
  reach_zero_logo: ReachDefault,
  gaming_hype: ReachDefault,
  viral_pop: ViralPop,
  glow_pill: GlowPill,
  minimal_bar: MinimalBar,
  clean_authority: CleanAuthority,
};

export const getCaptionComponent = (styleName?: string): React.FC<CaptionPluginProps> => {
  const clean = (styleName || 'reach_default').toLowerCase().replace('-', '_');
  return CAPTION_REGISTRY[clean] || ReachDefault;
};
