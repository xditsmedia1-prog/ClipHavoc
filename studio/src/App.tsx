import React, { useState, useEffect, useRef, useCallback } from 'react';
import { PlayerRef } from '@remotion/player';
import {
  ProjectSummary,
  PresetItem,
  JobEvent,
  ClipManifest,
  AudioQA,
  Word,
  Crop,
  LayoutRange,
  HookCard,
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
  autoSwitchProject,
} from './api';
import { TopCommandBar } from './components/TopCommandBar';
import { LeftDock } from './components/LeftDock';
import { CenterStage } from './components/CenterStage';
import { RightDock } from './components/RightDock';
import { BottomTimeline } from './components/BottomTimeline';
import { ReviewSheetModal } from './components/ReviewSheetModal';
import { NewClipModal } from './components/NewClipModal';

// Helper to merge style overrides locally at 0ms so player updates instantaneously
const mergeOverridesIntoManifest = (base: ClipManifest, overrides?: Record<string, any>): ClipManifest => {
  if (!overrides) return base;
  const curStyle = base.styleConfig || { name: 'reach_zero_logo', caption_style: 'reach_default', description: '' };
  const curTypo = curStyle.typography || {
    fontFamily: "'Montserrat', sans-serif",
    baseFontSize: 82,
    screamFontSize: 90,
    activeWordColor: '#FFE600',
    inactiveWordColor: '#FFFFFF',
    accentColor: '#FFE600',
    screamColor: '#39FF14',
    screamFontItalic: true,
    profanityColor: '#FF2A2A',
    strokeWidth: 3,
    bounceOnActive: true,
    alphaSlotReveal: false,
    activeWordGlow: '0 0 20px #FFE600',
    screamGlow: '0 0 28px #39FF14',
    profanityGlow: '0 0 24px #FF0000',
    normalGlow: '0 4px 12px rgba(0,0,0,0.95)',
  };
  const curLayout = curStyle.layout || {
    name: 'split_50_50',
    splitRatio: '50/50',
    seamColor: '#FFFFFF',
    seamGlow: '0 0 16px rgba(255, 255, 255, 0.95)',
    seamThickness: 4,
    captionX: 540,
    captionY: 960,
    narratorTagY: 850,
    narratorTagColor: '#00F0FF',
  };

  const nextTypo = { ...curTypo };
  const nextLayout = { ...curLayout, captionX: curLayout.captionX ?? 540 };

  if (overrides.accent_hex) {
    nextTypo.activeWordColor = overrides.accent_hex;
    nextTypo.accentColor = overrides.accent_hex;
    nextTypo.activeWordGlow = `0 0 20px ${overrides.accent_hex}, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000`;
  }
  if (typeof overrides.font_size === 'number') {
    nextTypo.baseFontSize = overrides.font_size;
  }
  if (typeof overrides.alpha_reveal === 'boolean') {
    nextTypo.alphaSlotReveal = overrides.alpha_reveal;
  }
  if (typeof overrides.caption_x === 'number') {
    nextLayout.captionX = overrides.caption_x;
  }
  if (typeof overrides.caption_y === 'number') {
    nextLayout.captionY = overrides.caption_y;
  }
  if (overrides.split_ratio) {
    nextLayout.splitRatio = overrides.split_ratio;
  }
  if (overrides.seam_color) {
    nextLayout.seamColor = overrides.seam_color;
  }
  if (typeof overrides.seam_thickness === 'number') {
    nextLayout.seamThickness = overrides.seam_thickness;
  }

  return {
    ...base,
    styleConfig: {
      ...curStyle,
      typography: nextTypo,
      layout: nextLayout,
    },
  };
};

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
  const [showSafeZones, setShowSafeZones] = useState<boolean>(false);

  // Active Job & Telemetry Logs
  const [activeJob, setActiveJob] = useState<JobEvent | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [isExporting, setIsExporting] = useState<boolean>(false);
  const [isRegeneratingSheet, setIsRegeneratingSheet] = useState<boolean>(false);
  const [isStartingNewClip, setIsStartingNewClip] = useState<boolean>(false);

  // Modals
  const [isReviewSheetOpen, setIsReviewSheetOpen] = useState<boolean>(false);
  const [isNewClipOpen, setIsNewClipOpen] = useState<boolean>(false);

  // Debounced save timer ref
  const saveDebounceTimerRef = useRef<NodeJS.Timeout | null>(null);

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
          const defaultProj =
            projList.find((p) => p.id === 'jynxzi_reel1_narrator') || projList[0];
          loadProjectData(defaultProj.id);
        }
      } catch (err) {
        console.error('Failed to initialize studio:', err);
      }
    }
    init();

    return () => {
      if (saveDebounceTimerRef.current) {
        clearTimeout(saveDebounceTimerRef.current);
      }
    };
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

  // 3. Update manifest helper (0ms local state update + 350ms debounced backend persistence)
  const applyManifestUpdate = useCallback((updated: ClipManifest, overrides?: Record<string, any>) => {
    const merged = mergeOverridesIntoManifest(updated, overrides);
    setManifest(merged);

    if (!currentProjectId) return;

    if (saveDebounceTimerRef.current) {
      clearTimeout(saveDebounceTimerRef.current);
    }

    saveDebounceTimerRef.current = setTimeout(async () => {
      try {
        const res = await updateProject(currentProjectId, merged, overrides);
        setCanUndo(res.can_undo);
        setCanRedo(res.can_redo);
      } catch (err) {
        console.error('Failed to sync manifest update:', err);
      }
    }, 350);
  }, [currentProjectId]);

  // Split Layout at Playhead
  const handleSplitLayoutAtTime = useCallback((timeSec: number) => {
    if (!manifest) return;
    const dur = manifest.durationSec || 30;
    const splitT = Math.min(dur - 0.2, Math.max(0.2, +timeSec.toFixed(2)));

    const currentRanges =
      manifest.layoutRanges && manifest.layoutRanges.length > 0
        ? [...manifest.layoutRanges]
        : [{ start: 0, end: dur, layout: manifest.styleConfig?.layout?.name || 'split_50_50', content: [0, 1] }];

    const targetIdx = currentRanges.findIndex((r) => r.start <= splitT && splitT <= r.end);
    if (targetIdx === -1) return;

    const targetRange = currentRanges[targetIdx];
    if (splitT - targetRange.start < 0.2 || targetRange.end - splitT < 0.2) return;

    const firstHalf = {
      ...targetRange,
      end: splitT,
    };
    const secondHalf = {
      ...targetRange,
      start: splitT,
    };

    const newRanges = [
      ...currentRanges.slice(0, targetIdx),
      firstHalf,
      secondHalf,
      ...currentRanges.slice(targetIdx + 1),
    ];

    const updated: ClipManifest = {
      ...manifest,
      layoutRanges: newRanges as any,
    };
    applyManifestUpdate(updated);
  }, [manifest, applyManifestUpdate]);

  // 4. Keyboard Shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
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
      } else if (e.code === 'KeyS' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        const currentSec = (playerRef.current?.getCurrentFrame() ?? currentFrame) / (manifest?.fps || 60);
        handleSplitLayoutAtTime(currentSec);
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        handleUndo();
      } else if ((e.ctrlKey || e.metaKey) && ((e.shiftKey && e.key.toLowerCase() === 'z') || e.key.toLowerCase() === 'y')) {
        e.preventDefault();
        handleRedo();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [currentFrame, manifest, handleSplitLayoutAtTime]);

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
  const handleSelectLayout = async (layoutName: string) => {
    if (!manifest) return;
    if (layoutName === 'smart_switch') {
      try {
        const res = await autoSwitchProject(currentProjectId);
        if (res.manifest) {
          setManifest(res.manifest);
          setCanUndo(res.can_undo);
          return;
        }
      } catch (err) {
        console.error('Failed to auto-switch:', err);
      }
    }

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
                captionX: 540,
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

  // 8. Canvas Framing Manipulation Handlers
  const handleUpdateSplitRatio = (ratio: string) => {
    if (!manifest) return;
    const curLayout = manifest.styleConfig?.layout || {
      name: 'split_50_50',
      splitRatio: '50/50',
      seamColor: '#FFFFFF',
      seamGlow: '0 0 16px rgba(255, 255, 255, 0.95)',
      seamThickness: 4,
      captionX: 540,
      captionY: 960,
      narratorTagY: 850,
      narratorTagColor: '#00F0FF',
    };
    const updated: ClipManifest = {
      ...manifest,
      styleConfig: {
        ...(manifest.styleConfig || { name: 'reach_zero_logo', caption_style: 'reach_default', description: '' }),
        layout: {
          ...curLayout,
          splitRatio: ratio,
        },
      },
    };
    applyManifestUpdate(updated, { split_ratio: ratio });
  };

  const handleUpdateCrop = (pane: 'facecam' | 'gameplay', crop: Crop) => {
    if (!manifest) return;
    const updated: ClipManifest = {
      ...manifest,
      [pane === 'facecam' ? 'facecamCrop' : 'gameplayCrop']: crop,
    };
    applyManifestUpdate(updated);
  };

  const handleUpdateCaptionY = (y: number) => {
    if (!manifest) return;
    const curLayout = manifest.styleConfig?.layout || {
      name: 'split_50_50',
      splitRatio: '50/50',
      seamColor: '#FFFFFF',
      seamGlow: '0 0 16px rgba(255, 255, 255, 0.95)',
      seamThickness: 4,
      captionX: 540,
      captionY: 960,
      narratorTagY: 850,
      narratorTagColor: '#00F0FF',
    };
    const updated: ClipManifest = {
      ...manifest,
      styleConfig: {
        ...(manifest.styleConfig || { name: 'reach_zero_logo', caption_style: 'reach_default', description: '' }),
        layout: {
          ...curLayout,
          captionY: y,
        },
      },
    };
    applyManifestUpdate(updated, { caption_y: y });
  };

  const handleUpdateCaptionPos = (x: number, y: number) => {
    if (!manifest) return;
    const curLayout = manifest.styleConfig?.layout || {
      name: 'split_50_50',
      splitRatio: '50/50',
      seamColor: '#FFFFFF',
      seamGlow: '0 0 16px rgba(255, 255, 255, 0.95)',
      seamThickness: 4,
      captionX: 540,
      captionY: 960,
      narratorTagY: 850,
      narratorTagColor: '#00F0FF',
    };
    const updated: ClipManifest = {
      ...manifest,
      styleConfig: {
        ...(manifest.styleConfig || { name: 'reach_zero_logo', caption_style: 'reach_default', description: '' }),
        layout: {
          ...curLayout,
          captionX: x,
          captionY: y,
        },
      },
    };
    applyManifestUpdate(updated, { caption_x: x, caption_y: y });
  };

  const handleUpdateHookCard = (hookCard: HookCard) => {
    if (!manifest) return;
    const updated: ClipManifest = {
      ...manifest,
      hookCard,
    };
    applyManifestUpdate(updated);
  };

  const handleUpdateHookCardPos = (x: number, y: number) => {
    if (!manifest) return;
    const curHook = manifest.hookCard || {
      enabled: true,
      text: 'WAIT FOR IT... 💀',
      bgColor: '#FFFFFF',
      textColor: '#09090B',
      borderRadius: 20,
      fontSize: 36,
      x: 540,
      y: 360,
      maxWidth: 860,
      durationSec: 3.0,
    };
    const updated: ClipManifest = {
      ...manifest,
      hookCard: {
        ...curHook,
        x,
        y,
      },
    };
    applyManifestUpdate(updated);
  };

  const handleSwapPanes = () => {
    if (!manifest) return;
    const updated: ClipManifest = {
      ...manifest,
      facecamCrop: manifest.gameplayCrop || { xPct: 0.22, yPct: 0, wPct: 0.56, hPct: 1.0 },
      gameplayCrop: manifest.facecamCrop || { xPct: 0, yPct: 0, wPct: 0.25, hPct: 0.28 },
    };
    applyManifestUpdate(updated);
  };

  const handleResetCrop = (pane: 'facecam' | 'gameplay') => {
    if (!manifest) return;
    const defaultFacecam: Crop = { xPct: 0.0, yPct: 0.0, wPct: 0.25, hPct: 0.28 };
    const defaultGameplay: Crop = { xPct: 0.22, yPct: 0.0, wPct: 0.56, hPct: 1.0 };
    const updated: ClipManifest = {
      ...manifest,
      [pane === 'facecam' ? 'facecamCrop' : 'gameplayCrop']: pane === 'facecam' ? defaultFacecam : defaultGameplay,
    };
    applyManifestUpdate(updated);
  };

  const handleToggleHideCam = () => {
    if (!manifest) return;
    const updated: ClipManifest = {
      ...manifest,
      hideLogos: !manifest.hideLogos,
    };
    applyManifestUpdate(updated);
  };

  const handleUpdateLayoutRanges = (ranges: LayoutRange[]) => {
    if (!manifest) return;
    const updated: ClipManifest = {
      ...manifest,
      layoutRanges: ranges,
    };
    applyManifestUpdate(updated);
  };

  // 9. Hook Banner Text Change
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

  // 10. Caption Word Edit (Inline Popover)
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

  // 11. Undo & Redo Handlers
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

  // 12. AI Style Director Prompt
  const handleSendStylePrompt = async (prompt: string): Promise<Record<string, any>> => {
    if (!currentProjectId) return {};
    const res = await sendStylePrompt(currentProjectId, prompt, manifest?.styleConfig?.name);
    if (res.applied_manifest) {
      setManifest(res.applied_manifest);
      if (res.can_undo !== undefined) setCanUndo(res.can_undo);
    } else if (res.applied_preset && manifest) {
      const updated: ClipManifest = {
        ...manifest,
        styleConfig: res.applied_preset,
      };
      applyManifestUpdate(updated);
    }
    return res;
  };

  // 13. Run Export Job (Full Render + -14 LUFS Mastering)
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

  // 14. Run Review Sheet Job (--stills)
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

  // 15. Run Analyze Job (New Clip)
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
          hookCard={manifest?.hookCard}
          onUpdateHookCard={handleUpdateHookCard}
        />

        {/* Center Stage: Live @remotion/player Monitor + On-Screen Manipulation + Transport Bar */}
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
            onUpdateSplitRatio={handleUpdateSplitRatio}
            onUpdateCrop={handleUpdateCrop}
            onUpdateCaptionY={handleUpdateCaptionY}
            onUpdateCaptionPos={handleUpdateCaptionPos}
            onUpdateHookCardPos={handleUpdateHookCardPos}
            onSwapPanes={handleSwapPanes}
            onResetCrop={handleResetCrop}
            onToggleHideCam={handleToggleHideCam}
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
          onUndo={handleUndo}
          canUndo={canUndo}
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
          onUpdateLayoutRanges={handleUpdateLayoutRanges}
          onSplitLayout={handleSplitLayoutAtTime}
          sfxCues={manifest.sfxCues || []}
          styleConfig={manifest.styleConfig}
          playerRef={playerRef}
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