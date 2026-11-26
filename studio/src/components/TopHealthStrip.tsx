import React from 'react';
import { RefreshCw, Zap } from 'lucide-react';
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
    title={detail || label}
    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border ${
      ok
        ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
        : 'bg-red-500/10 border-red-500/30 text-red-300'
    }`}
  >
    <span className={`w-1.5 h-1.5 rounded-full ${ok ? 'bg-emerald-400' : 'bg-red-400'}`} />
    <span>{label}</span>
    {detail ? <span className="text-[10px] opacity-75 font-mono hidden xl:inline">{detail}</span> : null}
  </div>
);

export const TopHealthStrip: React.FC<TopHealthStripProps> = ({ health, loading, onRefresh }) => {
  const fFree = health?.disk?.['F:'];
  const dFree = health?.disk?.['D:'];

  return (
    <header className="h-12 shrink-0 border-b border-white/10 bg-[#0C0C0F] px-4 flex items-center justify-between gap-3">
      <div className="flex items-center gap-2.5 min-w-0">
        <div className="w-7 h-7 rounded-lg bg-gradient-to-br from-amber-500 to-orange-600 flex items-center justify-center shadow-lg shadow-amber-500/20">
          <Zap className="w-4 h-4 text-black fill-black" />
        </div>
        <span className="font-bold text-sm tracking-tight text-white">ClipHavoc</span>
        <span className="text-[11px] px-1.5 py-0.5 rounded bg-white/5 text-zinc-400 border border-white/10 font-mono">
          Studio v2
        </span>
      </div>

      {/* 1-line Live System Health Badges */}
      <div className="flex items-center gap-2 overflow-x-auto no-scrollbar">
        <StatusBadge
          label="FFmpeg"
          ok={Boolean(health?.ffmpeg?.ok)}
          detail={health?.ffmpeg?.ok ? 'ready' : 'missing'}
        />
        <StatusBadge
          label="NVENC"
          ok={Boolean(health?.h264_nvenc?.ok)}
          detail={health?.h264_nvenc?.ok ? 'RTX' : health?.h264_nvenc?.encoder || 'cpu'}
        />
        <StatusBadge
          label="Remotion"
          ok={Boolean(health?.remotion_node?.ok)}
          detail={health?.remotion_node?.node_version || ''}
        />
        <StatusBadge
          label="Qwen3-TTS"
          ok={Boolean(health?.qwen3_tts?.ok)}
          detail={health?.qwen3_tts?.cuda_available ? 'CUDA+D:' : 'check'}
        />
        <StatusBadge
          label={`LLM: ${health?.llm?.provider ? health.llm.provider.toUpperCase() : '...'}`}
          ok={Boolean(health?.llm?.ok)}
          detail={health?.llm?.model}
        />
        <div
          title={dFree?.exists ? `F: ${fFree?.free_gb ?? 0} GB free | D: ${dFree.free_gb} GB free` : 'Disk telemetry'}
          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-mono bg-white/5 border border-white/10 text-zinc-300"
        >
          <span>F: Free</span>
          <span className="text-amber-300 font-semibold">
            {fFree?.exists ? `${fFree.free_gb.toFixed(1)} GB` : '--'}
          </span>
        </div>

        <button
          type="button"
          onClick={onRefresh}
          disabled={loading}
          title="Refresh health diagnostics"
          className="p-1.5 rounded-lg border border-white/10 bg-white/5 hover:bg-white/10 text-zinc-300 hover:text-white transition"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>
    </header>
  );
};
