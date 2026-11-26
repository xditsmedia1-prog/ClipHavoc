import React, { useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Download,
  FileEdit,
  Film,
  Image as ImageIcon,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Scissors,
  Send,
  Terminal,
  X,
  XCircle,
} from 'lucide-react';
import { ClipSummary, JobRecord } from '../types';

interface ClipsQueueViewProps {
  jobs: JobRecord[];
  clips: ClipSummary[];
  onCancelJob: (jobId: string) => void;
  onRetryJob: (jobId: string) => void;
  onEditClip: (clipId: string) => void;
  onSendToPublish: (clipId: string) => void;
  onRefresh: () => void;
}

const PIPELINE_STAGES = ['Ingesting', 'DSP', 'Hinglish', 'TTS', 'Remotion'];

const statusBadgeStyle = (status: JobRecord['status']) => {
  switch (status) {
    case 'running':
      return 'bg-amber-500/15 border-amber-500/40 text-amber-300';
    case 'queued':
      return 'bg-sky-500/15 border-sky-500/40 text-sky-300';
    case 'completed':
      return 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300';
    case 'interrupted':
      return 'bg-orange-500/15 border-orange-500/40 text-orange-300';
    case 'cancelled':
      return 'bg-zinc-500/15 border-zinc-500/40 text-zinc-300';
    default:
      return 'bg-red-500/15 border-red-500/40 text-red-300';
  }
};

