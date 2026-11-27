import React, { useCallback, useEffect, useRef, useState } from 'react';
import { motion } from 'framer-motion';
import {
  cancelJob,
  createJob,
  getHealth,
  getPublishQueue,
  getSettings,
  listClips,
  listCreators,
  listJobs,
  retryJob,
  subscribeJobEvents,
} from './api';
import { ClipEditorView } from './components/ClipEditorView';
import { ClipsQueueView } from './components/ClipsQueueView';
import { CreateClipsView } from './components/CreateClipsView';
import { LiveStreamsView } from './components/LiveStreamsView';
import { PublishPortalView } from './components/PublishPortalView';
import { SettingsModal } from './components/SettingsModal';
import { SidebarNav } from './components/SidebarNav';
import { TopHealthStrip } from './components/TopHealthStrip';
import {
  ClipSummary,
  CreateJobPayload,
  CreatorProfile,
  HealthSnapshot,
  JobRecord,
  LiveStreamItem,
  StudioSettingsResponse,
  StudioView,
} from './types';

interface ErrorBoundaryProps {
  resetKey: string;
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  errorMessage: string;
}

class ViewErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, errorMessage: '' };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, errorMessage: error?.message || 'Unexpected view error' };
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, errorMessage: '' });
    }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    console.error('Studio view boundary caught error:', error, info);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="h-full w-full flex items-center justify-center p-6">
          <div className="max-w-md w-full rounded-2xl bg-[#111114] border border-red-500/35 p-6 text-center space-y-3 shadow-2xl">
            <div className="text-sm font-bold text-red-300">This panel hit a rendering error</div>
            <p className="text-xs text-zinc-400 break-words">{this.state.errorMessage}</p>
            <button
              type="button"
              onClick={() => this.setState({ hasError: false, errorMessage: '' })}
              className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black text-xs font-bold transition"
            >
              Reload View
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

