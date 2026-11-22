import React, { useState, useEffect, useRef } from 'react';
import { PlayerRef } from '@remotion/player';
import {
  ProjectSummary,
  PresetItem,
  JobEvent,
  ClipManifest,
  AudioQA,
  Word,
} from './types';
import {
  fetchProjects,
  fetchProject,
  updateProject,
  undoProject,
  redoProject,
  fetchPresets,
  sendStylePrompt,
  startJob,
  subscribeJob,
} from './api';
import { TopCommandBar } from './components/TopCommandBar';
import { LeftDock } from './components/LeftDock';
import { CenterStage } from './components/CenterStage';
import { RightDock } from './components/RightDock';
import { BottomTimeline } from './components/BottomTimeline';
import { ReviewSheetModal } from './components/ReviewSheetModal';
import { NewClipModal } from './components/NewClipModal';

export const App: React.FC = () => {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [currentProjectId, setCurrentProjectId] = useState<string>('');
  const [manifest, setManifest] = useState<ClipManifest | null>(null);
  const [presets, setPresets] = useState<PresetItem[]>([]);
  const [audioQA, setAudioQA] = useState<AudioQA | null>(null);
  const [sheetUrl, setSheetUrl] = useState<string | null>(null);
  const [hasSheet, setHasSheet] = useState<boolean>(false);
  const [canUndo, setCanUndo] = useState<boolean>(false);
  const [canRedo, setCanRedo] = useState<boolean>(false);

  // Center Player & Timeline sync
  const playerRef = useRef<PlayerRef>(null);
  const [currentFrame, setCurrentFrame] = useState<number>(0);
  const [showSafeZones, setShowSafeZones] = useState<boolean>(true);

  // Active Job & Telemetry Logs
  const [activeJob, setActiveJob] = useState<JobEvent | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [isExporting, setIsExporting] = useState<boolean>(false);
  const [isRegeneratingSheet, setIsRegeneratingSheet] = useState<boolean>(false);
  const [isStartingNewClip, setIsStartingNewClip] = useState<boolean>(false);

  // Modals
  const [isReviewSheetOpen, setIsReviewSheetOpen] = useState<boolean>(false);
  const [isNewClipOpen, setIsNewClipOpen] = useState<boolean>(false);

  // 1. Initial Load: Projects and Presets
  useEffect(() => {
    async function init() {
      try {
        const [projList, presetList] = await Promise.all([
          fetchProjects(),
          fetchPresets(),
        ]);
        setProjects(projList);
        setPresets(presetList);

        if (projList.length > 0) {
          // Default to jynxzi_reel1_narrator or the first project
          const defaultProj =
            projList.find((p) => p.id === 'jynxzi_reel1_narrator') || projList[0];
          loadProjectData(defaultProj.id);
        }
      } catch (err) {
        console.error('Failed to initialize studio:', err);
      }
    }
    init();
  }, []);

  // 2. Load Single Project Data
  const loadProjectData = async (projectId: string) => {
    try {
      const data = await fetchProject(projectId);
      setCurrentProjectId(projectId);
      setManifest(data.manifest);
      setAudioQA(data.metadata?.audio_qa || null);
      setSheetUrl(data.sheet_url);
      setHasSheet(data.has_sheet);
      setCanUndo(data.can_undo);
      setCanRedo(data.can_redo);
      setCurrentFrame(0);
      if (playerRef.current) {
        playerRef.current.seekTo(0);
      }
    } catch (err) {
      console.error('Failed to load project:', err);
    }
  };

  // 3. Keyboard Shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Don't intercept when user is typing inside input or textarea
      const target = e.target as HTMLElement;
      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT') {
        return;
      }

      if (e.code === 'Space') {
        e.preventDefault();
        if (playerRef.current) {
          if (playerRef.current.isPlaying()) {
            playerRef.current.pause();
          } else {
            playerRef.current.play();
          }
        }
      } else if (e.code === 'ArrowLeft') {
        e.preventDefault();
        if (playerRef.current) {
          const step = e.shiftKey ? 10 : 1;
          const targetF = Math.max(0, currentFrame - step);
          playerRef.current.seekTo(targetF);
          setCurrentFrame(targetF);
        }
      } else if (e.code === 'ArrowRight') {
        e.preventDefault();
        if (playerRef.current) {
          const totalFrames = Math.round((manifest?.durationSec || 30) * (manifest?.fps || 60));
          const step = e.shiftKey ? 10 : 1;
          const targetF = Math.min(totalFrames - 1, currentFrame + step);
          playerRef.current.seekTo(targetF);
          setCurrentFrame(targetF);
        }
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        handleUndo();
      } else if ((e.ctrlKey || e.metaKey) && (e.shiftKey && e.key.toLowerCase() === 'z' || e.key.toLowerCase() === 'y')) {
        e.preventDefault();
        handleRedo();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [currentFrame, manifest]);

  // 4. Update manifest helper (with backend persistence)
  const applyManifestUpdate = async (updated: ClipManifest, overrides?: Record<string, any>) => {
    setManifest(updated);
    if (!currentProjectId) return;
    try {
      const res = await updateProject(currentProjectId, updated, overrides);
      setCanUndo(res.can_undo);
      setCanRedo(res.can_redo);
    } catch (err) {
      console.error('Failed to sync manifest update:', err);
    }
  };

  // 5. Preset Selection
  const handleSelectPreset = (presetId: string) => {
    if (!manifest) return;
    const found = presets.find((p) => p.id === presetId);
    if (!found) return;

    const updated: ClipManifest = {
      ...manifest,
      styleConfig: found.config,
    };
    applyManifestUpdate(updated);
  };

  // 6. Framing Layout Selection
  const handleSelectLayout = (layoutName: string) => {
    if (!manifest) return;
    const updated: ClipManifest = {
      ...manifest,
      layoutRanges: [
        {
          start: 0,
          end: manifest.durationSec || 30,
          layout: layoutName as any,
          content: [0, 1],
        },
      ],
      styleConfig: manifest.styleConfig
        ? {
            ...manifest.styleConfig,
            layout: {
              ...(manifest.styleConfig.layout || {
                splitRatio: '50/50',
                seamColor: '#FFFFFF',
                seamGlow: '0 0 16px rgba(255, 255, 255, 0.95)',
                seamThickness: 4,
                captionY: 960,
                narratorTagY: 780,
                narratorTagColor: '#00F0FF',
              }),
              name: layoutName,
            },
          }
        : undefined,
    };
    applyManifestUpdate(updated);
  };

  // 7. Style Overrides (Sliders & Swatches)
  const handleUpdateStyleOverride = (key: string, value: any) => {
    if (!manifest) return;
    applyManifestUpdate(manifest, { [key]: value });
  };

  // 8. Hook Banner Text Change
  const handleChangeHookBanner = (text: string) => {
    if (!manifest) return;
    const dur = manifest.durationSec || 30;
    const updated: ClipManifest = {
      ...manifest,
      narratorTags: [
        {
          text: text.toUpperCase(),
          start: 0.5,
          end: Math.min(3.0, dur),
        },
      ],
    };
    applyManifestUpdate(updated);
  };

  // 9. Caption Word Edit (Inline Popover)
  const handleUpdateWord = (index: number, updatedWord: Word) => {
    if (!manifest || !manifest.words) return;
    const newWords = [...manifest.words];
    newWords[index] = updatedWord;
    const updatedManifest: ClipManifest = {
      ...manifest,
      words: newWords,
    };
    applyManifestUpdate(updatedManifest);
  };

  // 10. Undo & Redo Handlers
  const handleUndo = async () => {
    if (!currentProjectId || !canUndo) return;
    try {
      const res = await undoProject(currentProjectId);
      setManifest(res.manifest);
      setCanUndo(res.can_undo);
      setCanRedo(res.can_redo);
    } catch (err) {
      console.error(err);
    }
  };

  const handleRedo = async () => {
    if (!currentProjectId || !canRedo) return;
    try {
      const res = await redoProject(currentProjectId);
      setManifest(res.manifest);
      setCanUndo(res.can_undo);
      setCanRedo(res.can_redo);
    } catch (err) {
      console.error(err);
    }
  };

  // 11. AI Style Director Prompt
  const handleSendStylePrompt = async (prompt: string): Promise<Record<string, any>> => {
    if (!currentProjectId) return {};
    const res = await sendStylePrompt(currentProjectId, prompt, manifest?.styleConfig?.name);
    if (res.applied_preset && manifest) {
      const updated: ClipManifest = {
        ...manifest,
        styleConfig: res.applied_preset,
      };
      applyManifestUpdate(updated);
    }
    return res.diff;
  };

  // 12. Run Export Job (Full Render + -14 LUFS Mastering)
  const handleExport = async () => {
    if (!currentProjectId || isExporting) return;
    setIsExporting(true);
    setLogs([]);
    try {
      const jobId = await startJob({ action: 'export', project_id: currentProjectId });
      subscribeJob(
        jobId,
        (event) => {
          setActiveJob(event);
          if (event.log) {
            setLogs((prev) => [...prev, `[${event.stage.toUpperCase()}] ${event.log}`]);
          }
          if (event.qa_result) {
            setAudioQA(event.qa_result);
          }
          if (event.done) {
            setIsExporting(false);
            fetchProjects().then(setProjects);
          }
        },
        (err) => {
          console.error(err);
          setIsExporting(false);
        }
      );
    } catch (err) {
      console.error(err);
      setIsExporting(false);
    }
  };

  // 13. Run Review Sheet Job (--stills)
  const handleRegenerateSheet = async () => {
    if (!currentProjectId || isRegeneratingSheet) return;
    setIsRegeneratingSheet(true);
    setLogs([]);
    try {
      const jobId = await startJob({ action: 'stills', project_id: currentProjectId });
      subscribeJob(
        jobId,
        (event) => {
          setActiveJob(event);
          if (event.log) {
            setLogs((prev) => [...prev, `[STILLS] ${event.log}`]);
          }
          if (event.sheet_url) {
            setSheetUrl(event.sheet_url);
            setHasSheet(true);
          }
          if (event.done) {
            setIsRegeneratingSheet(false);
          }
        },
        (err) => {
          console.error(err);
          setIsRegeneratingSheet(false);
        }
      );
    } catch (err) {
      console.error(err);
      setIsRegeneratingSheet(false);
    }
  };

  // 14. Run Analyze Job (New Clip)
  const handleStartAnalyze = async (payload: {
    input_url: string;
    streamer: string;
    preset: string;
    hook_text?: string;
  }) => {
    setIsStartingNewClip(true);
    setLogs([]);
    try {
      const jobId = await startJob({
        action: 'analyze',
        input_url: payload.input_url,
        streamer: payload.streamer,
        preset: payload.preset,
        hook_text: payload.hook_text,
      });

      subscribeJob(
        jobId,
        (event) => {
          setActiveJob(event);
          if (event.log) {
            setLogs((prev) => [...prev, `[PIPELINE] ${event.log}`]);
          }
          if (event.done) {
            setIsStartingNewClip(false);
            fetchProjects().then((list) => {
              setProjects(list);
              if (list.length > 0) {
                loadProjectData(list[0].id);
              }
            });
          }
        },
        (err) => {
          console.error(err);
          setIsStartingNewClip(false);
        }
      );
    } catch (err) {
      console.error(err);
      setIsStartingNewClip(false);
    }
  };

  const hookTagText =
    manifest?.narratorTags && manifest.narratorTags.length > 0
      ? manifest.narratorTags[0].text
      : '';

  const activePresetName = manifest?.styleConfig?.name || 'reach_zero_logo';
  const activeLayoutName = manifest?.styleConfig?.layout?.name || 'split_50_50';

  return (
    <div className="flex flex-col h-screen w-screen bg-[#09090B] text-[#F4F4F5] overflow-hidden select-none">
      {/* 1. Top Command Bar */}
      <TopCommandBar
        projects={projects}
        currentProjectId={currentProjectId}
        onSelectProject={loadProjectData}
        onOpenNewClip={() => setIsNewClipOpen(true)}
        canUndo={canUndo}
        canRedo={canRedo}
        onUndo={handleUndo}
        onRedo={handleRedo}
        showSafeZones={showSafeZones}
        onToggleSafeZones={() => setShowSafeZones(!showSafeZones)}
        onOpenReviewSheet={() => setIsReviewSheetOpen(true)}
        hasSheet={hasSheet}
        audioQA={audioQA}
        onExport={handleExport}
        isExporting={isExporting}
      />

      {/* 2. Middle Row: Left Dock + Center Stage + Right Dock */}
      <main className="flex-1 flex overflow-hidden">
        {/* Left Dock: Preset Vault with Live Miniature Preview Windows */}
        <LeftDock
          presets={presets}
          activePresetId={activePresetName}
          onSelectPreset={handleSelectPreset}
          currentStyleConfig={manifest?.styleConfig || ({} as any)}
          activeLayout={activeLayoutName}
          onSelectLayout={handleSelectLayout}
          hookBannerText={hookTagText}
          onChangeHookBanner={handleChangeHookBanner}
          onUpdateStyleOverride={handleUpdateStyleOverride}
        />

        {/* Center Stage: Live @remotion/player Monitor + Transport Bar */}
        {manifest ? (
          <CenterStage
            manifest={manifest}
            showSafeZones={showSafeZones}
            currentFrame={currentFrame}
            onSeek={(f) => {
              setCurrentFrame(f);
              if (playerRef.current && Math.abs(playerRef.current.getCurrentFrame() - f) > 1) {
                playerRef.current.seekTo(f);
              }
            }}
            playerRef={playerRef}
          />
        ) : (
          <div className="flex-1 flex items-center justify-center text-[#8E8E93] bg-[#09090B]">
            Select or import a project to start
          </div>
        )}

        {/* Right Dock: AI Style Director, Animated Agent Stepper, Audio QA Rack */}
        <RightDock
          onSendStylePrompt={handleSendStylePrompt}
          activeJob={activeJob}
          audioQA={audioQA}
          logs={logs}
        />
      </main>

      {/* 3. Bottom Dock: Multi-Track Timeline */}
      {manifest && (
        <BottomTimeline
          durationSec={manifest.durationSec || 30}
          fps={manifest.fps || 60}
          currentFrame={currentFrame}
          onSeek={(f) => {
            setCurrentFrame(f);
            if (playerRef.current) {
              playerRef.current.seekTo(f);
            }
          }}
          words={manifest.words || []}
          onUpdateWord={handleUpdateWord}
          layoutRanges={manifest.layoutRanges || []}
          sfxCues={manifest.sfxCues || []}
          styleConfig={manifest.styleConfig}
        />
      )}

      {/* 4. Modals */}
      <ReviewSheetModal
        isOpen={isReviewSheetOpen}
        onClose={() => setIsReviewSheetOpen(false)}
        sheetUrl={sheetUrl}
        projectId={currentProjectId}
        onRegenerateSheet={handleRegenerateSheet}
        isRegenerating={isRegeneratingSheet}
      />

      <NewClipModal
        isOpen={isNewClipOpen}
        onClose={() => setIsNewClipOpen(false)}
        presets={presets}
        onSubmitAnalyze={handleStartAnalyze}
        isStarting={isStartingNewClip}
      />
    </div>
  );
};