export const ClipsQueueView: React.FC<ClipsQueueViewProps> = ({
  jobs,
  clips,
  onCancelJob,
  onRetryJob,
  onEditClip,
  onSendToPublish,
  onRefresh,
}) => {
  const [expandedLogs, setExpandedLogs] = useState<Record<string, boolean>>({});
  const [statusFilter, setStatusFilter] = useState<'all' | 'draft' | 'exported'>('all');
  const [previewModal, setPreviewModal] = useState<{
    title: string;
    videoUrl?: string | null;
    sheetUrl?: string | null;
  } | null>(null);

  const toggleLog = (id: string) => {
    setExpandedLogs((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const filteredClips = clips.filter((c) => {
    if (statusFilter === 'all') return true;
    return c.status === statusFilter;
  });

  const draftCount = clips.filter((c) => c.status === 'draft').length;
  const exportedCount = clips.filter((c) => c.status === 'exported').length;

  return (
    <div className="h-full overflow-y-auto p-6 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-bold text-white">My Clips & Live Queue</h1>
          <p className="text-xs text-zinc-400 mt-0.5">
            Draft manifests and exported 1080×1920 shorts (`output/shorts/`).
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-zinc-200"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Refresh
        </button>
      </div>

      {/* Live Job Queue Section */}
      <section className="space-y-3">
        <div className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
          Job Queue ({jobs.length})
        </div>

        {jobs.length === 0 ? (
          <div className="p-5 rounded-2xl bg-dark-surface border border-white/10 text-xs text-zinc-500">
            No jobs recorded yet. Start a draft batch from Create Clips or export from Clip Editor.
          </div>
        ) : (
          <div className="space-y-2.5">
            {jobs.map((job) => {
              const pct = Math.round((job.progress || 0) * 100);
              const isActive = job.status === 'queued' || job.status === 'running';
              const canRetry =
                job.status === 'interrupted' ||
                job.status === 'failed' ||
                job.status === 'cancelled';
              const showLogs = Boolean(expandedLogs[job.id]);
              const isDraftJob = Boolean(job.payload?.prepare_only || job.result?.prepare_only);
              const createdIds: string[] = Array.isArray(job.result?.clip_ids)
                ? job.result!.clip_ids
                : job.clip_id
                ? [job.clip_id]
                : [];

              return (
                <div
                  key={job.id}
                  className="p-4 rounded-2xl bg-dark-surface border border-white/10 space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5 min-w-0">
                      <span
                        className={`px-2.5 py-0.5 rounded-full text-[11px] font-semibold border uppercase ${statusBadgeStyle(
                          job.status
                        )}`}
                      >
                        {job.status}
                      </span>
                      <span className="font-mono text-xs text-zinc-300 font-semibold">{job.id}</span>
                      <span className="text-xs px-2 py-0.5 rounded bg-white/5 text-zinc-300 border border-white/10">
                        {job.mode} • {job.lane}
                        {isDraftJob ? ' • Draft-First' : ''}
                      </span>
                      {job.total_frames > 0 && (
                        <span className="text-[11px] font-mono text-amber-300">
                          {job.frame}/{job.total_frames} frames {job.eta ? `(${job.eta})` : ''}
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      {createdIds.length > 0 && job.status === 'completed' && (
                        <button
                          type="button"
                          onClick={() => onEditClip(createdIds[0])}
                          className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-amber-500 hover:bg-amber-400 text-black text-xs font-bold"
                        >
                          <Scissors className="w-3.5 h-3.5" />
                          Open in Clip Editor ({createdIds.length})
                        </button>
                      )}
                      {isActive && (
                        <button
                          type="button"
                          onClick={() => onCancelJob(job.id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-red-500/15 hover:bg-red-500/25 border border-red-500/40 text-xs text-red-200 font-medium"
                        >
                          <XCircle className="w-3.5 h-3.5" />
                          Cancel
                        </button>
                      )}
                      {canRetry && (
                        <button
                          type="button"
                          onClick={() => onRetryJob(job.id)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-sky-500/15 hover:bg-sky-500/25 border border-sky-500/40 text-xs text-sky-200 font-medium"
                        >
                          <RotateCcw className="w-3.5 h-3.5" />
                          Retry
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => toggleLog(job.id)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-zinc-300"
                      >
                        <Terminal className="w-3.5 h-3.5" />
                        Logs
                        {showLogs ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                      </button>
                    </div>
                  </div>

                  {/* Stage Stepper + Progress Bar */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-[11px]">
                      <div className="flex items-center gap-2 overflow-x-auto">
                        {PIPELINE_STAGES.map((st, idx) => {
                          const curIdx = PIPELINE_STAGES.indexOf(job.stage);
                          const isCurrent = job.stage === st && job.status === 'running';
                          const isPassed = job.status === 'completed' || (curIdx > idx && curIdx >= 0);
                          return (
                            <span
                              key={st}
                              className={`px-2 py-0.5 rounded text-[10px] font-medium ${
                                isCurrent
                                  ? 'bg-amber-500 text-black font-bold'
                                  : isPassed
                                  ? 'bg-emerald-500/20 text-emerald-300'
                                  : 'bg-white/5 text-zinc-500'
                              }`}
                            >
                              {st}
                            </span>
                          );
                        })}
                      </div>
                      <span className="font-mono text-zinc-300 font-semibold">{pct}%</span>
                    </div>

                    <div className="h-2 rounded-full bg-dark-control overflow-hidden border border-white/5">
                      <div
                        className={`h-full transition-all duration-300 ${
                          job.status === 'failed' || job.status === 'interrupted'
                            ? 'bg-red-500'
                            : job.status === 'completed'
                            ? 'bg-emerald-500'
                            : 'bg-amber-500'
                        }`}
                        style={{ width: `${Math.max(2, pct)}%` }}
                      />
                    </div>

                    <div className="flex items-center justify-between text-[11px] text-zinc-400">
                      <span className="truncate font-mono">{job.last_log || job.stage}</span>
                      {job.error && (
                        <span className="text-red-300 flex items-center gap-1 shrink-0 ml-2">
                          <AlertTriangle className="w-3 h-3" />
                          {job.error}
                        </span>
                      )}
                    </div>
                  </div>

                  {showLogs && (
                    <pre className="p-3 rounded-xl bg-black/70 border border-white/10 text-[11px] font-mono text-zinc-300 max-h-48 overflow-y-auto whitespace-pre-wrap break-words">
                      {(job.log_tail || []).join('\n') || 'No log lines yet.'}
                    </pre>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Finished & Draft Clips Grid */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
            Clips ({filteredClips.length})
          </div>
          <div className="flex items-center gap-1.5 text-xs">
            {(
              [
                ['all', `All (${clips.length})`],
                ['draft', `Drafts (${draftCount})`],
                ['exported', `Exported (${exportedCount})`],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setStatusFilter(k)}
                className={`px-2.5 py-1 rounded-lg border transition ${
                  statusFilter === k
                    ? 'bg-amber-500/20 border-amber-500/50 text-amber-200 font-semibold'
                    : 'bg-dark-surface border-white/10 text-zinc-400 hover:text-zinc-200'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        {filteredClips.length === 0 ? (
          <div className="p-8 rounded-2xl bg-dark-surface border border-white/10 text-center text-sm text-zinc-500">
            No clips matching this filter in `output/shorts/`.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
            {filteredClips.map((clip) => {
              const isDraft = clip.status === 'draft';
              // Zero-404 guard: show review sheet if has_sheet, else source preview frame if has_source_frame
              const thumbUrl = clip.has_sheet && clip.sheet_url
                ? clip.sheet_url
                : clip.has_source_frame
                ? clip.source_frame_url
                : null;

              return (
                <div
                  key={clip.id}
                  className="rounded-2xl bg-dark-surface border border-white/10 overflow-hidden flex flex-col justify-between hover:border-white/25 transition"
                >
                  <div>
                    {/* Thumbnail Header */}
                    <div className="relative h-40 bg-zinc-950 border-b border-white/10 overflow-hidden flex items-center justify-center">
                      {thumbUrl ? (
                        <img
                          src={thumbUrl}
                          alt={clip.title}
                          className="w-full h-full object-cover opacity-90"
                        />
                      ) : (
                        <Film className="w-10 h-10 text-zinc-700" />
                      )}
                      <div className="absolute top-2 left-2 flex gap-1.5">
                        <span
                          className={`px-2 py-0.5 rounded text-[10px] font-bold border uppercase flex items-center gap-1 ${
                            isDraft
                              ? 'bg-amber-500 text-black border-amber-400'
                              : 'bg-emerald-500/90 text-black border-emerald-400'
                          }`}
                        >
                          {isDraft ? <FileEdit className="w-3 h-3" /> : <CheckCircle2 className="w-3 h-3" />}
                          {clip.status}
                        </span>
                        <span className="px-2 py-0.5 rounded bg-black/80 text-[10px] font-mono text-zinc-200 border border-white/10">
                          {clip.layout_preset}
                        </span>
                      </div>
                      <span className="absolute bottom-2 right-2 px-2 py-0.5 rounded bg-black/80 text-[10px] font-mono text-white">
                        {clip.duration.toFixed(1)}s
                      </span>
                    </div>

                    <div className="p-3.5 space-y-2">
                      <div className="font-semibold text-sm text-white truncate" title={clip.title}>
                        {clip.title}
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-400">
                        <span className="font-mono">{clip.id}</span>
                        <span>•</span>
                        <span>{clip.words_count} words</span>
                        {clip.audio_qa && (
                          <span
                            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                              clip.audio_qa.status === 'PASS'
                                ? 'bg-emerald-500/15 text-emerald-300'
                                : 'bg-amber-500/15 text-amber-300'
                            }`}
                          >
                            <CheckCircle2 className="w-3 h-3" />
                            {clip.audio_qa.integrated_lufs?.toFixed(1)} LUFS
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="p-3 pt-0 flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onEditClip(clip.id)}
                      className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black font-bold text-xs transition"
                    >
                      <Scissors className="w-3.5 h-3.5" />
                      {isDraft ? 'Review & Export' : 'Edit Clip'}
                    </button>
                    {clip.has_mp4 && clip.video_url && (
                      <button
                        type="button"
                        onClick={() =>
                          setPreviewModal({
                            title: clip.title,
                            videoUrl: clip.video_url,
                          })
                        }
                        title="Watch rendered MP4"
                        className="p-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-zinc-200"
                      >
                        <Play className="w-4 h-4" />
                      </button>
                    )}
                    {clip.has_sheet && clip.sheet_url && (
                      <button
                        type="button"
                        onClick={() =>
                          setPreviewModal({
                            title: `${clip.title} (Review Sheet)`,
                            sheetUrl: clip.sheet_url,
                          })
                        }
                        title="View 5-panel review sheet"
                        className="p-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-zinc-200"
                      >
                        <ImageIcon className="w-4 h-4" />
                      </button>
                    )}
                    {clip.has_mp4 && clip.video_url && (
                      <button
                        type="button"
                        onClick={() => onSendToPublish(clip.id)}
                        title="Send to Publish Portal"
                        className="inline-flex items-center gap-1 px-2.5 py-2 rounded-xl bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-500/40 text-emerald-200 text-xs font-semibold transition"
                      >
                        <Send className="w-3.5 h-3.5" />
                        Send to Publish
                      </button>
                    )}
                    {clip.has_mp4 && clip.video_url && (
                      <a
                        href={clip.video_url}
                        download={`${clip.id}.mp4`}
                        title="Download MP4"
                        className="p-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-zinc-200"
                      >
                        <Download className="w-4 h-4" />
                      </a>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Lightweight Native MP4 / Sheet Preview Modal */}
      {previewModal && (
        <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-3xl rounded-2xl bg-[#111115] border border-white/15 overflow-hidden shadow-2xl">
            <div className="px-4 py-3 border-b border-white/10 flex items-center justify-between">
              <span className="text-sm font-semibold text-white truncate">{previewModal.title}</span>
              <button
                type="button"
                onClick={() => setPreviewModal(null)}
                className="p-1 rounded-lg hover:bg-white/10 text-zinc-400 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-4 flex justify-center bg-black">
              {previewModal.videoUrl ? (
                <video
                  src={previewModal.videoUrl}
                  controls
                  autoPlay
                  className="max-h-[72vh] rounded-xl border border-white/10"
                />
              ) : previewModal.sheetUrl ? (
                <img
                  src={previewModal.sheetUrl}
                  alt={previewModal.title}
                  className="max-h-[72vh] rounded-xl object-contain"
                />
              ) : (
                <div className="p-10 text-zinc-500 flex items-center gap-2">
                  <Loader2 className="w-4 h-4 animate-spin" />
                  Loading preview...
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
