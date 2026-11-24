import React from 'react';
import { TextStyle, HookCard, PreEffect } from '../types';
import { LayoutPresetId, LAYOUT_PRESETS } from '@remotion-src/presets/layoutPresets';
import {
  LayoutGrid,
  Palette,
  Sparkles,
  Check,
  Box,
  Layers,
  ShieldCheck,
  Timer,
} from 'lucide-react';

interface LeftDockProps {
  activeLayoutPreset: LayoutPresetId;
  onSelectLayoutPreset: (presetId: LayoutPresetId) => void;
  textStyle: TextStyle;
  onUpdateTextStyle: (update: Partial<TextStyle>) => void;
  hookCard?: HookCard | null;
  onUpdateHookCard?: (hookCard: HookCard) => void;
  preEffect?: PreEffect | null;
  onUpdatePreEffect?: (update: Partial<PreEffect>) => void;
  currentPlaybackTime?: number;
  clipHookText?: string;
}

const BASE_COLOR_SWATCHES = [
  { name: 'Pure White', hex: '#FFFFFF' },
  { name: 'Off White', hex: '#F4F4F5' },
  { name: 'Silver', hex: '#E4E4E7' },
  { name: 'Zinc Gray', hex: '#A1A1AA' },
];

const HIGHLIGHT_COLOR_SWATCHES = [
  { name: 'Vibrant Yellow', hex: '#FFD400' },
  { name: 'Lemon Gold', hex: '#FFE600' },
  { name: 'Electric Cyan', hex: '#00F0FF' },
  { name: 'Neon Green', hex: '#39FF14' },
  { name: 'Punch Red', hex: '#FF2A2A' },
  { name: 'Amber Orange', hex: '#F59E0B' },
  { name: 'Pure White', hex: '#FFFFFF' },
];

const PRESET_LIST: Array<{
  id: LayoutPresetId;
  label: string;
  badge: string;
  hookTop: number;
  captionTop: number;
  maxWidth: number;
  desc: string;
}> = [
  {
    id: 'split_50_50',
    label: '50 / 50 Split',
    badge: '50/50 SEAM',
    hookTop: 230,
    captionTop: 960,
    maxWidth: 860,
    desc: 'Cam 50% Top · Gameplay 50% Bottom · Subtitles locked on seam',
  },
  {
    id: 'split_30_70',
    label: '30 / 70 Split',
    badge: '30/70 SEAM',
    hookTop: 210,
    captionTop: 576,
    maxWidth: 860,
    desc: 'Cam 30% Header · Action Gameplay 70% · Subtitles locked on seam',
  },
  {
    id: 'blurred_pillarbox',
    label: 'Blurred Pillarbox',
    badge: '16:9 BLUR',
    hookTop: 340,
    captionTop: 1440,
    maxWidth: 860,
    desc: '16:9 Center Content with Full-Bleed Blur Backdrop (Zero black bars)',
  },
  {
    id: 'full_game',
    label: 'Full Game',
    badge: '100% GAME',
    hookTop: 260,
    captionTop: 1380,
    maxWidth: 840,
    desc: '100% Vertical Fill Action Gameplay with Bottom-Safe Captions',
  },
  {
    id: 'full_cam',
    label: 'Full Cam',
    badge: '100% CAM',
    hookTop: 260,
    captionTop: 1380,
    maxWidth: 840,
    desc: '100% Vertical Fill Streamer Reaction with Bottom-Safe Captions',
  },
];