export const App: React.FC = () => {
  const [activeView, setActiveView] = useState<StudioView>('create');
  const [health, setHealth] = useState<HealthSnapshot | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);

  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [clips, setClips] = useState<ClipSummary[]>([]);
  const [creators, setCreators] = useState<Record<string, CreatorProfile>>({});
  const [settings, setSettings] = useState<StudioSettingsResponse | null>(null);
  const [liveCount, setLiveCount] = useState<number>(0);
  const [scheduledPublishCount, setScheduledPublishCount] = useState<number>(0);
  const [publishClipId, setPublishClipId] = useState<string>('');

  const [selectedClipId, setSelectedClipId] = useState<string>('');
  const selectedClipIdRef = useRef<string>('');
  selectedClipIdRef.current = selectedClipId;
  const [prefillInput, setPrefillInput] = useState<{
    url: string;
    streamer?: string;
    gameTag?: string;
    ts: number;
  } | null>(null);
  const [showSafeZones, setShowSafeZones] = useState<boolean>(false);
  const [isSettingsOpen, setIsSettingsOpen] = useState<boolean>(false);

  const sseMapRef = useRef<Record<string, () => void>>({});

  const refreshHealth = useCallback(async (force = false) => {
    setHealthLoading(true);
    try {
      const h = await getHealth(force);
      setHealth(h);
    } catch (err) {
      console.error('Health check failed:', err);
    } finally {
      setHealthLoading(false);
    }
  }, []);

  const refreshData = useCallback(async () => {
    try {
      const [jobsRes, clipsRes, creatorsRes, settingsRes, pubRes] = await Promise.all([
        listJobs(50),
        listClips(),
        listCreators(),
        getSettings(),
        getPublishQueue(50).catch(() => ({ scheduled_count: 0 })),
      ]);
      setJobs(jobsRes.jobs || []);
      setClips(clipsRes);
      setCreators(creatorsRes);
      setSettings(settingsRes);
      setScheduledPublishCount(pubRes.scheduled_count || 0);
      const curSel = selectedClipIdRef.current;
      if (clipsRes.length > 0 && (!curSel || !clipsRes.some((c) => c.id === curSel))) {
        setSelectedClipId(clipsRes[0].id);
      } else if (clipsRes.length === 0 && curSel) {
        setSelectedClipId('');
      }
    } catch (err) {
      console.error('Failed loading studio state:', err);
    }
  }, []);

  const attachJobSSE = useCallback(
    (jobId: string) => {
      if (sseMapRef.current[jobId]) return;
      const close = subscribeJobEvents(
        jobId,
        (updatedJob) => {
          setJobs((prev) => {
            const exists = prev.some((j) => j.id === updatedJob.id);
            if (!exists) return [updatedJob, ...prev];
            return prev.map((j) => (j.id === updatedJob.id ? updatedJob : j));
          });
          if (updatedJob.done) {
            delete sseMapRef.current[jobId];
            Promise.all([
              listClips().catch(() => null),
              getPublishQueue(50).catch(() => null),
            ]).then(([nextClips, pubRes]) => {
              if (nextClips) {
                setClips(nextClips);
                const newCid = updatedJob.result?.clip_ids?.[0] || updatedJob.clip_id;
                if (newCid && nextClips.some((c) => c.id === newCid)) {
                  setSelectedClipId(newCid);
                }
              }
              if (pubRes) {
                setScheduledPublishCount(pubRes.scheduled_count || 0);
              }
            });
            refreshHealth(false);
          }
        },
        () => {
          delete sseMapRef.current[jobId];
        }
      );
      sseMapRef.current[jobId] = close;
    },
    [refreshHealth]
  );

  useEffect(() => {
    refreshHealth(false);
    refreshData();

    return () => {
      Object.values(sseMapRef.current).forEach((fn) => fn());
      sseMapRef.current = {};
    };
  }, []);

  // Automatically subscribe to SSE for any active queued/running job
  useEffect(() => {
    jobs.forEach((j) => {
      if (j.status === 'queued' || j.status === 'running') {
        attachJobSSE(j.id);
      }
    });
  }, [jobs, attachJobSSE]);

  const handleSubmitJob = async (payload: CreateJobPayload) => {
    const res = await createJob(payload);
    setJobs((prev) => [res.job, ...prev.filter((j) => j.id !== res.job.id)]);
    attachJobSSE(res.job_id);
    setActiveView('queue');
  };

  const handleCancelJob = async (jobId: string) => {
    try {
      const res = await cancelJob(jobId);
      setJobs((prev) => prev.map((j) => (j.id === jobId ? res.job : j)));
    } catch (err) {
      console.error('Cancel failed:', err);
    }
  };

  const handleRetryJob = async (jobId: string) => {
    try {
      const res = await retryJob(jobId);
      setJobs((prev) => prev.map((j) => (j.id === jobId ? res.job : j)));
      attachJobSSE(jobId);
    } catch (err) {
      console.error('Retry failed:', err);
    }
  };

  const handleOpenClipEditor = async (clipId: string) => {
    if (clipId && !clips.some((c) => c.id === clipId)) {
      try {
        const fresh = await listClips();
        setClips(fresh);
      } catch {
        // non-fatal
      }
    }
    setSelectedClipId(clipId);
    setActiveView('editor');
  };

  const handleReexportQueued = (job: JobRecord) => {
    setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
    attachJobSSE(job.id);
  };

  const handleSendStreamToCreate = (stream: LiveStreamItem) => {
    setPrefillInput({
      url: stream.url,
      streamer: stream.channel,
      gameTag: stream.game_tag,
      ts: Date.now(),
    });
    setActiveView('create');
  };

  const handleSendToPublish = (clipId: string) => {
    const target = clips.find((c) => c.id === clipId);
    if (!target || !target.has_mp4) {
      return;
    }
    setPublishClipId(clipId);
    setActiveView('publish');
  };

  const handleClipsDeleted = (deletedIds: string[]) => {
    if (!deletedIds || deletedIds.length === 0) {
      refreshHealth(true);
      refreshData();
      return;
    }
    const delSet = new Set(deletedIds);
    setClips((prev) => {
      const next = prev.filter((c) => !delSet.has(c.id));
      setSelectedClipId((cur) => (cur && delSet.has(cur) ? next[0]?.id || '' : cur));
      return next;
    });
    if (publishClipId && delSet.has(publishClipId)) {
      setPublishClipId('');
    }
    refreshHealth(true);
    refreshData();
  };

  const activeJobs = jobs.filter((j) => j.status === 'queued' || j.status === 'running');
  const runningJob = activeJobs.find((j) => j.status === 'running');
  const selectedClip = clips.find((c) => c.id === selectedClipId);

  return (
    <div className="h-screen w-screen flex flex-col bg-[#09090B] text-zinc-100 overflow-hidden">
      <TopHealthStrip
        health={health}
        loading={healthLoading}
        onRefresh={() => refreshHealth(true)}
      />

      <div className="flex-1 flex min-h-0 overflow-hidden">
        <SidebarNav
          activeView={activeView}
          onSelectView={setActiveView}
          activeJobCount={activeJobs.length}
          runningJobStage={runningJob ? `${runningJob.mode}: ${runningJob.stage}` : undefined}
          activeClipTitle={selectedClip?.title}
          liveStreamCount={liveCount}
          scheduledPublishCount={scheduledPublishCount}
          onOpenSettings={() => setIsSettingsOpen(true)}
        />

        <main className="flex-1 min-w-0 min-h-0 overflow-hidden studio-canvas-bg">
          <ViewErrorBoundary resetKey={activeView}>
          {activeView === 'editor' ? (
            <ClipEditorView
              clips={clips}
              selectedClipId={selectedClipId}
              creators={creators}
              activeJobs={activeJobs}
              showSafeZones={showSafeZones}
              onToggleSafeZones={() => setShowSafeZones((s) => !s)}
              onSelectClip={setSelectedClipId}
              onReexportQueued={handleReexportQueued}
              onCreatorsUpdated={() => listCreators().then(setCreators).catch(() => {})}
              onSendToPublish={handleSendToPublish}
              onClipDeleted={(deletedId) => handleClipsDeleted([deletedId])}
            />
          ) : (
            <motion.div
              key={activeView}
              initial={{ opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.14, ease: 'easeOut' }}
              className="h-full w-full"
            >
              {activeView === 'create' && (
                <CreateClipsView
                  creators={creators}
                  settings={settings}
                  showSafeZones={showSafeZones}
                  onToggleSafeZones={() => setShowSafeZones((s) => !s)}
                  prefillInput={prefillInput}
                  onPrefillConsumed={() => setPrefillInput(null)}
                  onSubmitJob={handleSubmitJob}
                />
              )}

              {activeView === 'queue' && (
                <ClipsQueueView
                  jobs={jobs}
                  clips={clips}
                  onCancelJob={handleCancelJob}
                  onRetryJob={handleRetryJob}
                  onEditClip={handleOpenClipEditor}
                  onSendToPublish={handleSendToPublish}
                  onClipsDeleted={handleClipsDeleted}
                  onStorageChanged={() => {
                    refreshHealth(true);
                    refreshData();
                  }}
                  onRefresh={refreshData}
                />
              )}

              {activeView === 'live' && (
                <LiveStreamsView
                  onSendToCreateClips={handleSendStreamToCreate}
                  onLiveCountChange={setLiveCount}
                  onWatcherQueued={refreshData}
                />
              )}

              {activeView === 'publish' && (
                <PublishPortalView
                  clips={clips}
                  initialClipId={publishClipId}
                  onScheduledCountChange={setScheduledPublishCount}
                />
              )}
            </motion.div>
          )}
          </ViewErrorBoundary>
        </main>
      </div>

      <SettingsModal
        isOpen={isSettingsOpen}
        onClose={() => setIsSettingsOpen(false)}
        onSaved={(updated) => {
          setSettings(updated);
          refreshHealth(true);
        }}
      />
    </div>
  );
};

export default App;
