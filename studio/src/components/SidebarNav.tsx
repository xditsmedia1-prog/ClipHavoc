import React from 'react';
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
    <aside className="w-56 shrink-0 border-r border-white/10 bg-[#0D0D10] flex flex-col justify-between p-3">
      <div className="space-y-1.5">
        <div className="px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-500">
          Workspace
        </div>
        {navItems.map((item) => {
          const isActive = activeView === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectView(item.id)}
              className={`w-full flex items-center justify-between px-3 py-2.5 rounded-xl text-sm font-medium transition ${
                isActive
                  ? 'bg-amber-500/15 text-amber-300 border border-amber-500/35'
                  : 'text-zinc-300 hover:bg-white/5 hover:text-white border border-transparent'
              }`}
            >
              <span className="flex items-center gap-2.5 truncate">
                {item.icon}
                <span className="truncate">{item.label}</span>
              </span>
              {item.badge !== undefined && (
                <span
                  className={`px-1.5 py-0.5 rounded-full text-[10px] font-semibold font-mono flex items-center gap-1 ${
                    item.accent
                      ? 'bg-amber-500 text-black animate-pulse'
                      : item.liveDot
                      ? 'bg-red-500/20 text-red-300 border border-red-500/40'
                      : 'bg-white/10 text-zinc-300'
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
        <div className="p-2.5 rounded-xl bg-white/[0.03] border border-white/10 text-[11px] space-y-1">
          <div className="flex items-center gap-1.5 text-zinc-300 font-medium">
            <Cpu className="w-3.5 h-3.5 text-amber-400" />
            <span>RTX 3050 8GB Guard</span>
          </div>
          <p className="text-zinc-500 text-[10px] leading-snug">
            {runningJobStage
              ? `1 active worker: ${runningJobStage}`
              : 'Strictly 1 heavy render worker + independent re-export lane.'}
          </p>
        </div>

        <button
          type="button"
          onClick={onOpenSettings}
          className="w-full flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-sm font-medium text-zinc-300 hover:text-white bg-white/5 hover:bg-white/10 border border-white/10 transition"
        >
          <Settings className="w-4 h-4 text-zinc-400" />
          <span>Settings</span>
        </button>
      </div>
    </aside>
  );
};