export const LeftDock: React.FC<LeftDockProps> = React.memo(({
  activeLayoutPreset,
  onSelectLayoutPreset,
  textStyle,
  onUpdateTextStyle,
  hookCard,
  onUpdateHookCard,
  preEffect,
  onUpdatePreEffect,
  currentPlaybackTime = 0,
  clipHookText = '',
}) => {
  const currentBaseColor = (textStyle?.baseColor || '#FFFFFF').toUpperCase();
  const currentHighlightColor = (textStyle?.highlightColor || '#FFD400').toUpperCase();
  const currentEffect = textStyle?.effect || 'normal';

  const effectivePreEffect: PreEffect = {
    enabled: preEffect?.enabled ?? false,
    preset: preEffect?.preset ?? 'none',
    durationSec: preEffect?.durationSec ?? 1.5,
    sourceOffsetSec: preEffect?.sourceOffsetSec ?? 0,
    zoomFrom: preEffect?.zoomFrom ?? 1.05,
    zoomTo: preEffect?.zoomTo ?? 1.24,
    hookText: preEffect?.hookText ?? '',
    sfx: preEffect?.sfx ?? '',
  };

  return (
    <aside className="w-80 h-full bg-[#111113] border-r border-[rgba(255,255,255,0.08)] flex flex-col shrink-0 select-none overflow-hidden">
      {/* Dock Header */}
      <div className="p-3 border-b border-[rgba(255,255,255,0.08)] bg-[#141417] flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Layers className="w-4 h-4 text-[#F59E0B]" />
          <span className="text-xs font-bold text-[#F4F4F5] uppercase tracking-wider">
            Layout & Appearance
          </span>
        </div>
        <div className="flex items-center gap-1 text-[9px] font-mono text-[#10B981] bg-[rgba(16,185,129,0.12)] border border-[rgba(16,185,129,0.3)] px-1.5 py-0.5 rounded">
          <ShieldCheck className="w-3 h-3" />
          <span>LOCKED PRESETS</span>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-3 space-y-5">
        {/* ================= 1. LAYOUT PRESET SELECTOR ================= */}
        <section className="space-y-2.5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5">
              <LayoutGrid className="w-3.5 h-3.5 text-[#F59E0B]" />
              <span className="text-xs font-semibold text-[#F4F4F5]">Layout Preset</span>
            </div>
            <span className="text-[10px] font-mono text-[#8E8E93]">
              Safe Zone Locked
            </span>
          </div>

          <div className="space-y-1.5">
            {PRESET_LIST.map((preset) => {
              const isActive = activeLayoutPreset === preset.id;
              return (
                <div
                  key={preset.id}
                  onClick={() => onSelectLayoutPreset(preset.id)}
                  className={`p-2.5 rounded-lg border transition-all cursor-pointer flex flex-col gap-1 ${
                    isActive
                      ? 'border-[#F59E0B] bg-[rgba(245,158,11,0.08)] ring-1 ring-[#F59E0B] shadow-[0_0_12px_rgba(245,158,11,0.2)]'
                      : 'border-[rgba(255,255,255,0.08)] bg-[#18181B] hover:border-[rgba(255,255,255,0.2)] hover:bg-[#202024]'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-bold text-[#F4F4F5]">
                        {preset.label}
                      </span>
                      <span className="text-[9px] font-mono font-bold px-1.5 py-0.2 rounded bg-[#09090B] text-[#F59E0B] border border-[rgba(245,158,11,0.3)]">
                        {preset.badge}
                      </span>
                    </div>
                    {isActive && <Check className="w-3.5 h-3.5 text-[#F59E0B]" />}
                  </div>

                  <p className="text-[10px] text-[#8E8E93] leading-snug">
                    {preset.desc}
                  </p>

                  <div className="flex items-center gap-3 pt-0.5 text-[9px] font-mono text-[#71717A]">
                    <span>Hook: <strong className="text-[#A1A1AA]">{preset.hookTop}px</strong></span>
                    <span>•</span>
                    <span>Caption: <strong className="text-[#A1A1AA]">{preset.captionTop}px</strong></span>
                    <span>•</span>
                    <span>Max: <strong className="text-[#A1A1AA]">{preset.maxWidth}px</strong></span>
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* ================= 2. TEXT APPEARANCE CONTROLS ================= */}
        <section className="space-y-3.5 pt-3 border-t border-[rgba(255,255,255,0.08)]">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5">
              <Palette className="w-3.5 h-3.5 text-[#38BDF8]" />
              <span className="text-xs font-semibold text-[#F4F4F5]">Text Appearance</span>
            </div>
          </div>

          {/* Text Effect Toggle (Normal vs. Shiny) */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
              <span className="flex items-center gap-1">
                <Sparkles className="w-3 h-3 text-[#FFD400]" />
                <span>Text Effect</span>
              </span>
              <span className="font-mono text-[10px] text-[#FFD400]">
                {currentEffect === 'shiny' ? 'Glossy Metallic Sheen' : 'Crisp Bold Stroke'}
              </span>
            </div>

            <div className="grid grid-cols-2 gap-1.5 p-1 bg-[#18181B] rounded-lg border border-[rgba(255,255,255,0.08)]">
              <button
                type="button"
                onClick={() => onUpdateTextStyle({ effect: 'normal' })}
                className={`py-2 px-3 rounded-md text-xs font-bold transition-all flex flex-col items-center justify-center gap-0.5 ${
                  currentEffect === 'normal'
                    ? 'bg-[#27272A] text-[#FFFFFF] shadow-md border border-[rgba(255,255,255,0.15)] ring-1 ring-[#FFFFFF]/50'
                    : 'text-[#8E8E93] hover:text-[#F4F4F5]'
                }`}
              >
                <span>Normal</span>
                <span className="text-[9px] font-normal text-[#A1A1AA]">Bold + Shadow</span>
              </button>

              <button
                type="button"
                onClick={() => onUpdateTextStyle({ effect: 'shiny' })}
                className={`py-2 px-3 rounded-md text-xs font-bold transition-all flex flex-col items-center justify-center gap-0.5 ${
                  currentEffect === 'shiny'
                    ? 'bg-gradient-to-r from-[#FFD400]/20 via-[#FFFFFF]/25 to-[#FFD400]/20 text-[#FFD400] shadow-md border border-[#FFD400] ring-1 ring-[#FFD400]/50'
                    : 'text-[#8E8E93] hover:text-[#F4F4F5]'
                }`}
              >
                <span className="flex items-center gap-1">
                  <span>Shiny</span>
                  <Sparkles className="w-3 h-3 text-[#FFD400] animate-pulse" />
                </span>
                <span className="text-[9px] font-normal text-[#A1A1AA]">Metallic Sweep</span>
              </button>
            </div>
          </div>

          {/* Base Color Picker */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
              <span>Base Text Color</span>
              <span className="font-mono text-[10px] text-[#F4F4F5]">{currentBaseColor}</span>
            </div>

            <div className="grid grid-cols-4 gap-1.5">
              {BASE_COLOR_SWATCHES.map((swatch) => (
                <button
                  key={swatch.hex}
                  type="button"
                  onClick={() => onUpdateTextStyle({ baseColor: swatch.hex })}
                  style={{ backgroundColor: swatch.hex }}
                  className={`h-7 rounded border transition-transform flex items-center justify-center shadow-sm ${
                    currentBaseColor === swatch.hex
                      ? 'scale-105 border-[#F59E0B] ring-2 ring-[#F59E0B]'
                      : 'border-[rgba(0,0,0,0.4)] opacity-85 hover:opacity-100 hover:scale-105'
                  }`}
                  title={swatch.name}
                >
                  {currentBaseColor === swatch.hex && (
                    <Check className="w-3.5 h-3.5 text-[#09090B] stroke-[3]" />
                  )}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-2 pt-0.5">
              <span className="text-[10px] text-[#8E8E93] font-mono">Hex:</span>
              <input
                type="text"
                value={currentBaseColor}
                onChange={(e) => onUpdateTextStyle({ baseColor: e.target.value })}
                className="flex-1 bg-[#18181B] text-xs font-mono text-[#F4F4F5] px-2 py-1 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
              />
            </div>
          </div>

          {/* Highlight Color Picker */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
              <span>Highlight Accent Color</span>
              <span className="font-mono text-[10px] text-[#FFD400]">{currentHighlightColor}</span>
            </div>

            <div className="grid grid-cols-7 gap-1">
              {HIGHLIGHT_COLOR_SWATCHES.map((swatch) => (
                <button
                  key={swatch.hex}
                  type="button"
                  onClick={() => onUpdateTextStyle({ highlightColor: swatch.hex })}
                  style={{ backgroundColor: swatch.hex }}
                  className={`h-7 rounded border transition-transform flex items-center justify-center shadow-sm ${
                    currentHighlightColor === swatch.hex
                      ? 'scale-110 border-[#FFFFFF] ring-2 ring-[#FFFFFF] shadow-[0_0_8px_rgba(255,255,255,0.8)]'
                      : 'border-[rgba(0,0,0,0.4)] hover:scale-105 opacity-85 hover:opacity-100'
                  }`}
                  title={swatch.name}
                >
                  {currentHighlightColor === swatch.hex && (
                    <Check className="w-3 h-3 text-[#09090B] stroke-[3]" />
                  )}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-2 pt-0.5">
              <span className="text-[10px] text-[#8E8E93] font-mono">Hex:</span>
              <input
                type="text"
                value={currentHighlightColor}
                onChange={(e) => onUpdateTextStyle({ highlightColor: e.target.value })}
                className="flex-1 bg-[#18181B] text-xs font-mono text-[#F4F4F5] px-2 py-1 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
              />
            </div>
          </div>
        </section>

        {/* ================= 3. VISUAL HOOK CARD (LOCKED ANCHOR) ================= */}
        <section className="space-y-2.5 pt-3 border-t border-[rgba(255,255,255,0.08)]">
          <div className="flex items-center justify-between">
            <div className="space-y-0.5">
              <div className="text-xs font-semibold text-[#F4F4F5] flex items-center gap-1.5">
                <Box className="w-3.5 h-3.5 text-[#38BDF8]" />
                <span>Visual Hook Card</span>
              </div>
              <div className="text-[10px] text-[#8E8E93]">Locked to preset top anchor</div>
            </div>
            <button
              type="button"
              onClick={() =>
                onUpdateHookCard?.({
                  enabled: !hookCard?.enabled,
                  text: hookCard?.text || 'WAIT FOR IT... 💀',
                  bgColor: hookCard?.bgColor || '#FFFFFF',
                  textColor: hookCard?.textColor || '#09090B',
                  borderRadius: hookCard?.borderRadius ?? 20,
                  fontSize: hookCard?.fontSize ?? 42,
                  durationSec: hookCard?.durationSec ?? 4.0,
                })
              }
              className={`w-10 h-5 rounded-full transition-colors relative flex items-center px-0.5 ${
                hookCard?.enabled ? 'bg-[#F59E0B]' : 'bg-[#27272A]'
              }`}
              title="Toggle Visual Hook Card"
            >
              <div
                className={`w-4 h-4 rounded-full bg-[#FFFFFF] shadow-sm transition-transform ${
                  hookCard?.enabled ? 'translate-x-5' : 'translate-x-0'
                }`}
              />
            </button>
          </div>

          {hookCard?.enabled && (
            <div className="space-y-2 pt-1">
              <div className="space-y-1">
                <label className="text-[10px] font-mono text-[#8E8E93] uppercase">Card Copy</label>
                <input
                  type="text"
                  value={hookCard.text}
                  onChange={(e) =>
                    onUpdateHookCard?.({
                      ...hookCard,
                      text: e.target.value,
                    })
                  }
                  placeholder="Punchy viral hook copy..."
                  className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-2.5 py-1.5 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
                />
              </div>

              {/* Background Color Swatches */}
              <div className="grid grid-cols-4 gap-1.5">
                {[
                  { name: 'White', bg: '#FFFFFF', text: '#09090B' },
                  { name: 'Dark', bg: '#09090B', text: '#FFFFFF' },
                  { name: 'Amber', bg: '#FFD400', text: '#09090B' },
                  { name: 'Cyan', bg: '#00F0FF', text: '#09090B' },
                ].map((opt) => (
                  <button
                    key={opt.bg}
                    type="button"
                    onClick={() =>
                      onUpdateHookCard?.({
                        ...hookCard,
                        bgColor: opt.bg,
                        textColor: opt.text,
                      })
                    }
                    style={{ backgroundColor: opt.bg, color: opt.text }}
                    className={`h-6 rounded border text-[9px] font-bold flex items-center justify-center transition-all ${
                      (hookCard.bgColor || '#FFFFFF').toUpperCase() === opt.bg.toUpperCase()
                        ? 'ring-2 ring-[#F59E0B] scale-105'
                        : 'border-[rgba(255,255,255,0.15)] opacity-80 hover:opacity-100'
                    }`}
                  >
                    {opt.name}
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>

        {/* ================= 4. PRE-EFFECT (COLD OPEN) ================= */}
        <section className="space-y-2.5 pt-3 border-t border-[rgba(255,255,255,0.08)]">
          <div className="flex items-center justify-between">
            <div className="space-y-0.5">
              <div className="text-xs font-semibold text-[#F4F4F5] flex items-center gap-1.5">
                <Sparkles className="w-3.5 h-3.5 text-[#F59E0B]" />
                <span>Pre-Effect (Cold Open)</span>
              </div>
              <div className="text-[10px] text-[#8E8E93]">Intro hook freeze & zoom teaser</div>
            </div>
            <button
              type="button"
              onClick={() =>
                onUpdatePreEffect?.({
                  enabled: !effectivePreEffect.enabled,
                  preset: effectivePreEffect.preset === 'none' ? 'bw_zoom_freeze' : effectivePreEffect.preset,
                })
              }
              className={`w-10 h-5 rounded-full transition-colors relative flex items-center px-0.5 ${
                effectivePreEffect.enabled ? 'bg-[#F59E0B]' : 'bg-[#27272A]'
              }`}
              title="Toggle Pre-Effect"
            >
              <div
                className={`w-4 h-4 rounded-full bg-[#FFFFFF] shadow-sm transition-transform ${
                  effectivePreEffect.enabled ? 'translate-x-5' : 'translate-x-0'
                }`}
              />
            </button>
          </div>

          {effectivePreEffect.enabled && (
            <div className="space-y-2.5 pt-1">
              {/* Preset dropdown */}
              <div className="space-y-1">
                <label className="text-[10px] font-mono text-[#8E8E93] uppercase">Preset</label>
                <select
                  value={effectivePreEffect.preset || 'none'}
                  onChange={(e) =>
                    onUpdatePreEffect?.({
                      preset: e.target.value,
                    })
                  }
                  className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-2.5 py-1.5 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none cursor-pointer"
                >
                  <option value="none">None</option>
                  <option value="bw_zoom_freeze">B&W Zoom Freeze</option>
                </select>
              </div>

              {/* Duration slider (0.5s to 3.0s, step 0.1s) */}
              <div className="space-y-1">
                <div className="flex items-center justify-between text-[10px] font-mono text-[#8E8E93]">
                  <span className="uppercase">Duration</span>
                  <span className="text-[#F4F4F5]">{(effectivePreEffect.durationSec ?? 1.5).toFixed(1)}s</span>
                </div>
                <input
                  type="range"
                  min="0.5"
                  max="3.0"
                  step="0.1"
                  value={effectivePreEffect.durationSec ?? 1.5}
                  onChange={(e) =>
                    onUpdatePreEffect?.({
                      durationSec: parseFloat(e.target.value),
                    })
                  }
                  className="w-full accent-[#F59E0B] bg-[#27272A] h-1.5 rounded-lg cursor-pointer"
                />
                <div className="flex justify-between text-[9px] font-mono text-[#71717A]">
                  <span>0.5s</span>
                  <span>1.5s</span>
                  <span>3.0s</span>
                </div>
              </div>

              {/* Use Playhead Frame button */}
              <div className="space-y-1">
                <div className="flex items-center justify-between text-[10px] font-mono text-[#8E8E93]">
                  <span className="uppercase">Freeze Frame Offset</span>
                  <span className="text-[#F4F4F5]">{(effectivePreEffect.sourceOffsetSec ?? 0).toFixed(2)}s</span>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    const timeToUse = currentPlaybackTime !== undefined ? currentPlaybackTime : 0;
                    onUpdatePreEffect?.({
                      sourceOffsetSec: Math.round(timeToUse * 100) / 100,
                    });
                  }}
                  className="w-full py-1.5 px-2 bg-[#1F1F23] hover:bg-[#2A2A2E] text-xs font-semibold text-[#F4F4F5] border border-[rgba(255,255,255,0.1)] rounded flex items-center justify-center gap-1.5 transition-colors"
                >
                  <Timer className="w-3.5 h-3.5 text-[#F59E0B]" />
                  <span>Use Playhead Frame ({(currentPlaybackTime || 0).toFixed(2)}s)</span>
                </button>
              </div>

              {/* Optional Hook Text override input */}
              <div className="space-y-1">
                <div className="flex items-center justify-between text-[10px] font-mono text-[#8E8E93]">
                  <span className="uppercase">Hook Text Override</span>
                  <span className="text-[9px] text-[#71717A] lowercase">optional</span>
                </div>
                <input
                  type="text"
                  value={effectivePreEffect.hookText ?? ''}
                  onChange={(e) =>
                    onUpdatePreEffect?.({
                      hookText: e.target.value,
                    })
                  }
                  placeholder={clipHookText || 'Defaults to clip hook text...'}
                  className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-2.5 py-1.5 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
                />
              </div>
            </div>
          )}
        </section>
      </div>
    </aside>
  );
});
