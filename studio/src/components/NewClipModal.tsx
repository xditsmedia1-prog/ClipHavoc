import React, { useState } from 'react';
import { PresetItem } from '../types';
import { uploadMediaFile } from '../api';
import { X, Youtube, Upload, Sparkles, Loader2 } from 'lucide-react';

interface NewClipModalProps {
  isOpen: boolean;
  onClose: () => void;
  presets: PresetItem[];
  onSubmitAnalyze: (payload: {
    input_url: string;
    streamer: string;
    preset: string;
    hook_text?: string;
  }) => void;
  isStarting: boolean;
}

const KNOWN_STREAMERS = [
  'Jynxzi',
  'CarryisLive',
  'Live Insaan',
  'MortaL',
  'Shreeman Legend Live',
  'Kai Cenat',
  'IShowSpeed',
  'Lacy',
  'Jiya Shankar',
  'Krysttl',
];

export const NewClipModal: React.FC<NewClipModalProps> = ({
  isOpen,
  onClose,
  presets,
  onSubmitAnalyze,
  isStarting,
}) => {
  const [tab, setTab] = useState<'youtube' | 'upload'>('youtube');
  const [youtubeUrl, setYoutubeUrl] = useState<string>('');
  const [streamer, setStreamer] = useState<string>('Jynxzi');
  const [selectedPreset, setSelectedPreset] = useState<string>('reach_zero_logo');
  const [hookText, setHookText] = useState<string>('');
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [uploadedPath, setUploadedPath] = useState<string>('');

  if (!isOpen) return null;

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setIsUploading(true);
    try {
      const res = await uploadMediaFile(file);
      setUploadedPath(res.path);
    } catch (err) {
      console.error(err);
      alert('Upload failed');
    } finally {
      setIsUploading(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const targetInput = tab === 'youtube' ? youtubeUrl.trim() : uploadedPath;
    if (!targetInput) return;

    onSubmitAnalyze({
      input_url: targetInput,
      streamer,
      preset: selectedPreset,
      hook_text: hookText.trim() || undefined,
    });
    onClose();
  };

  return (
    <div className="fixed inset-0 z-50 bg-[#000000]/80 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-[#111113] border border-[rgba(255,255,255,0.12)] rounded-xl w-full max-w-lg shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[rgba(255,255,255,0.08)] flex items-center justify-between bg-[#141416]">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-[#F59E0B]" />
            <span className="text-xs font-bold text-[#F4F4F5] uppercase tracking-wider">
              Import & Analyze New Stream
            </span>
          </div>
          <button onClick={onClose} className="p-1 text-[#8E8E93] hover:text-[#F4F4F5]">
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Tab switch */}
        <div className="p-4 space-y-4">
          <div className="grid grid-cols-2 bg-[#18181B] p-0.5 rounded-lg border border-[rgba(255,255,255,0.05)]">
            <button
              onClick={() => setTab('youtube')}
              className={`flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold rounded transition-colors ${
                tab === 'youtube' ? 'bg-[#202024] text-[#F4F4F5]' : 'text-[#8E8E93]'
              }`}
            >
              <Youtube className="w-4 h-4 text-[#EF4444]" />
              <span>YouTube VOD / Stream</span>
            </button>
            <button
              onClick={() => setTab('upload')}
              className={`flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold rounded transition-colors ${
                tab === 'upload' ? 'bg-[#202024] text-[#F4F4F5]' : 'text-[#8E8E93]'
              }`}
            >
              <Upload className="w-4 h-4 text-[#38BDF8]" />
              <span>Upload Local MP4</span>
            </button>
          </div>

          <form onSubmit={handleSubmit} className="space-y-3.5">
            {tab === 'youtube' ? (
              <div className="space-y-1">
                <label className="text-[11px] font-semibold text-[#8E8E93]">
                  YouTube Video / Livestream URL
                </label>
                <input
                  type="text"
                  value={youtubeUrl}
                  onChange={(e) => setYoutubeUrl(e.target.value)}
                  placeholder="https://www.youtube.com/watch?v=..."
                  className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-3 py-2 rounded-lg border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
                  required
                />
              </div>
            ) : (
              <div className="space-y-1">
                <label className="text-[11px] font-semibold text-[#8E8E93]">
                  Select Local MP4 File
                </label>
                <input
                  type="file"
                  accept="video/mp4,video/webm"
                  onChange={handleFileUpload}
                  className="w-full text-xs text-[#8E8E93] file:mr-3 file:py-1.5 file:px-3 file:rounded-md file:border-0 file:text-xs file:font-semibold file:bg-[#18181B] file:text-[#F4F4F5] hover:file:bg-[#202024] cursor-pointer"
                />
                {isUploading && (
                  <div className="text-xs text-[#F59E0B] flex items-center gap-1 pt-1 font-mono">
                    <Loader2 className="w-3.5 h-3.5 animate-spin" /> Uploading to server...
                  </div>
                )}
                {uploadedPath && (
                  <div className="text-[11px] text-[#10B981] font-mono pt-1">
                    Uploaded: {uploadedPath}
                  </div>
                )}
              </div>
            )}

            {/* Streamer Selector */}
            <div className="space-y-1">
              <label className="text-[11px] font-semibold text-[#8E8E93]">Streamer Profile</label>
              <select
                value={streamer}
                onChange={(e) => setStreamer(e.target.value)}
                className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-3 py-2 rounded-lg border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
              >
                {KNOWN_STREAMERS.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </div>

            {/* Preset Selector */}
            <div className="space-y-1">
              <label className="text-[11px] font-semibold text-[#8E8E93]">Initial Style Preset</label>
              <select
                value={selectedPreset}
                onChange={(e) => setSelectedPreset(e.target.value)}
                className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-3 py-2 rounded-lg border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
              >
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} ({p.id})
                  </option>
                ))}
              </select>
            </div>

            {/* Hook text */}
            <div className="space-y-1">
              <label className="text-[11px] font-semibold text-[#8E8E93]">
                Custom Hook Tag (Optional)
              </label>
              <input
                type="text"
                value={hookText}
                onChange={(e) => setHookText(e.target.value)}
                placeholder="e.g. INSANE MOMENT 💀"
                className="w-full bg-[#18181B] text-xs text-[#F4F4F5] px-3 py-2 rounded-lg border border-[rgba(255,255,255,0.08)] focus:border-[#F59E0B] outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={isStarting || isUploading || (tab === 'youtube' ? !youtubeUrl : !uploadedPath)}
              className="w-full mt-2 py-2.5 bg-[#F59E0B] hover:bg-[#D97706] text-[#09090B] font-bold text-xs rounded-lg shadow-md transition-colors disabled:opacity-40 disabled:hover:bg-[#F59E0B] flex items-center justify-center gap-1.5"
            >
              {isStarting ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  <span>Launching Autonomous Pipeline...</span>
                </>
              ) : (
                <>
                  <Sparkles className="w-4 h-4" />
                  <span>Analyze & Generate Vertical Short</span>
                </>
              )}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
};
