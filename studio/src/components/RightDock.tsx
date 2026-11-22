import React, { useState, useEffect } from 'react';
import { JobEvent, AudioQA } from '../types';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Sparkles,
  Send,
  CheckCircle,
  Clock,
  Terminal,
  Activity,
  Check,
  AlertCircle,
  Radio,
  ChevronDown,
  ChevronUp
} from 'lucide-react';

interface RightDockProps {
  onSendStylePrompt: (prompt: string) => Promise<Record<string, any>>;
  activeJob: JobEvent | null;
  audioQA: AudioQA | null;
  logs: string[];
}

const STAGES = [
  { id: 'ingest', label: 'Ingest', desc: 'Download & Probe Source Streams' },
  { id: 'transcribe', label: 'Whisper ASR', desc: 'Word-Level Accurate Phonetics' },
  { id: 'direct', label: 'Gemini Director', desc: 'Hook Moments & SFX Catalog Snapping' },
  { id: 'cut', label: 'Dead-Air Cut', desc: 'Micro-Fades & Loud-Pause Protection' },
  { id: 'render', label: 'Remotion Render', desc: 'After Effects-Grade React Composition' },
  { id: 'master', label: 'BS.1770 Master', desc: 'Linear -14 LUFS Mastering & Audio QA' },
];

