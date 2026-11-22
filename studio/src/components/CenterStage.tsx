import React, { useRef, useState, useEffect, useCallback } from 'react';
import { Player, PlayerRef } from '@remotion/player';
import { ClipManifest, Crop } from '../types';
import { ClipHavocShort } from '@remotion-src/ClipHavocShort';
import {
  Play,
  Pause,
  SkipBack,
  SkipForward,
  Repeat,
  Volume2,
  VolumeX,
  Gauge,
  Edit3,
  Move,
  MoveVertical,
  RotateCcw,
  ArrowUpDown,
  EyeOff,
  Eye,
  Maximize2,
} from 'lucide-react';

interface CenterStageProps {
  manifest: ClipManifest;
  showSafeZones: boolean;
  currentFrame: number;
  onSeek: (frame: number) => void;
  playerRef: React.RefObject<PlayerRef>;
  onUpdateSplitRatio?: (ratio: string) => void;
  onUpdateCrop?: (pane: 'facecam' | 'gameplay', crop: Crop) => void;
  onUpdateCaptionY?: (y: number) => void;
  onUpdateCaptionPos?: (x: number, y: number) => void;
  onUpdateHookCardPos?: (x: number, y: number) => void;
  onSwapPanes?: () => void;
  onResetCrop?: (pane: 'facecam' | 'gameplay') => void;
  onToggleHideCam?: () => void;
}

