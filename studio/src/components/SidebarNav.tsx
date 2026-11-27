import React from 'react';
import { motion } from 'framer-motion';
import { Clapperboard, Cpu, Film, Radio, Scissors, Send, Settings } from 'lucide-react';
import { StudioView } from '../types';

interface SidebarNavProps {
  activeView: StudioView;
  onSelectView: (view: StudioView) => void;
  activeJobCount: number;
  runningJobStage?: string;
  activeClipTitle?: string;
  liveStreamCount?: number;
  scheduledPublishCount?: number;
  onOpenSettings: () => void;
}

export const SidebarNav: React.FC<SidebarNavProps> = ({
  activeView,
  onSelectView,
  activeJobCount,
  runningJobStage,
  activeClipTitle,
  liveStreamCount = 0,
  scheduledPublishCount = 0,
  onOpenSettings,
}) => {
  const navItems: Array<{
    id: StudioView;
    label: string;
    icon: React.ReactNode;
    badge?: string | number;
    accent?: boolean;
    liveDot?: boolean;
  }> = [
    {
      id: 'create',
      label: 'Create Clips',
      icon: <Clapperboard className="w-4 h-4" />,
    },
    {
      id: 'queue',
      label: 'My Clips & Queue',
      icon: <Film className="w-4 h-4" />,
      badge: activeJobCount > 0 ? activeJobCount : undefined,
      accent: activeJobCount > 0,
    },
    {
      id: 'editor',
      label: 'Clip Editor',
      icon: <Scissors className="w-4 h-4" />,
      badge: activeClipTitle ? 'Ready' : undefined,
    },
    {
      id: 'live',
      label: 'Live Streams',
      icon: <Radio className="w-4 h-4" />,
      badge: liveStreamCount > 0 ? liveStreamCount : undefined,
      liveDot: liveStreamCount > 0,
    },
    {
      id: 'publish',
      label: 'Publish',
      icon: <Send className="w-4 h-4" />,
      badge: scheduledPublishCount > 0 ? scheduledPublishCount : undefined,
      accent: scheduledPublishCount > 0,
    },
  ];

  return (
    <aside className="w-56 shrink-0 border-r border-white/[0.08] bg-[#0B0B0E] flex flex-col justify-between p-3">
      <div className="space-y-1">
        <div className="px-2.5 pt-1 pb-2 text-[10px] font-semibold uppercase tracking-[0.12em] text-zinc-500">
          Workspace
        </div>
        {navItems.map((item) => {
          const isActive = activeView === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectView(item.id)}
              className={`relative w-full flex items-center justify-between px-3 py-2.5 rounded-xl text-[13px] font-medium transition-colors ${
                isActive ? 'text-amber-200' : 'text-zinc-400 hover:text-zinc-100 hover:bg-white/[0.03]'
              }`}
            >
              {isActive && (
                <motion.span
                  layoutId="studio-nav-pill"
                  transition={{ type: 'spring', stiffness: 420, damping: 34 }}
                  className="absolute inset-0 rounded-xl bg-amber-500/[0.12] border border-amber-500/35 shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                />
              )}
              <span className="relative z-10 flex items-center gap-2.5 truncate">
                <span className={isActive ? 'text-amber-400' : 'text-zinc-400'}>{item.icon}</span>
                <span className="truncate">{item.label}</span>
              </span>
              {item.badge !== undefined && (
                <span
                  className={`relative z-10 px-1.5 py-0.5 rounded-md text-[10px] font-semibold font-mono-numbers flex items-center gap-1 ${
                    item.accent
                      ? 'bg-amber-500 text-black'
                      : item.liveDot
                      ? 'bg-red-500/15 text-red-300 border border-red-500/35'
                      : 'bg-white/[0.07] text-zinc-300 border border-white/[0.06]'
                  }`}
                >
                  {item.liveDot && <span className="w-1.5 h-1.5 rounded-full bg-red-400 animate-pulse" />}
                  {item.badge}
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div className="space-y-2.5">
        <div className="p-3 rounded-xl bg-white/[0.025] border border-white/[0.07] text-[11px] space-y-1.5">
          <div className="flex items-center justify-between text-zinc-200 font-medium">
            <span className="flex items-center gap-1.5">
              <Cpu className="w-3.5 h-3.5 text-amber-400" />
              <span>Worker Guard</span>
            </span>
            <span
              className={`w-1.5 h-1.5 rounded-full ${
                runningJobStage ? 'bg-amber-400 animate-pulse' : 'bg-emerald-400/80'
              }`}
            />
          </div>
          <p className="text-zinc-500 text-[10px] leading-relaxed">
            {runningJobStage
              ? `Active: ${runningJobStage}`
              : '1 heavy render worker + fast re-export lane.'}
          </p>
        </div>

        <button
          type="button"
          onClick={onOpenSettings}
          className="w-full flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-[13px] font-medium text-zinc-300 hover:text-white bg-white/[0.03] hover:bg-white/[0.07] border border-white/[0.08] transition"
        >
          <Settings className="w-4 h-4 text-zinc-400" />
          <span>Settings & Keys</span>
        </button>
      </div>
    </aside>
  );
};
