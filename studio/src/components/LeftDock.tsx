import React, { useState, useEffect } from 'react';
import { PresetItem, StyleConfig, Word } from '../types';
import { getCaptionComponent } from '@remotion-src/styles/captions';
import { Sliders, Type, LayoutGrid, Check, Sparkles } from 'lucide-react';

interface LeftDockProps {
  presets: PresetItem[];
  activePresetId: string;
  onSelectPreset: (presetId: string) => void;
  currentStyleConfig: StyleConfig;
  activeLayout: string;
  onSelectLayout: (layoutName: string) => void;
  hookBannerText: string;
  onChangeHookBanner: (text: string) => void;
  onUpdateStyleOverride: (key: string, value: any) => void;
}

const SAMPLE_WORDS: Word[] = [
  { text: 'WATCH', start: 0.1, end: 0.7, style: 'normal' },
  { text: 'THIS', start: 0.75, end: 1.3, style: 'normal' },
  { text: 'LANDING!', start: 1.35, end: 2.1, style: 'scream' },
];

const ACCENT_COLORS = [
  { name: 'Yellow', hex: '#FFE600' },
  { name: 'Cyan', hex: '#00F0FF' },
  { name: 'Red', hex: '#FF2A2A' },
  { name: 'Emerald', hex: '#22C55E' },
  { name: 'Amber', hex: '#F59E0B' },
  { name: 'Pure White', hex: '#FFFFFF' },
];