export const RightDock: React.FC<RightDockProps> = ({
  onSendStylePrompt,
  activeJob,
  audioQA,
  logs,
}) => {
  const [promptText, setPromptText] = useState<string>('');
  const [isPromptThinking, setIsPromptThinking] = useState<boolean>(false);
  const [lastDiff, setLastDiff] = useState<Record<string, any> | null>(null);
  const [showLogs, setShowLogs] = useState<boolean>(false);

  // Live stopwatch for active jobs
  const [elapsedSec, setElapsedSec] = useState<number>(0);
  useEffect(() => {
    if (!activeJob || activeJob.done) {
      setElapsedSec(0);
      return;
    }
    const timer = setInterval(() => setElapsedSec((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, [activeJob?.job_id, activeJob?.done]);

  const handlePromptSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!promptText.trim() || isPromptThinking) return;
    setIsPromptThinking(true);
    try {
      const diff = await onSendStylePrompt(promptText);
      setLastDiff(diff);
      setPromptText('');
    } catch (err) {
      console.error(err);
    } finally {
      setIsPromptThinking(false);
    }
  };

  const getStageStatus = (stageId: string) => {
    if (!activeJob) return 'idle';
    const stageOrder = ['ingest', 'transcribe', 'direct', 'cut', 'render', 'master'];
    const curIdx = stageOrder.indexOf(activeJob.stage);
    const thisIdx = stageOrder.indexOf(stageId);

    if (activeJob.done) return 'completed';
    if (thisIdx < curIdx) return 'completed';
    if (thisIdx === curIdx) return 'active';
    return 'idle';
  };

  const formatElapsed = (sec: number) => {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
  };

  return (
    <aside className="w-[340px] h-full bg-[#111113] border-l border-[rgba(255,255,255,0.08)] flex flex-col shrink-0 select-none overflow-hidden">
      {/* 1. AI Style Director Input Box */}
      <div className="p-3.5 border-b border-[rgba(255,255,255,0.08)]">
        <div className="flex items-center gap-1.5 mb-2">
          <Sparkles className="w-3.5 h-3.5 text-[#F59E0B]" />
          <span className="text-xs font-semibold text-[#F4F4F5]">AI Style Director</span>
        </div>

        <form onSubmit={handlePromptSubmit} className="relative">
          <div
            className={`relative rounded-lg p-[1px] transition-all ${
              isPromptThinking
                ? 'bg-gradient-to-r from-[#F59E0B] via-[#00F0FF] to-[#F59E0B] animate-shimmer'
                : 'bg-[rgba(255,255,255,0.08)] focus-within:bg-[#F59E0B]'
            }`}
          >
            <div className="flex items-center bg-[#18181B] rounded-lg overflow-hidden">
              <input
                type="text"
                value={promptText}
                onChange={(e) => setPromptText(e.target.value)}
                placeholder="Style tweak... e.g. cyan active, bigger font"
                disabled={isPromptThinking}
                className="flex-1 bg-transparent px-3 py-2 text-xs text-[#F4F4F5] placeholder-[#52525B] outline-none"
              />
              <button
                type="submit"
                disabled={!promptText.trim() || isPromptThinking}
                className="px-2.5 py-2 text-[#8E8E93] hover:text-[#F59E0B] disabled:opacity-30 disabled:hover:text-[#8E8E93] transition-colors"
              >
                <Send className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        </form>

        {/* Validated Diff Chips */}
        {lastDiff && Object.keys(lastDiff).length > 0 && (
          <div className="mt-2.5 flex flex-wrap gap-1.5">
            {Object.entries(lastDiff).map(([k, v]) => (
              <span
                key={k}
                className="px-2 py-0.5 rounded bg-[rgba(245,158,11,0.15)] text-[#F59E0B] text-[10px] font-mono border border-[rgba(245,158,11,0.3)] flex items-center gap-1"
              >
                <Check className="w-2.5 h-2.5" />
                {k}: {String(v)}
              </span>
            ))}
          </div>
        )}
      </div>

      {/* 2. Animated Agent Working Stage (6 Pipeline Stages) */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5">
            <Radio
              className={`w-3.5 h-3.5 ${
                activeJob && !activeJob.done
                  ? 'text-[#F59E0B] animate-pulse'
                  : 'text-[#8E8E93]'
              }`}
            />
            <span className="text-xs font-semibold text-[#F4F4F5]">Autonomous Agent Stage</span>
          </div>

          {activeJob && !activeJob.done && (
            <div className="flex items-center gap-1 text-[11px] font-mono text-[#F59E0B]">
              <Clock className="w-3 h-3" />
              <span>{formatElapsed(elapsedSec)}</span>
            </div>
          )}
        </div>

        {/* Vertical Stepper */}
        <div className="space-y-1.5 relative">
          {STAGES.map((st, idx) => {
            const status = getStageStatus(st.id);
            const isCurrent = status === 'active';
            const isDone = status === 'completed';

            return (
              <div
                key={st.id}
                className={`relative p-2.5 rounded-lg border transition-all ${
                  isCurrent
                    ? 'bg-[#18181B] border-[#F59E0B] ring-1 ring-[#F59E0B]/30 animate-shimmer shadow-sm'
                    : isDone
                    ? 'bg-[#141416] border-[rgba(16,185,129,0.2)] text-[#8E8E93]'
                    : 'bg-[#141416]/50 border-[rgba(255,255,255,0.04)] text-[#52525B]'
                }`}
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <div
                      className={`w-4 h-4 rounded-full flex items-center justify-center text-[9px] font-bold ${
                        isDone
                          ? 'bg-[#10B981] text-[#09090B]'
                          : isCurrent
                          ? 'bg-[#F59E0B] text-[#09090B]'
                          : 'bg-[#27272A] text-[#8E8E93]'
                      }`}
                    >
                      {isDone ? <Check className="w-2.5 h-2.5 stroke-[3]" /> : idx + 1}
                    </div>
                    <span
                      className={`text-xs font-semibold ${
                        isCurrent
                          ? 'text-[#F4F4F5]'
                          : isDone
                          ? 'text-[#10B981]'
                          : 'text-[#8E8E93]'
                      }`}
                    >
                      {st.label}
                    </span>
                  </div>

                  {isCurrent && activeJob && (
                    <span className="font-mono text-[10px] text-[#F59E0B] font-bold">
                      {Math.round(activeJob.progress * 100)}%
                    </span>
                  )}
                </div>

                <div className="text-[10px] text-[#8E8E93] mt-1 pl-6">
                  {isCurrent && activeJob?.frame && activeJob.total_frames ? (
                    <span className="font-mono text-[#F4F4F5]">
                      Rendered {activeJob.frame} / {activeJob.total_frames} frames {activeJob.eta && `(${activeJob.eta})`}
                    </span>
                  ) : (
                    st.desc
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {/* Collapsible Telemetry Console */}
        <div className="pt-2 border-t border-[rgba(255,255,255,0.08)]">
          <button
            onClick={() => setShowLogs(!showLogs)}
            className="w-full flex items-center justify-between text-[11px] font-medium text-[#8E8E93] hover:text-[#F4F4F5] py-1 transition-colors"
          >
            <div className="flex items-center gap-1.5">
              <Terminal className="w-3.5 h-3.5 text-[#F59E0B]" />
              <span>Live Telemetry Console</span>
            </div>
            {showLogs ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
          </button>

          {showLogs && (
            <div className="mt-2 h-36 bg-[#09090B] border border-[rgba(255,255,255,0.08)] rounded-md p-2 font-mono text-[10px] text-[#8E8E93] overflow-y-auto space-y-1">
              {logs.length === 0 ? (
                <div className="text-[#52525B] italic">No active logs</div>
              ) : (
                logs.map((log, i) => (
                  <div key={i} className="leading-tight break-all">
                    {log}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      </div>

      {/* 3. Broadcast Audio QA Hardware Rack */}
      <div className="p-3.5 bg-[#141416] border-t border-[rgba(255,255,255,0.08)] space-y-2.5">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5">
            <Activity className="w-3.5 h-3.5 text-[#10B981]" />
            <span className="text-xs font-semibold text-[#F4F4F5]">Broadcast Audio QA Rack</span>
          </div>
          {audioQA && (
            <span
              className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold ${
                audioQA.status === 'PASS'
                  ? 'bg-[rgba(16,185,129,0.2)] text-[#10B981]'
                  : 'bg-[rgba(239,68,68,0.2)] text-[#EF4444]'
              }`}
            >
              {audioQA.status}
            </span>
          )}
        </div>

        {audioQA ? (
          <div className="space-y-2 font-mono text-[11px]">
            {/* Integrated Loudness */}
            <div>
              <div className="flex items-center justify-between text-[#8E8E93] mb-1">
                <span>Integrated Loudness</span>
                <span className="text-[#F4F4F5] font-bold">
                  {audioQA.integrated_lufs.toFixed(1)} LUFS
                </span>
              </div>
              <div className="h-2 w-full bg-[#18181B] rounded-full overflow-hidden relative border border-[rgba(255,255,255,0.05)]">
                {/* Target marker at -14.0 LUFS */}
                <div
                  className="absolute top-0 bottom-0 w-[2px] bg-[#FFFFFF] z-10"
                  style={{ left: '65%' }}
                  title="Target: -14.0 LUFS"
                />
                <div
                  className="h-full bg-[#10B981] transition-all"
                  style={{
                    width: `${Math.max(5, Math.min(100, ((-10 - audioQA.integrated_lufs) / -20) * 100))}%`,
                  }}
                />
              </div>
            </div>

            {/* True Peak */}
            <div>
              <div className="flex items-center justify-between text-[#8E8E93] mb-1">
                <span>True Peak Ceiling</span>
                <span className="text-[#F4F4F5] font-bold">
                  {audioQA.true_peak_dbtp.toFixed(1)} dBTP
                </span>
              </div>
              <div className="h-2 w-full bg-[#18181B] rounded-full overflow-hidden relative border border-[rgba(255,255,255,0.05)]">
                <div
                  className="h-full bg-[#F59E0B] transition-all"
                  style={{
                    width: `${Math.max(5, Math.min(100, ((10 + audioQA.true_peak_dbtp) / 10) * 100))}%`,
                  }}
                />
              </div>
            </div>

            {/* Loudness Range LRA */}
            <div className="flex items-center justify-between text-[#8E8E93] pt-1">
              <span>Loudness Range (LRA):</span>
              <span className="text-[#F4F4F5] font-bold">{audioQA.lra_lu.toFixed(1)} LU</span>
            </div>
          </div>
        ) : (
          <div className="text-[11px] text-[#52525B] font-mono py-1">
            Standard: ITU-R BS.1770-4 (-14.0 LUFS ±0.5, TP ≤ -1.0 dBTP)
          </div>
        )}
      </div>
    </aside>
  );
};
