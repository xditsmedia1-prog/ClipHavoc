import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  CheckSquare,
  ChevronDown,
  ChevronUp,
  Download,
  FileEdit,
  Film,
  HardDrive,
  Image as ImageIcon,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Scissors,
  Send,
  Sparkles,
  Terminal,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { bulkDeleteClips, getStorageSummary, purgeOrphanTemp, rateClip, getPreferenceSummary, resetPreferences, type PreferenceSummary } from '../api';
import { ClipSummary, JobRecord, StorageSummary } from '../types';
import CountUp from './CountUp';
import SpotlightCard from './SpotlightCard';

interface ClipsQueueViewProps {
  jobs: JobRecord[];
  clips: ClipSummary[];
  onCancelJob: (jobId: string) => void;
  onRetryJob: (jobId: string) => void;
  onEditClip: (clipId: string) => void;
  onSendToPublish: (clipId: string) => void;
  onClipsDeleted?: (deletedIds: string[]) => void;
  onStorageChanged?: () => void;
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
  onClipsDeleted,
  onStorageChanged,
  onRefresh,
}) => {
  const [expandedLogs, setExpandedLogs] = useState<Record<string, boolean>>({});
  const [statusFilter, setStatusFilter] = useState<'all' | 'draft' | 'exported'>('all');
  const [selectedClipIds, setSelectedClipIds] = useState<string[]>([]);
  const [storage, setStorage] = useState<StorageSummary | null>(null);
  const [purgingOrphans, setPurgingOrphans] = useState(false);
  const [deletingBulk, setDeletingBulk] = useState(false);
  const [confirmBulkOpen, setConfirmBulkOpen] = useState(false);
  const [storageToast, setStorageToast] = useState<string | null>(null);
  const [storageErr, setStorageErr] = useState<string | null>(null);
  const [previewModal, setPreviewModal] = useState<{
    clipId?: string;
    title: string;
    videoUrl?: string | null;
    sheetUrl?: string | null;
  } | null>(null);

  const loadStorage = useCallback(async () => {
    try {
      const s = await getStorageSummary();
      setStorage(s);
    } catch {
      // non-fatal
    }
  }, []);

  useEffect(() => {
    loadStorage();
  }, [loadStorage, clips.length]);

  // Prune selection if clip list shrinks
  useEffect(() => {
    const valid = new Set(clips.map((c) => c.id));
    setSelectedClipIds((prev) => prev.filter((id) => valid.has(id)));
  }, [clips]);

  const toggleLog = (id: string) => {
    setExpandedLogs((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const toggleSelect = (clipId: string) => {
    setSelectedClipIds((prev) =>
      prev.includes(clipId) ? prev.filter((id) => id !== clipId) : [...prev, clipId]
    );
  };

  const filteredClips = clips.filter((c) => {
    if (statusFilter === 'all') return true;
    return c.status === statusFilter;
  });

  const selectedClips = useMemo(
    () => clips.filter((c) => selectedClipIds.includes(c.id)),
    [clips, selectedClipIds]
  );

  const selectedApproxMb = useMemo(() => {
    return selectedClips.reduce(
      (acc, c) => acc + Number(c.disk_mb || 0) + Number(c.unreferenced_raw_mb || 0),
      0
    );
  }, [selectedClips]);

  const handlePurgeOrphans = async () => {
    setPurgingOrphans(true);
    setStorageErr(null);
    setStorageToast(null);
    try {
      const res = await purgeOrphanTemp();
      setStorageToast(
        `Cleaned ${res.deleted_items} orphan temp item(s) (${res.deleted_file_count} files, freed ${res.freed_mb.toFixed(
          1
        )} MB).`
      );
      await loadStorage();
      if (onStorageChanged) onStorageChanged();
      else onRefresh();
    } catch (err: any) {
      setStorageErr(err?.message || 'Failed purging orphan temp');
    } finally {
      setPurgingOrphans(false);
    }
  };

  const handleConfirmBulkDelete = async () => {
    if (selectedClipIds.length === 0) return;
    // Unmount active preview modal before file removal to avoid Windows file locks
    if (previewModal) {
      setPreviewModal(null);
      await new Promise((r) => setTimeout(r, 60));
    }
    setDeletingBulk(true);
    setStorageErr(null);
    setStorageToast(null);
    try {
      const res = await bulkDeleteClips(selectedClipIds, true);
      setConfirmBulkOpen(false);
      setSelectedClipIds([]);
      const msgParts = [
        `Deleted ${res.deleted_clips.length} clip(s) (${res.deleted_file_count} files, freed ${res.freed_mb.toFixed(
          1
        )} MB).`,
      ];
      if (res.skipped_active.length > 0) {
        msgParts.push(`Skipped active: ${res.skipped_active.join(', ')}.`);
      }
      setStorageToast(msgParts.join(' '));
      if (res.errors.length > 0) {
        setStorageErr(res.errors.join(' | '));
      }
      await loadStorage();
      if (onClipsDeleted) onClipsDeleted(res.deleted_clips);
      else if (onStorageChanged) onStorageChanged();
      else onRefresh();
    } catch (err: any) {
      setStorageErr(err?.message || 'Bulk delete failed');
    } finally {
      setDeletingBulk(false);
    }
  };

  const draftCount = clips.filter((c) => c.status === 'draft').length;
  const exportedCount = clips.filter((c) => c.status === 'exported').length;

  const AiTasteChip: React.FC = () => {
    const [pref, setPref] = React.useState<PreferenceSummary | null>(null);
    React.useEffect(() => {
      getPreferenceSummary().then((r) => setPref(r)).catch(() => {});
    }, [clips]);
    if (!pref) return null;
    const label = pref.fitted
      ? `AI Taste: Personalized (α=${pref.alpha.toFixed(2)})`
      : `AI Taste: ${pref.ratings_count}/${pref.min_required} ratings`;
    return (
      <div className="flex items-center gap-2 text-[11px] text-zinc-400">
        <span className="px-2 py-0.5 rounded-full bg-white/5 border border-white/10">
          {label}
        </span>
        {pref.fitted && (
          <button
            type="button"
            onClick={async () => {
              try {
                await resetPreferences();
                const r = await getPreferenceSummary();
                setPref(r);
              } catch {}
            }}
            className="text-amber-400/70 hover:text-amber-300 underline"
          >
            Reset
          </button>
        )}
      </div>
    );
  };

  return (
    <div className="h-full overflow-y-auto p-6 pb-24 space-y-6 relative">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">My Clips & Live Queue</h1>
          <p className="text-xs text-zinc-400 mt-1">
            Draft manifests and exported 1080×1920 shorts in <code className="text-zinc-300 font-mono-numbers">output/shorts/</code>.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={handlePurgeOrphans}
            disabled={purgingOrphans}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-amber-500/[0.12] hover:bg-amber-500/20 border border-amber-500/35 text-xs font-semibold text-amber-200 disabled:opacity-50 transition"
          >
            {purgingOrphans ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Sparkles className="w-3.5 h-3.5" />
            )}
            Clean Orphan Temp ({storage ? `${storage.orphan_mb.toFixed(1)} MB` : '...'})
          </button>
          <button
            type="button"
            onClick={() => {
              onRefresh();
              loadStorage();
            }}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.08] text-xs text-zinc-200 transition"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
        </div>
      </div>

      {/* AI Taste Preference Chip */}
      <AiTasteChip />

      {/* Storage Telemetry Cards */}
      {storage && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="p-3.5 rounded-2xl bg-[#111114] border border-white/[0.08] flex items-center justify-between">
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500">Shorts Output</div>
              <div className="text-base font-semibold font-mono-numbers text-white mt-0.5">
                <CountUp to={Number(storage.shorts_mb.toFixed(1))} decimals={1} duration={0.45} suffix=" MB" />
              </div>
            </div>
            <Film className="w-4 h-4 text-zinc-500" />
          </div>
          <div className="p-3.5 rounded-2xl bg-[#111114] border border-white/[0.08] flex items-center justify-between">
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500">Temp Workspace</div>
              <div className="text-base font-semibold font-mono-numbers text-zinc-200 mt-0.5">
                <CountUp to={Number(storage.tmp_mb.toFixed(1))} decimals={1} duration={0.45} suffix=" MB" />
              </div>
            </div>
            <Terminal className="w-4 h-4 text-zinc-500" />
          </div>
          <div className="p-3.5 rounded-2xl bg-[#111114] border border-white/[0.08] flex items-center justify-between">
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500">Orphan Reclaimable</div>
              <div className="text-base font-semibold font-mono-numbers text-amber-300 mt-0.5">
                <CountUp to={Number(storage.orphan_mb.toFixed(1))} decimals={1} duration={0.45} suffix=" MB" />
              </div>
            </div>
            <Sparkles className="w-4 h-4 text-amber-400/80" />
          </div>
          <div className="p-3.5 rounded-2xl bg-[#111114] border border-white/[0.08] flex items-center justify-between">
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
                {storage.workspace_drive || 'Disk'} Drive Free
              </div>
              <div className="text-base font-semibold font-mono-numbers text-emerald-300 mt-0.5">
                <CountUp
                  to={Number((storage.workspace_free_gb ?? storage.f_free_gb ?? 0).toFixed(1))}
                  decimals={1}
                  duration={0.45}
                  suffix=" GB"
                />
              </div>
            </div>
            <HardDrive className="w-4 h-4 text-emerald-400/80" />
          </div>
        </div>
      )}

      {storageToast && (
        <div className="p-3 rounded-xl bg-emerald-500/15 border border-emerald-500/40 text-xs text-emerald-200 flex items-center justify-between gap-2">
          <span className="flex items-center gap-2">
            <HardDrive className="w-4 h-4 shrink-0" />
            {storageToast}
          </span>
          <button type="button" onClick={() => setStorageToast(null)} className="text-emerald-300 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
      {storageErr && (
        <div className="p-3 rounded-xl bg-red-500/15 border border-red-500/40 text-xs text-red-200 flex items-center justify-between gap-2">
          <span>{storageErr}</span>
          <button type="button" onClick={() => setStorageErr(null)} className="text-red-300 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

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
                  className="p-4 rounded-2xl bg-[#111114] border border-white/[0.08] space-y-3"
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
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
              Clips ({filteredClips.length})
            </span>
            <button
              type="button"
              onClick={() => setSelectedClipIds(filteredClips.map((c) => c.id))}
              disabled={filteredClips.length === 0}
              className="px-2 py-0.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-[11px] text-zinc-300 disabled:opacity-40"
            >
              Select All
            </button>
            <button
              type="button"
              onClick={() =>
                setSelectedClipIds(clips.filter((c) => c.status === 'draft').map((c) => c.id))
              }
              disabled={draftCount === 0}
              className="px-2 py-0.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-[11px] text-zinc-300 disabled:opacity-40"
            >
              Select Drafts
            </button>
            {selectedClipIds.length > 0 && (
              <button
                type="button"
                onClick={() => setSelectedClipIds([])}
                className="px-2 py-0.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-[11px] text-zinc-400"
              >
                Clear ({selectedClipIds.length})
              </button>
            )}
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
              const isSelected = selectedClipIds.includes(clip.id);
              // Zero-404 guard: show review sheet if has_sheet, else source preview frame if has_source_frame
              const thumbUrl = clip.has_sheet && clip.sheet_url
                ? clip.sheet_url
                : clip.has_source_frame
                ? clip.source_frame_url
                : null;

              return (
                <SpotlightCard
                  key={clip.id}
                  intensity={0.06}
                  borderGlow={0.42}
                  spotlightColor={isSelected ? 'rgba(245, 158, 11, 0.85)' : 'rgba(255, 255, 255, 0.4)'}
                  className={`p-0 flex flex-col justify-between group transition ${
                    isSelected ? 'outline outline-2 outline-amber-500/80 border border-amber-400/70' : ''
                  }`}
                >
                  <div>
                    {/* Thumbnail Header */}
                    <div className="relative h-40 bg-zinc-950 border-b border-white/[0.08] overflow-hidden flex items-center justify-center">
                      {thumbUrl ? (
                        <img
                          src={thumbUrl}
                          alt={clip.title}
                          className="w-full h-full object-cover opacity-90 transition-transform duration-300 group-hover:scale-[1.02]"
                        />
                      ) : (
                        <Film className="w-10 h-10 text-zinc-700" />
                      )}
                      <div className="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-black/80 to-transparent" />
                      <div className="absolute top-2.5 left-2.5 flex items-center gap-1.5">
                        <label
                          className={`inline-flex items-center justify-center w-6 h-6 rounded-md border cursor-pointer transition ${
                            isSelected
                              ? 'bg-amber-500 border-amber-400 text-black'
                              : 'bg-black/75 backdrop-blur-sm border-white/25 text-transparent hover:border-amber-400'
                          }`}
                          title="Select clip for bulk action"
                        >
                          <input
                            type="checkbox"
                            checked={isSelected}
                            onChange={() => toggleSelect(clip.id)}
                            className="sr-only"
                          />
                          <CheckCircle2 className="w-3.5 h-3.5" />
                        </label>
                        <span
                          className={`px-2 py-0.5 rounded-md text-[10px] font-bold border uppercase flex items-center gap-1 ${
                            isDraft
                              ? 'bg-amber-500 text-black border-amber-400'
                              : 'bg-emerald-500/90 text-black border-emerald-400'
                          }`}
                        >
                          {isDraft ? <FileEdit className="w-3 h-3" /> : <CheckCircle2 className="w-3 h-3" />}
                          {clip.status}
                        </span>
                        <span className="px-2 py-0.5 rounded-md bg-black/75 backdrop-blur-sm text-[10px] font-mono-numbers text-zinc-200 border border-white/10">
                          {clip.layout_preset}
                        </span>
                        <span
                          title={`Caption route: ${clip.caption_route || 'english'} (${clip.detected_language || 'en'})`}
                          className="px-2 py-0.5 rounded-md bg-black/75 backdrop-blur-sm text-[10px] font-mono-numbers uppercase text-amber-200/90 border border-amber-500/30"
                        >
                          {clip.caption_route === 'hinglish'
                            ? 'AUTO · HINGLISH'
                            : clip.caption_route === 'native'
                            ? `AUTO · ${(clip.detected_language || 'NATIVE').toUpperCase()}`
                            : 'AUTO · EN'}
                        </span>
                      </div>
                      <div className="absolute top-2.5 right-2.5">
                        <span className="px-2 py-0.5 rounded-md bg-black/80 backdrop-blur-sm text-[10px] font-mono-numbers text-sky-300 border border-sky-500/30">
                          {(clip.disk_mb ?? 0).toFixed(1)} MB
                        </span>
                      </div>
                      <span className="absolute bottom-2.5 right-2.5 px-2 py-0.5 rounded-md bg-black/80 backdrop-blur-sm text-[10px] font-mono-numbers text-white border border-white/10">
                        {clip.duration.toFixed(1)}s
                      </span>
                    </div>

                    <div className="p-3.5 space-y-2">
                      <div className="font-semibold text-sm text-white truncate" title={clip.title}>
                        {clip.title}
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-400">
                        <span className="font-mono-numbers">{clip.id}</span>
                        <span>•</span>
                        <span>{clip.words_count} words</span>
                        {typeof clip.viral_score === 'number' && (
                          <>
                            <span>•</span>
                            <span
                              className="inline-flex items-center px-1.5 py-0.5 rounded-md font-bold text-[10px]"
                              style={{
                                background: clip.viral_score >= 70 ? '#22c55e22' : clip.viral_score >= 40 ? '#f59e0b22' : '#71717a22',
                                color: clip.viral_score >= 70 ? '#4ade80' : clip.viral_score >= 40 ? '#fbbf24' : '#a1a1aa',
                              }}
                              title={
                                clip.score_breakdown
                                  ? `Hook: ${clip.score_breakdown.hook} | Engagement: ${clip.score_breakdown.engagement} | Value: ${clip.score_breakdown.value} | Shareability: ${clip.score_breakdown.shareability}`
                                  : `Viral Score: ${clip.viral_score}`
                              }
                            >
                              🔥 {clip.viral_score}
                            </span>
                          </>
                        )}
                        {clip.audio_qa && (
                          <span
                            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10px] font-semibold ${
                              clip.audio_qa.status === 'PASS'
                                ? 'bg-emerald-500/[0.12] text-emerald-300 border border-emerald-500/25'
                                : 'bg-amber-500/[0.12] text-amber-300 border border-amber-500/25'
                            }`}
                          >
                            <CheckCircle2 className="w-3 h-3" />
                            {clip.audio_qa.integrated_lufs?.toFixed(1)} LUFS
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Star Rating */}
                  <div className="px-3.5 pb-1 flex items-center gap-0.5">
                    {[1, 2, 3, 4, 5].map((star) => (
                      <button
                        key={star}
                        type="button"
                        onClick={async (e) => {
                          e.stopPropagation();
                          try { await rateClip(clip.id, star); } catch {}
                        }}
                        className="text-zinc-600 hover:text-amber-400 transition text-sm leading-none"
                        title={`Rate ${star}/5`}
                      >
                        {(clip.user_rating ?? 0) >= star ? '★' : '☆'}
                      </button>
                    ))}
                  </div>

                  <div className="p-3.5 pt-0 flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onEditClip(clip.id)}
                      className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black font-semibold text-xs transition"
                    >
                      <Scissors className="w-3.5 h-3.5" />
                      {isDraft ? 'Review & Export' : 'Edit Clip'}
                    </button>
                    {clip.has_mp4 && clip.video_url && (
                      <button
                        type="button"
                        onClick={() =>
                          setPreviewModal({
                            clipId: clip.id,
                            title: clip.title,
                            videoUrl: clip.video_url,
                          })
                        }
                        title="Watch rendered MP4"
                        className="p-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.09] text-zinc-200 transition"
                      >
                        <Play className="w-4 h-4" />
                      </button>
                    )}
                    {clip.has_sheet && clip.sheet_url && (
                      <button
                        type="button"
                        onClick={() =>
                          setPreviewModal({
                            clipId: clip.id,
                            title: `${clip.title} (Review Sheet)`,
                            sheetUrl: clip.sheet_url,
                          })
                        }
                        title="View 5-panel review sheet"
                        className="p-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.09] text-zinc-200 transition"
                      >
                        <ImageIcon className="w-4 h-4" />
                      </button>
                    )}
                    {clip.has_mp4 && clip.video_url && (
                      <button
                        type="button"
                        onClick={() => onSendToPublish(clip.id)}
                        title="Send to Publish Portal"
                        className="inline-flex items-center gap-1 px-2.5 py-2 rounded-xl bg-emerald-500/[0.12] hover:bg-emerald-500/20 border border-emerald-500/35 text-emerald-200 text-xs font-semibold transition"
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
                        className="p-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.09] text-zinc-200 transition"
                      >
                        <Download className="w-4 h-4" />
                      </a>
                    )}
                  </div>
                </SpotlightCard>
              );
            })}
          </div>
        )}
      </section>

      {/* Sticky Multi-Select Bulk Action Bar */}
      {selectedClipIds.length > 0 && (
        <div className="sticky bottom-3 z-30 mx-auto max-w-3xl p-3.5 rounded-2xl bg-[#131319]/95 backdrop-blur-md border border-amber-500/50 shadow-2xl flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 text-xs">
            <CheckSquare className="w-4 h-4 text-amber-400" />
            <span className="font-bold text-white">
              {selectedClipIds.length} clip{selectedClipIds.length > 1 ? 's' : ''} selected
            </span>
            <span className="text-zinc-400 font-mono">· ~{selectedApproxMb.toFixed(1)} MB</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setSelectedClipIds([])}
              className="px-3 py-1.5 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-zinc-300"
            >
              Cancel Selection
            </button>
            <button
              type="button"
              onClick={() => setConfirmBulkOpen(true)}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl bg-red-500 hover:bg-red-400 text-white font-bold text-xs shadow-lg shadow-red-500/20"
            >
              <Trash2 className="w-3.5 h-3.5" />
              Delete Selected (All Files & Temp)
            </button>
          </div>
        </div>
      )}

      {/* Bulk Delete Confirmation Modal */}
      {confirmBulkOpen && (
        <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-lg rounded-2xl bg-[#111115] border border-red-500/40 p-5 space-y-4 shadow-2xl">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-bold text-red-200">
                <Trash2 className="w-4 h-4 text-red-400" />
                <span>Permanently Delete {selectedClipIds.length} Selected Clip(s)?</span>
              </div>
              <button
                type="button"
                onClick={() => setConfirmBulkOpen(false)}
                className="p-1 rounded-lg hover:bg-white/10 text-zinc-400 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="text-xs text-zinc-300 space-y-2">
              <p>
                Estimated reclaimable space: <strong className="text-amber-300">~{selectedApproxMb.toFixed(1)} MB</strong>.
              </p>
              <p className="text-zinc-400">
                For each selected clip, this deletes final MP4s, `.manifest.json`, `_metadata.json`, `_sheet.jpg`, cached `output/tmp/` frames & slices, `remotion/public/job/` files, and any raw VOD / uploaded video no longer referenced by other clips. Currently active jobs are automatically skipped.
              </p>
              <div className="max-h-32 overflow-y-auto p-2.5 rounded-xl bg-black/60 border border-white/10 font-mono text-[11px] text-zinc-300 space-y-0.5">
                {selectedClips.map((c) => (
                  <div key={c.id} className="flex justify-between">
                    <span className="truncate">{c.id}</span>
                    <span className="text-zinc-400 ml-2">{(c.disk_mb ?? 0).toFixed(1)} MB</span>
                  </div>
                ))}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setConfirmBulkOpen(false)}
                disabled={deletingBulk}
                className="px-3.5 py-2 rounded-xl bg-white/5 hover:bg-white/10 text-xs text-zinc-300"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleConfirmBulkDelete}
                disabled={deletingBulk}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-red-500 hover:bg-red-400 text-white font-bold text-xs disabled:opacity-50"
              >
                {deletingBulk && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                Delete All Files & Temp
              </button>
            </div>
          </div>
        </div>
      )}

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
