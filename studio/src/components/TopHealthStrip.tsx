import React from 'react';
import { HardDrive, RefreshCw, Zap } from 'lucide-react';
import CountUp from './CountUp';
import { HealthSnapshot } from '../types';

interface TopHealthStripProps {
  health: HealthSnapshot | null;
  loading: boolean;
  onRefresh: () => void;
}

interface PillProps {
  label: string;
  ok: boolean;
  detail?: string;
}

const StatusBadge: React.FC<PillProps> = ({ label, ok, detail }) => (
  <div
    title={detail ? `${label}: ${detail}` : label}
    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-medium border transition-colors shrink-0 whitespace-nowrap ${
      ok
        ? 'bg-white/[0.03] border-white/[0.08] text-zinc-200'
        : 'bg-red-500/10 border-red-500/30 text-red-300'
    }`}
  >
    <span
      className={`w-1.5 h-1.5 rounded-full shrink-0 ${
        ok ? 'bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.6)]' : 'bg-red-400'
      }`}
    />
    <span className="tracking-tight">{label}</span>
    {detail ? (
      <span className="text-[10px] text-zinc-400 font-mono-numbers whitespace-nowrap hidden md:inline">
        {detail}
      </span>
    ) : null}
  </div>
);

export const TopHealthStrip: React.FC<TopHealthStripProps> = ({ health, loading, onRefresh }) => {
  const wsDrive = health?.workspace_drive || Object.keys(health?.disk || {})[0] || 'Disk';
  const wsDisk = health?.disk?.[wsDrive];
  const wsFreeGb = health?.workspace_free_gb ?? wsDisk?.free_gb;
  const wsExists = typeof wsFreeGb === 'number' && (wsDisk ? wsDisk.exists : wsFreeGb > 0);

  const cacheDrive = health?.cache_drive;
  const cacheDisk = cacheDrive ? health?.disk?.[cacheDrive] : undefined;
  const cacheFreeGb = health?.cache_free_gb ?? cacheDisk?.free_gb;
  const hasDistinctCache = Boolean(cacheDrive && cacheDrive !== wsDrive && typeof cacheFreeGb === 'number');

  const diskTitle = hasDistinctCache
    ? `${wsDrive} ${(wsFreeGb ?? 0).toFixed(1)} GB free | ${cacheDrive} ${(cacheFreeGb ?? 0).toFixed(1)} GB free`
    : `${wsDrive} ${(wsFreeGb ?? 0).toFixed(1)} GB free`;

  return (
    <header className="h-12 shrink-0 border-b border-white/[0.08] bg-[#0B0B0E]/95 backdrop-blur-md px-4 flex items-center justify-between gap-4">
      <div className="flex items-center gap-2.5 min-w-0">
        <div className="w-7 h-7 rounded-lg bg-gradient-to-br from-amber-400 to-orange-600 flex items-center justify-center shadow-md shadow-amber-500/20 ring-1 ring-amber-300/30">
          <Zap className="w-4 h-4 text-black fill-black" />
        </div>
        <div className="flex items-baseline gap-2">
          <span className="font-semibold text-sm tracking-tight text-white">ClipHavoc</span>
          <span className="text-[10px] px-1.5 py-0.5 rounded-md bg-white/[0.04] text-zinc-400 border border-white/[0.08] font-mono-numbers">
            STUDIO
          </span>
        </div>
      </div>

      {/* Broadcast System Health Strip */}
      <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
        <StatusBadge
          label="FFmpeg"
          ok={!health || Boolean(health.ffmpeg?.ok)}
          detail={!health ? 'checking' : health.ffmpeg?.ok ? 'ready' : 'missing'}
        />
        <StatusBadge
          label="NVENC"
          ok={!health || Boolean(health.h264_nvenc?.ok)}
          detail={!health ? 'checking' : health.h264_nvenc?.ok ? 'RTX' : health.h264_nvenc?.encoder || 'cpu'}
        />
        <StatusBadge
          label="Remotion"
          ok={!health || Boolean(health.remotion_node?.ok)}
          detail={!health ? 'checking' : health.remotion_node?.node_version || (health.remotion_node?.ok ? 'ready' : 'missing')}
        />
        <StatusBadge
          label="Qwen3-TTS"
          ok={!health || Boolean(health.qwen3_tts?.ok)}
          detail={!health ? 'checking' : health.qwen3_tts?.cuda_available ? 'CUDA' : 'standby'}
        />
        <StatusBadge
          label={health?.llm?.provider ? health.llm.provider.toUpperCase() : 'LLM'}
          ok={!health || Boolean(health.llm?.ok)}
          detail={!health ? 'checking' : health.llm?.model || 'deterministic'}
        />

        <div className="w-px h-4 bg-white/[0.08] mx-1 hidden sm:block" />

        <div
          title={diskTitle}
          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-mono-numbers bg-white/[0.03] border border-white/[0.08] text-zinc-300 shrink-0 whitespace-nowrap"
        >
          <HardDrive className="w-3 h-3 text-amber-400/80" />
          <span className="text-zinc-400">{wsDrive}</span>
          <span className="text-amber-300 font-semibold">
            {wsExists ? (
              <CountUp to={Number((wsFreeGb ?? 0).toFixed(1))} decimals={1} duration={0.45} suffix=" GB" />
            ) : (
              '--'
            )}
          </span>
        </div>

        <button
          type="button"
          onClick={onRefresh}
          disabled={loading}
          title="Refresh system telemetry"
          className="p-1.5 rounded-lg border border-white/[0.08] bg-white/[0.03] hover:bg-white/[0.08] hover:border-white/[0.16] text-zinc-400 hover:text-white transition"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-amber-400' : ''}`} />
        </button>
      </div>
    </header>
  );
};
