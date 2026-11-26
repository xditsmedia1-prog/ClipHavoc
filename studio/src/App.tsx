import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  cancelJob,
  createJob,
  getHealth,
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
import { SettingsModal } from './components/SettingsModal';
import { SidebarNav } from './components/SidebarNav';
import { TopHealthStrip } from './components/TopHealthStrip';
import {
  ClipSummary,
  CreateJobPayload,
  CreatorProfile,
  HealthSnapshot,
  JobRecord,
  StudioSettingsResponse,
  StudioView,
} from './types';

export const App: React.FC = () => {
  const [activeView, setActiveView] = useState<StudioView>('create');
  const [health, setHealth] = useState<HealthSnapshot | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);

  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [clips, setClips] = useState<ClipSummary[]>([]);
  const [creators, setCreators] = useState<Record<string, CreatorProfile>>({});
  const [settings, setSettings] = useState<StudioSettingsResponse | null>(null);

  const [selectedClipId, setSelectedClipId] = useState<string>('');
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
      const [jobsRes, clipsRes, creatorsRes, settingsRes] = await Promise.all([
        listJobs(50),
        listClips(),
        listCreators(),
        getSettings(),
      ]);
      setJobs(jobsRes.jobs || []);
      setClips(clipsRes);
      setCreators(creatorsRes);
      setSettings(settingsRes);
      if (!selectedClipId && clipsRes.length > 0) {
        setSelectedClipId(clipsRes[0].id);
      }
    } catch (err) {
      console.error('Failed loading studio state:', err);
    }
  }, [selectedClipId]);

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
            listClips().then(setClips).catch(() => {});
          }
        },
        () => {
          delete sseMapRef.current[jobId];
        }
      );
      sseMapRef.current[jobId] = close;
    },
    []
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

  const handleOpenClipEditor = (clipId: string) => {
    setSelectedClipId(clipId);
    setActiveView('editor');
  };

  const handleReexportQueued = (job: JobRecord) => {
    setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)]);
    attachJobSSE(job.id);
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
          onOpenSettings={() => setIsSettingsOpen(true)}
        />

        <main className="flex-1 min-w-0 min-h-0 overflow-hidden bg-[#09090B]">
          {activeView === 'create' && (
            <CreateClipsView
              creators={creators}
              settings={settings}
              showSafeZones={showSafeZones}
              onToggleSafeZones={() => setShowSafeZones((s) => !s)}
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
              onRefresh={refreshData}
            />
          )}

          {activeView === 'editor' && (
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
            />
          )}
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
