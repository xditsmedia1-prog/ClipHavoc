import React, { useRef, useState, useEffect, useCallback } from 'react';
import { Player, PlayerRef } from '@remotion/player';
import { ClipManifest } from '../types';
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
} from 'lucide-react';

interface CenterStageProps {
  manifest: ClipManifest;
  showSafeZones: boolean;
  currentFrame: number;
  onSeek: (frame: number) => void;
  playerRef: React.RefObject<PlayerRef>;
}

export const CenterStage: React.FC<CenterStageProps> = React.memo(({
  manifest,
  showSafeZones,
  currentFrame,
  onSeek,
  playerRef,
}) => {
  const monitorRef = useRef<HTMLDivElement>(null);

  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [isLooping, setIsLooping] = useState<boolean>(true);
  const [isMuted, setIsMuted] = useState<boolean>(false);
  const [playbackRate, setPlaybackRate] = useState<number>(1);

  // Decoupled timecode frame (updated locally at 60fps without re-rendering parent App)
  const [displayFrame, setDisplayFrame] = useState<number>(currentFrame);

  const fps = manifest.fps || 60;
  const durSec = manifest.durationSec || 30;
  const preEffectFrames =
    manifest.preEffect?.enabled && manifest.preEffect?.preset && manifest.preEffect.preset !== 'none'
      ? Math.round((manifest.preEffect.durationSec ?? 1.5) * fps)
      : 0;
  const totalFrames = Math.max(60, Math.round(durSec * fps) + preEffectFrames);

  // Sync external currentFrame when scrubbing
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

  // Transport actions
  const togglePlay = useCallback(() => {
    const p = playerRef.current;
    if (!p) return;
    if (p.isPlaying()) {
      p.pause();
    } else {
      p.play();
    }
  }, [playerRef]);

  const stepFrame = useCallback((delta: number) => {
    const p = playerRef.current;
    if (!p) return;
    const cur = p.getCurrentFrame();
    const nextF = Math.max(0, Math.min(totalFrames - 1, cur + delta));
    p.seekTo(nextF);
    setDisplayFrame(nextF);
    onSeek(nextF);
  }, [playerRef, totalFrames, onSeek]);

  const toggleMute = useCallback(() => {
    const p = playerRef.current;
    if (!p) return;
    if (p.isMuted()) {
      p.unmute();
      setIsMuted(false);
    } else {
      p.mute();
      setIsMuted(true);
    }
  }, [playerRef]);

  const cycleSpeed = useCallback(() => {
    const rates = [1, 1.25, 1.5, 2];
    const nextIdx = (rates.indexOf(playbackRate) + 1) % rates.length;
    const nextRate = rates[nextIdx];
    setPlaybackRate(nextRate);
  }, [playbackRate]);

  const formatTimecode = (frameNum: number): string => {
    const totalSeconds = frameNum / fps;
    const mins = Math.floor(totalSeconds / 60);
    const secs = Math.floor(totalSeconds % 60);
    const frames = Math.floor(frameNum % fps);
    return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}:${String(frames).padStart(2, '0')}`;
  };

  return (
    <section className="flex-1 h-full flex flex-col items-center justify-between p-3 select-none overflow-hidden bg-[#0D0D0E]">
      {/* 9:16 Clean Monitor Box */}
      <div className="flex-1 w-full flex items-center justify-center min-h-0 relative">
        <div
          ref={monitorRef}
          style={{ aspectRatio: '9 / 16' }}
          className="h-full max-h-full max-w-full relative rounded-lg overflow-hidden shadow-[0_16px_48px_rgba(0,0,0,0.85)] border border-[rgba(255,255,255,0.08)] bg-[#000000]"
        >
          {/* Remotion Live Canvas Preview */}
          <Player
            ref={playerRef}
            component={ClipHavocShort}
            inputProps={manifest}
            durationInFrames={totalFrames}
            compositionWidth={1080}
            compositionHeight={1920}
            fps={fps}
            loop={isLooping}
            playbackRate={playbackRate}
            style={{
              width: '100%',
              height: '100%',
            }}
            controls={false}
          />

          {/* Toggleable Safe-Zone HUD Overlay (pointer-events: none) */}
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