export const CenterStage: React.FC<CenterStageProps> = React.memo(({
  manifest,
  showSafeZones,
  currentFrame,
  onSeek,
  playerRef,
  onUpdateSplitRatio,
  onUpdateCrop,
  onUpdateCaptionY,
  onUpdateCaptionPos,
  onUpdateHookCardPos,
  onSwapPanes,
  onResetCrop,
  onToggleHideCam,
}) => {
  const monitorRef = useRef<HTMLDivElement>(null);

  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [isLooping, setIsLooping] = useState<boolean>(true);
  const [isMuted, setIsMuted] = useState<boolean>(false);
  const [playbackRate, setPlaybackRate] = useState<number>(1);

  // Decoupled timecode frame (updated locally at 60fps without re-rendering parent App)
  const [displayFrame, setDisplayFrame] = useState<number>(currentFrame);

  // Canvas Edit Mode
  const [isCanvasEditMode, setIsCanvasEditMode] = useState<boolean>(true);
  const [selectedPane, setSelectedPane] = useState<'facecam' | 'gameplay' | null>(null);

  // Dragging states
  const [isDraggingSeam, setIsDraggingSeam] = useState<boolean>(false);
  const [isDraggingCaption, setIsDraggingCaption] = useState<boolean>(false);
  const [isDraggingHookCard, setIsDraggingHookCard] = useState<boolean>(false);
  const [isPanningPane, setIsPanningPane] = useState<boolean>(false);
  const [dragInfo, setDragInfo] = useState<{ label: string; x: number; y: number } | null>(null);
  const dragStartRef = useRef<{ x: number; y: number; initialCrop?: Crop; initialCaptionY?: number }>({
    x: 0,
    y: 0,
  });

  const fps = manifest.fps || 60;
  const durSec = manifest.durationSec || 30;
  const totalFrames = Math.max(60, Math.round(durSec * fps));

  // Sync external currentFrame when paused or scrubbing
  useEffect(() => {
    setDisplayFrame(currentFrame);
  }, [currentFrame]);

  // Sync player events: update local displayFrame without triggering App re-render on every frame
  useEffect(() => {
    const p = playerRef.current;
    if (!p) return;

    const onFrameUpdate = (e: any) => {
      const f = e.detail?.frame ?? 0;
      setDisplayFrame(f);
    };

    const onPlayState = () => setIsPlaying(true);
    const onPauseState = () => {
      setIsPlaying(false);
      if (playerRef.current) {
        onSeek(playerRef.current.getCurrentFrame());
      }
    };

    p.addEventListener('frameupdate', onFrameUpdate);
    p.addEventListener('play', onPlayState);
    p.addEventListener('pause', onPauseState);

    return () => {
      p.removeEventListener('frameupdate', onFrameUpdate);
      p.removeEventListener('play', onPlayState);
      p.removeEventListener('pause', onPauseState);
    };
  }, [playerRef, onSeek]);

  // 1. Split Seam Calculations
  const splitRatioRaw = manifest.styleConfig?.layout?.splitRatio || '50/50';
  const parseSplitPct = (ratioStr: string): number => {
    if (ratioStr.includes('/')) {
      const parts = ratioStr.split('/');
      const top = parseFloat(parts[0]);
      const bot = parseFloat(parts[1]);
      if (top + bot > 0) return (top / (top + bot)) * 100;
    }
    const val = parseFloat(ratioStr);
    if (!isNaN(val) && val > 0 && val < 1) return val * 100;
    if (!isNaN(val) && val >= 1 && val <= 100) return val;
    return 50;
  };
  const seamPct = Math.min(75, Math.max(25, parseSplitPct(splitRatioRaw)));

  // 2. Caption 2D Position Calculations
  const captionX = manifest.styleConfig?.layout?.captionX ?? 540;
  const captionY = manifest.styleConfig?.layout?.captionY ?? 960;
  const captionXPct = (captionX / 1080) * 100;
  const captionYPct = (captionY / 1920) * 100;

  // 3. Hook Card Calculations
  const hookCard = manifest.hookCard;
  const isHookCardEnabled = Boolean(hookCard?.enabled);
  const hookX = hookCard?.x ?? 540;
  const hookY = hookCard?.y ?? 360;
  const hookXPct = (hookX / 1080) * 100;
  const hookYPct = (hookY / 1920) * 100;
  const hookWidthPct = Math.min(95, Math.max(30, ((hookCard?.maxWidth ?? 860) / 1080) * 100));

  // 4. Layout Type (Strict condition: NEVER split seam on blurred_pillarbox, fullscreen, or smart_switch)
  const currentLayoutName = manifest.styleConfig?.layout?.name || manifest.layoutRanges?.[0]?.layout || 'split_50_50';
  const isSplitLayout = currentLayoutName === 'split_50_50' || currentLayoutName === 'split_42_58';

  // Handle Dragging Split Seam
  const handleSeamPointerDown = (e: React.PointerEvent) => {
    e.stopPropagation();
    e.preventDefault();
    setIsDraggingSeam(true);

    const onPointerMove = (moveEv: PointerEvent) => {
      if (!monitorRef.current) return;
      const rect = monitorRef.current.getBoundingClientRect();
      const relativeY = moveEv.clientY - rect.top;
      const pct = Math.min(75, Math.max(25, (relativeY / rect.height) * 100));
      const roundedTop = Math.round(pct);
      const roundedBot = 100 - roundedTop;
      if (onUpdateSplitRatio) {
        onUpdateSplitRatio(`${roundedTop}/${roundedBot}`);
      }
    };

    const onPointerUp = () => {
      setIsDraggingSeam(false);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
    };

    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
  };

  // Handle Free 2D Dragging of Captions
  const handleCaptionPointerDown = (e: React.PointerEvent) => {
    e.stopPropagation();
    e.preventDefault();
    setIsDraggingCaption(true);

    const onPointerMove = (moveEv: PointerEvent) => {
      if (!monitorRef.current) return;
      const rect = monitorRef.current.getBoundingClientRect();
      const relativeX = moveEv.clientX - rect.left;
      const relativeY = moveEv.clientY - rect.top;
      let rawX = (relativeX / rect.width) * 1080;
      let rawY = (relativeY / rect.height) * 1920;

      // Magnetic snap to center
      if (Math.abs(rawX - 540) < 32) rawX = 540;
      if (Math.abs(rawY - 960) < 32) rawY = 960;

      const clampedX = Math.min(1040, Math.max(40, Math.round(rawX)));
      const clampedY = Math.min(1880, Math.max(40, Math.round(rawY)));

      setDragInfo({ label: 'CAPTIONS', x: clampedX, y: clampedY });
      if (onUpdateCaptionPos) {
        onUpdateCaptionPos(clampedX, clampedY);
      } else if (onUpdateCaptionY) {
        onUpdateCaptionY(clampedY);
      }
    };

    const onPointerUp = () => {
      setIsDraggingCaption(false);
      setDragInfo(null);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
    };

    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
  };

  // Handle Free 2D Dragging of Visual Hook Card
  const handleHookCardPointerDown = (e: React.PointerEvent) => {
    e.stopPropagation();
    e.preventDefault();
    setIsDraggingHookCard(true);

    const onPointerMove = (moveEv: PointerEvent) => {
      if (!monitorRef.current) return;
      const rect = monitorRef.current.getBoundingClientRect();
      const relativeX = moveEv.clientX - rect.left;
      const relativeY = moveEv.clientY - rect.top;
      let rawX = (relativeX / rect.width) * 1080;
      let rawY = (relativeY / rect.height) * 1920;

      // Magnetic snap to center
      if (Math.abs(rawX - 540) < 32) rawX = 540;
      if (Math.abs(rawY - 360) < 24) rawY = 360;

      const clampedX = Math.min(1040, Math.max(40, Math.round(rawX)));
      const clampedY = Math.min(1880, Math.max(40, Math.round(rawY)));

      setDragInfo({ label: 'HOOK CARD', x: clampedX, y: clampedY });
      if (onUpdateHookCardPos) {
        onUpdateHookCardPos(clampedX, clampedY);
      }
    };

    const onPointerUp = () => {
      setIsDraggingHookCard(false);
      setDragInfo(null);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
    };

    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
  };

  // Handle Pan Dragging Inside Pane
  const handlePanePointerDown = (pane: 'facecam' | 'gameplay', e: React.PointerEvent) => {
    e.stopPropagation();
    setSelectedPane(pane);
    setIsPanningPane(true);

    const currentCrop: Crop =
      pane === 'facecam'
        ? manifest.facecamCrop || { xPct: 0, yPct: 0, wPct: 0.25, hPct: 0.28 }
        : manifest.gameplayCrop || { xPct: 0.22, yPct: 0, wPct: 0.56, hPct: 1.0 };

    dragStartRef.current = {
      x: e.clientX,
      y: e.clientY,
      initialCrop: { ...currentCrop },
    };

    const onPointerMove = (moveEv: PointerEvent) => {
      if (!monitorRef.current || !dragStartRef.current.initialCrop) return;
      const rect = monitorRef.current.getBoundingClientRect();
      const dxPx = moveEv.clientX - dragStartRef.current.x;
      const dyPx = moveEv.clientY - dragStartRef.current.y;

      const dxPct = dxPx / rect.width;
      const dyPct = dyPx / rect.height;

      const init = dragStartRef.current.initialCrop;
      const newXPct = Math.min(1 - init.wPct, Math.max(0, init.xPct - dxPct * 0.8));
      const newYPct = Math.min(1 - init.hPct, Math.max(0, init.yPct - dyPct * 0.8));

      if (onUpdateCrop) {
        onUpdateCrop(pane, {
          ...init,
          xPct: +newXPct.toFixed(4),
          yPct: +newYPct.toFixed(4),
        });
      }
    };

    const onPointerUp = () => {
      setIsPanningPane(false);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
    };

    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
  };

  // Handle Zoom (Wheel) on Selected Pane
  const handlePaneWheel = (pane: 'facecam' | 'gameplay', e: React.WheelEvent) => {
    e.stopPropagation();
    e.preventDefault();

    const crop: Crop =
      pane === 'facecam'
        ? manifest.facecamCrop || { xPct: 0, yPct: 0, wPct: 0.25, hPct: 0.28 }
        : manifest.gameplayCrop || { xPct: 0.22, yPct: 0, wPct: 0.56, hPct: 1.0 };

    // Zoom factor: negative deltaY means zoom in (reduce wPct/hPct)
    const factor = e.deltaY < 0 ? 0.92 : 1.08;
    const baseW = pane === 'facecam' ? 0.25 : 0.56;
    const baseH = pane === 'facecam' ? 0.28 : 1.0;

    // Minimum crop = max zoom (2.2x), Maximum crop = min zoom (1.0x)
    const newW = Math.min(baseW * 1.3, Math.max(baseW / 2.2, crop.wPct * factor));
    const newH = Math.min(baseH * 1.3, Math.max(baseH / 2.2, crop.hPct * factor));

    // Center zoom adjustment
    const deltaW = newW - crop.wPct;
    const deltaH = newH - crop.hPct;
    const newX = Math.min(1 - newW, Math.max(0, crop.xPct - deltaW / 2));
    const newY = Math.min(1 - newH, Math.max(0, crop.yPct - deltaH / 2));

    if (onUpdateCrop) {
      onUpdateCrop(pane, {
        xPct: +newX.toFixed(4),
        yPct: +newY.toFixed(4),
        wPct: +newW.toFixed(4),
        hPct: +newH.toFixed(4),
      });
    }
  };

  const togglePlay = () => {
    if (!playerRef.current) return;
    if (isPlaying) {
      playerRef.current.pause();
    } else {
      playerRef.current.play();
    }
  };

  const stepFrame = (delta: number) => {
    if (!playerRef.current) return;
    const target = Math.max(0, Math.min(totalFrames - 1, displayFrame + delta));
    playerRef.current.seekTo(target);
    setDisplayFrame(target);
    onSeek(target);
  };

  const toggleMute = () => {
    if (!playerRef.current) return;
    const newMuted = !isMuted;
    setIsMuted(newMuted);
    playerRef.current.setVolume(newMuted ? 0 : 1);
  };

  const cycleSpeed = () => {
    const rates = [1, 1.5, 0.5];
    const nextRate = rates[(rates.indexOf(playbackRate) + 1) % rates.length];
    setPlaybackRate(nextRate);
  };

  // Format timecode (MM:SS.ms)
  const formatTimecode = (frame: number) => {
    const totalSec = frame / fps;
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    return `${String(mins).padStart(2, '0')}:${secs.toFixed(2).padStart(5, '0')}`;
  };

  return (
    <section className="flex-1 h-full bg-[#09090B] bg-dot-grid flex flex-col items-center justify-between p-2.5 relative overflow-hidden select-none">
      {/* Top Monitor Action Bar (Canvas Edit Mode Toggle + Layout Badge) */}
      <div className="w-full max-w-xl flex items-center justify-between px-1 mb-1 shrink-0 text-xs">
        <button
          onClick={() => {
            setIsCanvasEditMode(!isCanvasEditMode);
            setSelectedPane(null);
          }}
          className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md font-mono text-[11px] font-semibold border transition-all ${
            isCanvasEditMode
              ? 'bg-[#F59E0B]/20 text-[#F59E0B] border-[#F59E0B] shadow-[0_0_10px_rgba(245,158,11,0.25)]'
              : 'bg-[#18181B] text-[#8E8E93] border-[rgba(255,255,255,0.08)] hover:text-[#F4F4F5]'
          }`}
          title="Toggle interactive on-screen canvas manipulation"
        >
          <Edit3 className="w-3.5 h-3.5" />
          <span>Edit on Canvas</span>
        </button>

        <div className="flex items-center gap-2">
          {selectedPane && (
            <div className="flex items-center gap-1.5 bg-[#18181B] px-2 py-0.5 rounded border border-[#F59E0B]/40 text-[10px] font-mono text-[#F59E0B]">
              <span>PANE: {selectedPane.toUpperCase()}</span>
              <button
                onClick={() => setSelectedPane(null)}
                className="hover:text-[#FFFFFF] ml-1"
                title="Deselect pane"
              >
                ✕
              </button>
            </div>
          )}
          <span className="text-[10px] font-mono text-[#8E8E93] uppercase bg-[#18181B] px-2 py-0.5 rounded border border-[rgba(255,255,255,0.05)]">
            {currentLayoutName}
          </span>
        </div>
      </div>

      {/* 9:16 Monitor Container */}
      <div className="flex-1 w-full flex items-center justify-center relative min-h-0">
        <div
          ref={monitorRef}
          className="relative aspect-[9/16] h-full max-h-[calc(100vh-275px)] rounded-lg overflow-hidden border border-[rgba(255,255,255,0.12)] shadow-2xl bg-[#000000]"
          style={{ maxHeight: 'calc(100vh - 275px)' }}
        >
          {/* Remotion Player */}
          <Player
            ref={playerRef}
            component={ClipHavocShort as any}
            inputProps={manifest}
            durationInFrames={totalFrames}
            fps={fps}
            compositionWidth={1080}
            compositionHeight={1920}
            loop={isLooping}
            playbackRate={playbackRate}
            acknowledgeRemotionLicense
            style={{ width: '100%', height: '100%' }}
            controls={false}
          />

          {/* Toggleable Safe-Zone HUD Overlay (pointer-events: none so it never blocks clicks) */}
          {showSafeZones && (
            <div className="absolute inset-0 pointer-events-none z-20">
              {/* Cyan Content Safe Box (792 x 1200 relative to 1080x1920) */}
              <div
                style={{
                  position: 'absolute',
                  top: `${(288 / 1920) * 100}%`,
                  left: `${(144 / 1080) * 100}%`,
                  width: `${(792 / 1080) * 100}%`,
                  height: `${(1200 / 1920) * 100}%`,
                  border: '2px dashed rgba(0, 240, 255, 0.85)',
                  boxShadow: '0 0 10px rgba(0, 240, 255, 0.25)',
                }}
              >
                <div className="absolute top-1 left-1.5 px-1 bg-[rgba(0,240,255,0.25)] text-[#00F0FF] text-[9px] font-mono font-bold rounded">
                  SAFE CONTENT (792x1200)
                </div>
              </div>

              {/* Bottom Caption Exclusion Line */}
              <div
                style={{
                  position: 'absolute',
                  top: `${((1920 - 432) / 1920) * 100}%`,
                  left: 0,
                  width: '100%',
                  borderTop: '1px dashed rgba(239, 68, 68, 0.75)',
                }}
              >
                <span className="absolute bottom-1 left-2 text-[8px] font-mono text-[#EF4444] bg-[#09090B]/80 px-1 rounded">
                  PLATFORM UI EXCLUSION (432px)
                </span>
              </div>

              {/* Right Action Rail (TikTok/Shorts Button Overlay Exclusion) */}
              <div
                style={{
                  position: 'absolute',
                  top: `${(288 / 1920) * 100}%`,
                  right: 0,
                  width: `${(144 / 1080) * 100}%`,
                  height: `${(1200 / 1920) * 100}%`,
                  background: 'rgba(245, 158, 11, 0.1)',
                  borderLeft: '1px dashed rgba(245, 158, 11, 0.6)',
                }}
              >
                <span className="absolute top-2 right-1 text-[7px] font-mono text-[#F59E0B] [writing-mode:vertical-rl] tracking-wider">
                  ACTION RAIL
                </span>
              </div>
            </div>
          )}

          {/* Interactive Canvas Manipulation Overlay (Active when isCanvasEditMode is true) */}
          {isCanvasEditMode && (
            <div className="absolute inset-0 z-30 select-none">
              {/* 1. Split Panes (Top Cam & Bottom Gameplay) */}
              {isSplitLayout && (
                <>
                  {/* Top Facecam Pane Selection Region */}
                  <div
                    onClick={() => setSelectedPane('facecam')}
                    onPointerDown={(e) => selectedPane === 'facecam' && handlePanePointerDown('facecam', e)}
                    onWheel={(e) => selectedPane === 'facecam' && handlePaneWheel('facecam', e)}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      height: `${seamPct}%`,
                      cursor: selectedPane === 'facecam' ? 'grab' : 'pointer',
                    }}
                    className={`transition-colors ${
                      selectedPane === 'facecam'
                        ? 'border-2 border-dashed border-[#F59E0B] bg-[rgba(245,158,11,0.08)]'
                        : 'hover:bg-white/5'
                    }`}
                  >
                    {selectedPane === 'facecam' && (
                      <div className="absolute top-2 left-2 flex items-center gap-1 bg-[#18181B]/90 border border-[#F59E0B] px-2 py-0.5 rounded text-[9px] font-mono font-bold text-[#F59E0B] shadow-md">
                        <Move className="w-3 h-3" />
                        <span>FACECAM (Drag to Pan · Wheel to Zoom)</span>
                      </div>
                    )}
                  </div>

                  {/* Draggable Horizontal Split Seam Divider Bar */}
                  <div
                    onPointerDown={handleSeamPointerDown}
                    style={{
                      position: 'absolute',
                      top: `${seamPct}%`,
                      left: 0,
                      width: '100%',
                      height: '24px',
                      transform: 'translateY(-50%)',
                      cursor: 'row-resize',
                    }}
                    className="flex items-center justify-center group z-40"
                  >
                    {/* Seam Glow Line */}
                    <div className="w-full h-[3px] bg-[#FFFFFF] shadow-[0_0_8px_#FFF] group-hover:bg-[#F59E0B] group-hover:shadow-[0_0_12px_#F59E0B] transition-colors" />

                    {/* Centered Grab Handle Pill */}
                    <div
                      className={`absolute px-2.5 py-0.5 rounded-full text-[8px] font-mono font-bold transition-all flex items-center gap-1 shadow-lg border ${
                        isDraggingSeam
                          ? 'bg-[#F59E0B] text-[#09090B] border-[#F59E0B] scale-110 shadow-[0_0_12px_rgba(245,158,11,0.8)]'
                          : 'bg-[#18181B] text-[#F4F4F5] border-[rgba(255,255,255,0.2)] group-hover:border-[#F59E0B] group-hover:text-[#F59E0B]'
                      }`}
                    >
                      <ArrowUpDown className="w-2.5 h-2.5" />
                      <span>{Math.round(seamPct)}% / {Math.round(100 - seamPct)}%</span>
                    </div>
                  </div>

                  {/* Bottom Gameplay Pane Selection Region */}
                  <div
                    onClick={() => setSelectedPane('gameplay')}
                    onPointerDown={(e) => selectedPane === 'gameplay' && handlePanePointerDown('gameplay', e)}
                    onWheel={(e) => selectedPane === 'gameplay' && handlePaneWheel('gameplay', e)}
                    style={{
                      position: 'absolute',
                      top: `${seamPct}%`,
                      left: 0,
                      width: '100%',
                      bottom: 0,
                      cursor: selectedPane === 'gameplay' ? 'grab' : 'pointer',
                    }}
                    className={`transition-colors ${
                      selectedPane === 'gameplay'
                        ? 'border-2 border-dashed border-[#F59E0B] bg-[rgba(245,158,11,0.08)]'
                        : 'hover:bg-white/5'
                    }`}
                  >
                    {selectedPane === 'gameplay' && (
                      <div className="absolute top-2 left-2 flex items-center gap-1 bg-[#18181B]/90 border border-[#F59E0B] px-2 py-0.5 rounded text-[9px] font-mono font-bold text-[#F59E0B] shadow-md">
                        <Move className="w-3 h-3" />
                        <span>GAMEPLAY (Drag to Pan · Wheel to Zoom)</span>
                      </div>
                    )}
                  </div>
                </>
              )}

              {/* 2. Floating Canvas Toolbar (Appears when a pane is selected) */}
              {selectedPane && (
                <div className="absolute top-3 right-3 flex items-center gap-1 bg-[#18181B]/95 border border-[#F59E0B] rounded-lg p-1 shadow-2xl z-50">
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      if (onResetCrop) onResetCrop(selectedPane);
                    }}
                    className="flex items-center gap-1 px-2 py-1 rounded bg-[#202024] hover:bg-[#27272A] text-[#F4F4F5] text-[10px] font-semibold transition-colors"
                    title="Reset Crop to Default"
                  >
                    <RotateCcw className="w-3 h-3 text-[#F59E0B]" />
                    <span>Reset</span>
                  </button>

                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      if (onSwapPanes) onSwapPanes();
                    }}
                    className="flex items-center gap-1 px-2 py-1 rounded bg-[#202024] hover:bg-[#27272A] text-[#F4F4F5] text-[10px] font-semibold transition-colors"
                    title="Swap Top & Bottom Video Panes"
                  >
                    <ArrowUpDown className="w-3 h-3 text-[#38BDF8]" />
                    <span>Swap</span>
                  </button>

                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      if (onToggleHideCam) onToggleHideCam();
                    }}
                    className="flex items-center gap-1 px-2 py-1 rounded bg-[#202024] hover:bg-[#27272A] text-[#F4F4F5] text-[10px] font-semibold transition-colors"
                    title="Toggle Cam Visibility"
                  >
                    {manifest.hideLogos ? (
                      <Eye className="w-3 h-3 text-[#10B981]" />
                    ) : (
                      <EyeOff className="w-3 h-3 text-[#EF4444]" />
                    )}
                    <span>{manifest.hideLogos ? 'Show Cam' : 'Hide Cam'}</span>
                  </button>
                </div>
              )}

              {/* Top-Left Dragging Coordinates Readout Badge (Only visible when dragging) */}
              {dragInfo && (
                <div className="absolute top-2.5 left-2.5 z-50 flex items-center gap-1.5 bg-[#18181B]/95 border border-[#F59E0B] px-2.5 py-1 rounded text-[10px] font-mono font-bold text-[#F59E0B] shadow-2xl backdrop-blur-sm pointer-events-none">
                  <Move className="w-3.5 h-3.5 animate-pulse" />
                  <span>
                    {dragInfo.label}: X={dragInfo.x}px · Y={dragInfo.y}px
                  </span>
                </div>
              )}

              {/* 3. Draggable Caption Transparent Direct Hit Box (Zero Opaque Stickers) */}
              <div
                onPointerDown={handleCaptionPointerDown}
                style={{
                  position: 'absolute',
                  top: `${captionYPct}%`,
                  left: `${captionXPct}%`,
                  width: '68%',
                  height: '14%',
                  transform: 'translate(-50%, -50%)',
                  cursor: 'move',
                }}
                className={`z-40 rounded transition-all group ${
                  isDraggingCaption
                    ? 'border border-dashed border-[#F59E0B] bg-[rgba(245,158,11,0.08)]'
                    : 'border border-transparent hover:border-dashed hover:border-[#F59E0B]/60 hover:bg-[rgba(245,158,11,0.02)]'
                }`}
                title="Click & drag anywhere to reposition captions freely across canvas"
              />

              {/* 4. Draggable Visual Hook Card Transparent Direct Hit Box */}
              {isHookCardEnabled && (
                <div
                  onPointerDown={handleHookCardPointerDown}
                  style={{
                    position: 'absolute',
                    top: `${hookYPct}%`,
                    left: `${hookXPct}%`,
                    width: `${hookWidthPct}%`,
                    height: '10%',
                    transform: 'translate(-50%, -50%)',
                    cursor: 'move',
                  }}
                  className={`z-40 rounded transition-all group ${
                    isDraggingHookCard
                      ? 'border border-dashed border-[#38BDF8] bg-[rgba(56,189,248,0.1)]'
                      : 'border border-transparent hover:border-dashed hover:border-[#38BDF8]/60 hover:bg-[rgba(56,189,248,0.02)]'
                  }`}
                  title="Click & drag anywhere to reposition Hook Card freely across canvas"
                />
              )}
            </div>
          )}
        </div>
      </div>

      {/* Docked Transport Bar */}
      <div className="h-10 px-3 bg-[#111113] border border-[rgba(255,255,255,0.08)] rounded-lg flex items-center justify-between gap-4 shadow-lg shrink-0 mt-2 max-w-xl w-full">
        {/* Left: Playback Controls */}
        <div className="flex items-center gap-1">
          <button
            onClick={() => stepFrame(-1)}
            className="p-1 rounded hover:bg-[#202024] text-[#8E8E93] hover:text-[#F4F4F5] transition-colors"
            title="Step Back 1 Frame (←)"
          >
            <SkipBack className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={togglePlay}
            className="p-1.5 rounded-full bg-[#F59E0B] hover:bg-[#D97706] text-[#09090B] font-bold transition-all shadow-[0_0_8px_rgba(245,158,11,0.4)]"
            title="Play / Pause (Space)"
          >
            {isPlaying ? (
              <Pause className="w-4 h-4 fill-current" />
            ) : (
              <Play className="w-4 h-4 fill-current ml-0.5" />
            )}
          </button>
          <button
            onClick={() => stepFrame(1)}
            className="p-1 rounded hover:bg-[#202024] text-[#8E8E93] hover:text-[#F4F4F5] transition-colors"
            title="Step Forward 1 Frame (→)"
          >
            <SkipForward className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Center: Timecode & Frame Readout */}
        <div className="flex items-center gap-1.5 font-mono text-xs text-[#F4F4F5]">
          <span className="font-semibold text-[#F59E0B]">{formatTimecode(displayFrame)}</span>
          <span className="text-[#52525B]">/</span>
          <span className="text-[#8E8E93]">{formatTimecode(totalFrames)}</span>
          <span className="text-[10px] text-[#52525B] ml-2 px-1.5 py-0.5 bg-[#18181B] rounded border border-[rgba(255,255,255,0.05)]">
            F{displayFrame}
          </span>
        </div>

        {/* Right: Audio / Loop / Speed Controls */}
        <div className="flex items-center gap-1.5">
          <button
            onClick={() => setIsLooping(!isLooping)}
            className={`p-1 rounded transition-colors ${
              isLooping ? 'text-[#F59E0B]' : 'text-[#8E8E93] hover:text-[#F4F4F5]'
            }`}
            title="Toggle Loop"
          >
            <Repeat className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={toggleMute}
            className={`p-1 rounded transition-colors ${
              isMuted ? 'text-[#EF4444]' : 'text-[#8E8E93] hover:text-[#F4F4F5]'
            }`}
            title="Toggle Mute"
          >
            {isMuted ? <VolumeX className="w-3.5 h-3.5" /> : <Volume2 className="w-3.5 h-3.5" />}
          </button>
          <button
            onClick={cycleSpeed}
            className="flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono text-[#8E8E93] hover:text-[#F4F4F5] hover:bg-[#202024] border border-[rgba(255,255,255,0.05)]"
            title="Playback Speed"
          >
            <Gauge className="w-3 h-3 text-[#F59E0B]" />
            <span>{playbackRate}x</span>
          </button>
        </div>
      </div>
    </section>
  );
});