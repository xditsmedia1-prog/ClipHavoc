import React from 'react';
import { ProjectSummary, AudioQA } from '../types';
import {
  Undo2,
  Redo2,
  SlidersHorizontal,
  Layers,
  Sparkles,
  Film,
  Plus,
  CheckCircle2,
  AlertTriangle,
  ChevronDown
} from 'lucide-react';

interface TopCommandBarProps {
  projects: ProjectSummary[];
  currentProjectId: string;
  onSelectProject: (id: string) => void;
  onOpenNewClip: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  showSafeZones: boolean;
  onToggleSafeZones: () => void;
  onOpenReviewSheet: () => void;
  hasSheet: boolean;
  audioQA: AudioQA | null;
  onExport: () => void;
  isExporting: boolean;
}

export const TopCommandBar: React.FC<TopCommandBarProps> = ({
  projects,
  currentProjectId,
  onSelectProject,
  onOpenNewClip,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  showSafeZones,
  onToggleSafeZones,
  onOpenReviewSheet,
  hasSheet,
  audioQA,
  onExport,
  isExporting,
}) => {
  const currentProject = projects.find((p) => p.id === currentProjectId);

  return (
    <header className="h-12 w-full bg-[#111113] border-b border-[rgba(255,255,255,0.08)] flex items-center justify-between px-3.5 z-40 shrink-0">
      {/* Left: Brand + Project Selector + New Clip */}
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-2 pr-3 border-r border-[rgba(255,255,255,0.08)]">
          <div className="w-2.5 h-2.5 rounded-full bg-[#F59E0B] shadow-[0_0_8px_rgba(245,158,11,0.6)]" />
          <span className="font-mono text-xs font-bold tracking-widest text-[#F4F4F5]">
            CLIPHAVOC<span className="text-[#8E8E93] ml-1">STUDIO</span>
          </span>
        </div>

        {/* Project Dropdown */}
        <div className="relative group">
          <select
            value={currentProjectId}
            onChange={(e) => onSelectProject(e.target.value)}
            className="appearance-none bg-[#18181B] hover:bg-[#202024] text-xs font-medium text-[#F4F4F5] pl-2.5 pr-7 py-1.5 rounded border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none cursor-pointer transition-colors max-w-[280px] truncate"
          >
            {projects.map((p) => (
              <option key={p.id} value={p.id} className="bg-[#18181B] text-[#F4F4F5]">
                {p.streamer} · {p.title || p.id} ({p.preset})
              </option>
            ))}
          </select>
          <ChevronDown className="w-3.5 h-3.5 text-[#8E8E93] absolute right-2 top-2.5 pointer-events-none" />
        </div>

        {/* New Clip Button */}
        <button
          onClick={onOpenNewClip}
          className="flex items-center gap-1.5 px-2.5 py-1.5 bg-[#18181B] hover:bg-[#202024] text-[#F4F4F5] text-xs font-medium rounded border border-[rgba(255,255,255,0.08)] transition-colors"
          title="Analyze and import a new YouTube VOD or MP4 clip"
        >
          <Plus className="w-3.5 h-3.5 text-[#F59E0B]" />
          <span>New Clip</span>
        </button>
      </div>

      {/* Center: Undo/Redo + Safe-Zone HUD + Review Sheet */}
      <div className="flex items-center gap-1.5">
        <button
          onClick={onUndo}
          disabled={!canUndo}
          className="p-1.5 rounded hover:bg-[#202024] disabled:opacity-30 disabled:hover:bg-transparent text-[#8E8E93] hover:text-[#F4F4F5] transition-colors"
          title="Undo (Ctrl+Z)"
        >
          <Undo2 className="w-4 h-4" />
        </button>
        <button
          onClick={onRedo}
          disabled={!canRedo}
          className="p-1.5 rounded hover:bg-[#202024] disabled:opacity-30 disabled:hover:bg-transparent text-[#8E8E93] hover:text-[#F4F4F5] transition-colors mr-2"
          title="Redo (Ctrl+Shift+Z)"
        >
          <Redo2 className="w-4 h-4" />
        </button>

        <div className="h-4 w-[1px] bg-[rgba(255,255,255,0.08)] mr-2" />

        {/* Safe-Zone Toggle */}
        <button
          onClick={onToggleSafeZones}
          className={`flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded border transition-colors ${
            showSafeZones
              ? 'bg-[rgba(0,240,255,0.12)] text-[#00F0FF] border-[rgba(0,240,255,0.3)]'
              : 'bg-[#18181B] text-[#8E8E93] hover:text-[#F4F4F5] border-[rgba(255,255,255,0.08)]'
          }`}
          title="Toggle 9:16 Platform Safe Zone Overlay"
        >
          <Layers className="w-3.5 h-3.5" />
          <span>9:16 Guides</span>
        </button>

        {/* Review Sheet Modal Trigger */}
        <button
          onClick={onOpenReviewSheet}
          className="flex items-center gap-1.5 px-2.5 py-1 bg-[#18181B] hover:bg-[#202024] text-[#F4F4F5] text-xs font-medium rounded border border-[rgba(255,255,255,0.08)] transition-colors"
          title="View 5-Panel Safe-Zone Review Sheet (--stills)"
        >
          <Film className="w-3.5 h-3.5 text-[#F59E0B]" />
          <span>Review Sheet</span>
        </button>
      </div>

      {/* Right: Audio QA status pill + Export MP4 Button */}
      <div className="flex items-center gap-3">
        {/* Audio QA Status Pill */}
        {audioQA ? (
          <div
            className={`flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-mono border ${
              audioQA.status === 'PASS'
                ? 'bg-[rgba(16,185,129,0.1)] text-[#10B981] border-[rgba(16,185,129,0.25)]'
                : 'bg-[rgba(239,68,68,0.1)] text-[#EF4444] border-[rgba(239,68,68,0.25)]'
            }`}
            title={audioQA.qa_line}
          >
            {audioQA.status === 'PASS' ? (
              <CheckCircle2 className="w-3.5 h-3.5" />
            ) : (
              <AlertTriangle className="w-3.5 h-3.5" />
            )}
            <span>
              {audioQA.integrated_lufs.toFixed(1)} LUFS · {audioQA.true_peak_dbtp.toFixed(1)} dBTP · {audioQA.status}
            </span>
          </div>
        ) : (
          <div className="flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-mono text-[#52525B] bg-[#18181B] border border-[rgba(255,255,255,0.05)]">
            <span>-14.0 LUFS Target</span>
          </div>
        )}

        {/* Export Button */}
        <button
          onClick={onExport}
          disabled={isExporting}
          className={`flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold shadow-sm transition-all ${
            isExporting
              ? 'bg-[#202024] text-[#8E8E93] cursor-not-allowed border border-[rgba(255,255,255,0.08)]'
              : 'bg-[#F59E0B] hover:bg-[#D97706] text-[#09090B] font-bold cursor-pointer hover:shadow-[0_0_12px_rgba(245,158,11,0.4)]'
          }`}
        >
          <Sparkles className="w-3.5 h-3.5" />
          <span>{isExporting ? 'Exporting...' : 'Export MP4'}</span>
        </button>
      </div>
    </header>
  );
};