export const LeftDock: React.FC<LeftDockProps> = ({
  presets,
  activePresetId,
  onSelectPreset,
  currentStyleConfig,
  activeLayout,
  onSelectLayout,
  hookBannerText,
  onChangeHookBanner,
  onUpdateStyleOverride,
}) => {
  const [activeTab, setActiveTab] = useState<'captions' | 'framing' | 'tune'>('captions');

  // Animation clock for miniature live caption previews (cycles 0.0s -> 2.4s)
  const [sampleClock, setSampleClock] = useState<number>(0.2);

  useEffect(() => {
    let animId: number;
    let startT: number | null = null;

    const loop = (timestamp: number) => {
      if (!startT) startT = timestamp;
      const elapsed = (timestamp - startT) / 1000;
      setSampleClock(elapsed % 2.5);
      animId = requestAnimationFrame(loop);
    };

    animId = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(animId);
  }, []);

  const typo = currentStyleConfig?.typography;
  const currentFontSize = typo?.baseFontSize ?? 82;
  const currentAccent = (typo?.activeWordColor ?? '#FFE600').toUpperCase();
  const currentYOffset = (currentStyleConfig?.layout?.captionY ?? 960) - 960;
  const currentAlphaReveal = Boolean(typo?.alphaSlotReveal);

  return (
    <aside className="w-80 h-full bg-[#111113] border-r border-[rgba(255,255,255,0.08)] flex flex-col shrink-0 select-none overflow-hidden">
      {/* Segmented Control Header */}
      <div className="p-2.5 border-b border-[rgba(255,255,255,0.08)]">
        <div className="grid grid-cols-3 bg-[#18181B] p-0.5 rounded-md border border-[rgba(255,255,255,0.05)]">
          <button
            onClick={() => setActiveTab('captions')}
            className={`flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold rounded transition-colors ${
              activeTab === 'captions'
                ? 'bg-[#202024] text-[#F4F4F5] shadow-sm'
                : 'text-[#8E8E93] hover:text-[#F4F4F5]'
            }`}
          >
            <Type className="w-3.5 h-3.5" />
            <span>Captions</span>
          </button>
          <button
            onClick={() => setActiveTab('framing')}
            className={`flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold rounded transition-colors ${
              activeTab === 'framing'
                ? 'bg-[#202024] text-[#F4F4F5] shadow-sm'
                : 'text-[#8E8E93] hover:text-[#F4F4F5]'
            }`}
          >
            <LayoutGrid className="w-3.5 h-3.5" />
            <span>Framing</span>
          </button>
          <button
            onClick={() => setActiveTab('tune')}
            className={`flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold rounded transition-colors ${
              activeTab === 'tune'
                ? 'bg-[#202024] text-[#F4F4F5] shadow-sm'
                : 'text-[#8E8E93] hover:text-[#F4F4F5]'
            }`}
          >
            <Sliders className="w-3.5 h-3.5" />
            <span>Style Tune</span>
          </button>
        </div>
      </div>

      {/* Tab 1: Captions (Live Mini Preview Windows) */}
      {activeTab === 'captions' && (
        <div className="flex-1 overflow-y-auto p-3 space-y-3">
          <div className="text-[11px] font-medium uppercase tracking-wider text-[#8E8E93] px-1">
            Caption Styles ({presets.length})
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            {presets.map((preset) => {
              const isActive = activePresetId === preset.id;
              const CaptionComp = getCaptionComponent(preset.caption_style || preset.id);

              return (
                <div
                  key={preset.id}
                  onClick={() => onSelectPreset(preset.id)}
                  className={`group relative rounded-lg border transition-all cursor-pointer overflow-hidden flex flex-col bg-[#18181B] ${
                    isActive
                      ? 'border-[#F59E0B] ring-1 ring-[#F59E0B] shadow-[0_0_12px_rgba(245,158,11,0.25)]'
                      : 'border-[rgba(255,255,255,0.08)] hover:border-[rgba(255,255,255,0.2)] hover:bg-[#202024]'
                  }`}
                >
                  {/* Miniature 16:10 Live Preview Monitor */}
                  <div className="w-full h-24 bg-[#09090B] relative overflow-hidden flex items-center justify-center border-b border-[rgba(255,255,255,0.05)]">
                    {/* Live Scaled Remotion Caption Component */}
                    <div
                      style={{
                        position: 'absolute',
                        width: 1080,
                        height: 960,
                        transform: 'scale(0.125)',
                        transformOrigin: 'center center',
                        pointerEvents: 'none',
                      }}
                    >
                      <CaptionComp
                        words={SAMPLE_WORDS}
                        currentTime={sampleClock}
                        fps={60}
                        captionY={480}
                        styleConfig={preset.config}
                        alphaSlotReveal={preset.config.typography?.alphaSlotReveal ?? false}
                      />
                    </div>

                    {/* Small Live Tag on Active */}
                    {isActive && (
                      <div className="absolute top-1.5 right-1.5 flex items-center gap-1 px-1.5 py-0.5 rounded bg-[rgba(245,158,11,0.2)] text-[#F59E0B] text-[9px] font-mono font-bold">
                        <Check className="w-2.5 h-2.5" />
                        ACTIVE
                      </div>
                    )}
                  </div>

                  {/* Preset Label & Description */}
                  <div className="p-2 flex flex-col justify-between">
                    <span className="text-xs font-semibold text-[#F4F4F5] truncate">
                      {preset.name}
                    </span>
                    <span className="text-[10px] text-[#8E8E93] line-clamp-2 mt-0.5 leading-tight">
                      {preset.description || preset.id}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Tab 2: Framing (Layout Miniature Windows) */}
      {activeTab === 'framing' && (
        <div className="flex-1 overflow-y-auto p-3 space-y-3">
          <div className="text-[11px] font-medium uppercase tracking-wider text-[#8E8E93] px-1">
            Canvas Framing Presets
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            {[
              {
                id: 'split_50_50',
                name: '50 / 50 Split',
                desc: 'Balanced Cam Top + Gameplay Bottom with Seam Glow',
                renderPane: () => (
                  <div className="w-full h-full flex flex-col">
                    <div className="h-1/2 bg-[#1E293B] flex items-center justify-center text-[9px] font-mono text-[#94A3B8]">
                      CAM 50%
                    </div>
                    <div className="h-[2px] bg-[#FFFFFF] shadow-[0_0_4px_#FFF]" />
                    <div className="h-1/2 bg-[#0F172A] flex items-center justify-center text-[9px] font-mono text-[#64748B]">
                      GAME 50%
                    </div>
                  </div>
                ),
              },
              {
                id: 'split_42_58',
                name: '42 / 58 Cinematic',
                desc: 'Hero Gameplay Bias with Streamer Reaction Header',
                renderPane: () => (
                  <div className="w-full h-full flex flex-col">
                    <div className="h-[42%] bg-[#1E293B] flex items-center justify-center text-[9px] font-mono text-[#94A3B8]">
                      CAM 42%
                    </div>
                    <div className="h-[2px] bg-[#FFFFFF] shadow-[0_0_4px_#FFF]" />
                    <div className="h-[58%] bg-[#0F172A] flex items-center justify-center text-[9px] font-mono text-[#64748B]">
                      GAME 58%
                    </div>
                  </div>
                ),
              },
              {
                id: 'fullscreen',
                name: 'Full Gameplay',
                desc: '100% Vertical Fill with Bottom Safe Captions',
                renderPane: () => (
                  <div className="w-full h-full bg-[#0F172A] flex flex-col justify-between p-2">
                    <div className="text-[9px] font-mono text-[#64748B] text-center">
                      FULL GAMEPLAY 100%
                    </div>
                    <div className="h-2 bg-[#F59E0B]/30 rounded text-[7px] text-center text-[#F59E0B]">
                      CAPTIONS
                    </div>
                  </div>
                ),
              },
              {
                id: 'blurred_pillarbox',
                name: 'Blurred Pillarbox',
                desc: 'Native 16:9 Landscape with Soft Motion Backdrop',
                renderPane: () => (
                  <div className="w-full h-full bg-[#18181B] relative flex items-center justify-center p-2">
                    <div className="absolute inset-0 bg-[#3F3F46]/30 backdrop-blur-[2px]" />
                    <div className="relative w-full h-12 bg-[#0F172A] border border-[rgba(255,255,255,0.2)] rounded flex items-center justify-center text-[8px] font-mono text-[#94A3B8]">
                      16:9 BOX
                    </div>
                  </div>
                ),
              },
            ].map((layout) => {
              const isActive = activeLayout === layout.id;
              return (
                <div
                  key={layout.id}
                  onClick={() => onSelectLayout(layout.id)}
                  className={`group relative rounded-lg border transition-all cursor-pointer overflow-hidden flex flex-col bg-[#18181B] ${
                    isActive
                      ? 'border-[#F59E0B] ring-1 ring-[#F59E0B] shadow-[0_0_12px_rgba(245,158,11,0.25)]'
                      : 'border-[rgba(255,255,255,0.08)] hover:border-[rgba(255,255,255,0.2)] hover:bg-[#202024]'
                  }`}
                >
                  <div className="w-full h-24 bg-[#09090B] relative overflow-hidden border-b border-[rgba(255,255,255,0.05)]">
                    {layout.renderPane()}
                  </div>
                  <div className="p-2">
                    <span className="text-xs font-semibold text-[#F4F4F5] block truncate">
                      {layout.name}
                    </span>
                    <span className="text-[10px] text-[#8E8E93] line-clamp-2 mt-0.5 leading-tight">
                      {layout.desc}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Tab 3: Style Tune (Sliders, Swatches, Inputs) */}
      {activeTab === 'tune' && (
        <div className="flex-1 overflow-y-auto p-3.5 space-y-4">
          {/* Hook Banner Input */}
          <div className="space-y-1.5">
            <label className="text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
              Hook Header Tag
            </label>
            <input
              type="text"
              value={hookBannerText}
              onChange={(e) => onChangeHookBanner(e.target.value)}
              placeholder="e.g. WATCH THIS LANDING! 💥"
              className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-2.5 py-1.5 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none transition-colors"
            />
          </div>

          {/* Accent Color Swatches + Hex */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <label className="text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
                Accent Highlight Color
              </label>
              <span className="font-mono text-[10px] text-[#F59E0B]">{currentAccent}</span>
            </div>
            <div className="grid grid-cols-6 gap-1.5">
              {ACCENT_COLORS.map((c) => (
                <button
                  key={c.hex}
                  onClick={() => onUpdateStyleOverride('accent_hex', c.hex)}
                  style={{ backgroundColor: c.hex }}
                  className={`h-7 rounded border transition-transform flex items-center justify-center ${
                    currentAccent === c.hex
                      ? 'scale-110 border-[#FFFFFF] shadow-[0_0_8px_rgba(255,255,255,0.6)]'
                      : 'border-[rgba(0,0,0,0.3)] hover:scale-105'
                  }`}
                  title={c.name}
                >
                  {currentAccent === c.hex && (
                    <Check className="w-3 h-3 text-[#09090B] stroke-[3]" />
                  )}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-2 pt-1">
              <span className="text-xs text-[#8E8E93] font-mono">Custom:</span>
              <input
                type="text"
                value={currentAccent}
                onChange={(e) => onUpdateStyleOverride('accent_hex', e.target.value)}
                className="flex-1 bg-[#18181B] text-xs font-mono text-[#F4F4F5] px-2 py-1 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
              />
            </div>
          </div>

          {/* Font Size Slider */}
          <div className="space-y-1.5 pt-1">
            <div className="flex items-center justify-between text-xs">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
                Base Font Size
              </span>
              <span className="font-mono text-[#F4F4F5] font-semibold">{currentFontSize}px</span>
            </div>
            <input
              type="range"
              min={48}
              max={128}
              step={2}
              value={currentFontSize}
              onChange={(e) => onUpdateStyleOverride('font_size', parseInt(e.target.value))}
              className="w-full accent-[#F59E0B] cursor-pointer"
            />
          </div>

          {/* Caption Y-Offset Slider */}
          <div className="space-y-1.5 pt-1">
            <div className="flex items-center justify-between text-xs">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-[#8E8E93]">
                Caption Y Position
              </span>
              <span className="font-mono text-[#F4F4F5] font-semibold">
                {currentYOffset >= 0 ? `+${currentYOffset}px` : `${currentYOffset}px`}
              </span>
            </div>
            <input
              type="range"
              min={-250}
              max={250}
              step={5}
              value={currentYOffset}
              onChange={(e) => onUpdateStyleOverride('y_offset', parseInt(e.target.value))}
              className="w-full accent-[#F59E0B] cursor-pointer"
            />
          </div>

          {/* Alpha-Slot Reveal Toggle */}
          <div className="flex items-center justify-between pt-2 border-t border-[rgba(255,255,255,0.08)]">
            <div className="space-y-0.5">
              <div className="text-xs font-semibold text-[#F4F4F5]">Alpha-Slot Reveal</div>
              <div className="text-[10px] text-[#8E8E93]">Dim inactive words in sentence</div>
            </div>
            <button
              onClick={() => onUpdateStyleOverride('alpha_reveal', !currentAlphaReveal)}
              className={`w-10 h-5 rounded-full transition-colors relative flex items-center px-0.5 ${
                currentAlphaReveal ? 'bg-[#F59E0B]' : 'bg-[#27272A]'
              }`}
            >
              <div
                className={`w-4 h-4 rounded-full bg-[#FFFFFF] shadow-sm transition-transform ${
                  currentAlphaReveal ? 'translate-x-5' : 'translate-x-0'
                }`}
              />
            </button>
          </div>
        </div>
      )}
    </aside>
  );
};
