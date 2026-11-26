import React, { useEffect, useState } from 'react';
import { Check, HardDrive, Key, Loader2, Mic, Save, Upload, X } from 'lucide-react';
import { getGlossary, getSettings, updateSettings, uploadMedia } from '../api';
import { StudioSettingsResponse } from '../types';

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSaved: (updated: StudioSettingsResponse) => void;
}

export const SettingsModal: React.FC<SettingsModalProps> = ({ isOpen, onClose, onSaved }) => {
  const [data, setData] = useState<StudioSettingsResponse | null>(null);
  const [glossary, setGlossary] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploadingVoice, setUploadingVoice] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);

  const [cookieBrowser, setCookieBrowser] = useState('none');
  const [wordsToAvoid, setWordsToAvoid] = useState('');
  const [ttsEngine, setTtsEngine] = useState('qwen3');
  const [voiceRef, setVoiceRef] = useState('assets/voices/narrator.wav');
  const [voiceRefText, setVoiceRefText] = useState('assets/voices/narrator.txt');
  const [qwenModel, setQwenModel] = useState('1.7b');
  const [llmProvider, setLlmProvider] = useState('auto');

  const [geminiKey, setGeminiKey] = useState('');
  const [groqKey, setGroqKey] = useState('');
  const [ollamaUrl, setOllamaUrl] = useState('http://127.0.0.1:11434');
  const [ollamaModel, setOllamaModel] = useState('llama3.1');

  useEffect(() => {
    if (!isOpen) return;
    setLoading(true);
    setErrMsg(null);
    Promise.all([getSettings(), getGlossary()])
      .then(([res, gl]) => {
        setData(res);
        setGlossary(gl);
        setCookieBrowser(res.settings.default_cookie_browser || 'none');
        setWordsToAvoid(res.settings.words_to_avoid || '');
        setTtsEngine(res.settings.default_tts_engine || 'qwen3');
        setVoiceRef(res.settings.default_voice_ref || 'assets/voices/narrator.wav');
        setVoiceRefText(res.settings.default_voice_ref_text || 'assets/voices/narrator.txt');
        setQwenModel(res.settings.default_qwen_model || '1.7b');
        setLlmProvider(res.settings.default_llm_provider || 'auto');
        setGeminiKey('');
        setGroqKey('');
        setOllamaUrl(res.env.OLLAMA_BASE_URL || 'http://127.0.0.1:11434');
        setOllamaModel(res.env.OLLAMA_MODEL || 'llama3.1');
      })
      .catch((e) => setErrMsg(e?.message || 'Failed loading settings'))
      .finally(() => setLoading(false));
  }, [isOpen]);

  if (!isOpen) return null;

  const handleVoiceUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadingVoice(true);
    setErrMsg(null);
    try {
      const res = await uploadMedia(file, 'voice');
      setVoiceRef(`assets/voices/${res.filename}`);
      setToast(`Uploaded voice reference: ${res.filename}`);
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed uploading voice WAV');
    } finally {
      setUploadingVoice(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setErrMsg(null);
    setToast(null);
    try {
      const payload: Record<string, any> = {
        default_cookie_browser: cookieBrowser,
        words_to_avoid: wordsToAvoid,
        default_tts_engine: ttsEngine,
        default_voice_ref: voiceRef,
        default_voice_ref_text: voiceRefText,
        default_qwen_model: qwenModel,
        default_llm_provider: llmProvider,
        OLLAMA_BASE_URL: ollamaUrl,
        OLLAMA_MODEL: ollamaModel,
      };
      if (geminiKey.trim()) payload.GEMINI_API_KEY = geminiKey.trim();
      if (groqKey.trim()) payload.GROQ_API_KEY = groqKey.trim();

      const updated = await updateSettings(payload);
      setData(updated);
      setGeminiKey('');
      setGroqKey('');
      onSaved(updated);
      setToast('Settings saved cleanly.');
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed saving settings');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-md flex items-center justify-center p-4">
      <div className="w-full max-w-2xl max-h-[88vh] rounded-2xl bg-[#111114] border border-white/[0.12] flex flex-col overflow-hidden shadow-2xl">
        <div className="px-5 py-4 border-b border-white/[0.08] flex items-center justify-between bg-white/[0.015]">
          <span className="font-semibold text-sm tracking-tight text-white">Studio Settings & Environment</span>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-white/10 text-zinc-400 hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSave} className="flex-1 overflow-y-auto p-5 space-y-5 text-xs">
          {loading && (
            <div className="flex items-center gap-2 text-zinc-400">
              <Loader2 className="w-4 h-4 animate-spin" />
              Loading settings...
            </div>
          )}

          {toast && (
            <div className="p-2.5 rounded-xl bg-emerald-500/15 border border-emerald-500/40 text-emerald-200 flex items-center gap-2">
              <Check className="w-4 h-4" />
              {toast}
            </div>
          )}
          {errMsg && (
            <div className="p-2.5 rounded-xl bg-red-500/15 border border-red-500/40 text-red-200">
              {errMsg}
            </div>
          )}

          {/* LLM Keys (.env masked) */}
          <section className="space-y-2.5">
            <div className="flex items-center gap-2 font-semibold text-zinc-200 uppercase tracking-wider text-[11px]">
              <Key className="w-3.5 h-3.5 text-amber-400" />
              LLM Providers (.env masked)
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-zinc-400 mb-1">
                  Gemini API Key{' '}
                  {data?.env?.GEMINI_API_KEY?.set && (
                    <span className="font-mono text-emerald-400">({data.env.GEMINI_API_KEY.masked})</span>
                  )}
                </label>
                <input
                  type="password"
                  value={geminiKey}
                  onChange={(e) => setGeminiKey(e.target.value)}
                  placeholder="Enter new key to update (blank keeps current)"
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                />
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">
                  Groq API Key{' '}
                  {data?.env?.GROQ_API_KEY?.set && (
                    <span className="font-mono text-emerald-400">({data.env.GROQ_API_KEY.masked})</span>
                  )}
                </label>
                <input
                  type="password"
                  value={groqKey}
                  onChange={(e) => setGroqKey(e.target.value)}
                  placeholder="Enter new key to update"
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                />
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Ollama Base URL</label>
                <input
                  type="text"
                  value={ollamaUrl}
                  onChange={(e) => setOllamaUrl(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                />
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Preferred LLM Provider / Ollama Model</label>
                <div className="flex gap-2">
                  <select
                    value={llmProvider}
                    onChange={(e) => setLlmProvider(e.target.value)}
                    className="w-28 px-2 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  >
                    <option value="auto">Auto</option>
                    <option value="gemini">Gemini</option>
                    <option value="groq">Groq</option>
                    <option value="ollama">Ollama</option>
                  </select>
                  <input
                    type="text"
                    value={ollamaModel}
                    onChange={(e) => setOllamaModel(e.target.value)}
                    className="flex-1 px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  />
                </div>
              </div>
            </div>
          </section>

          {/* Qwen3-TTS Voice Reference */}
          <section className="space-y-2.5 pt-3 border-t border-white/10">
            <div className="flex items-center gap-2 font-semibold text-zinc-200 uppercase tracking-wider text-[11px]">
              <Mic className="w-3.5 h-3.5 text-amber-400" />
              Qwen3-TTS & Voice Reference
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-zinc-400 mb-1">Default TTS Engine & Model</label>
                <div className="flex gap-2">
                  <select
                    value={ttsEngine}
                    onChange={(e) => setTtsEngine(e.target.value)}
                    className="flex-1 px-2.5 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  >
                    <option value="qwen3">Qwen3-TTS (D: CUDA)</option>
                    <option value="kokoro">Kokoro TTS</option>
                    <option value="dry_run">Dry Run</option>
                  </select>
                  <select
                    value={qwenModel}
                    onChange={(e) => setQwenModel(e.target.value)}
                    className="w-24 px-2 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                  >
                    <option value="1.7b">1.7B</option>
                    <option value="0.6b">0.6B</option>
                  </select>
                </div>
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Upload Voice Reference (.wav / .txt)</label>
                <label className="w-full inline-flex items-center justify-center gap-2 px-3 py-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 cursor-pointer text-zinc-200">
                  {uploadingVoice ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5 text-amber-400" />}
                  <span>{uploadingVoice ? 'Uploading...' : 'Upload Voice File to assets/voices/'}</span>
                  <input type="file" accept=".wav,.mp3,.txt" onChange={handleVoiceUpload} className="hidden" />
                </label>
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Reference Audio Path</label>
                <input
                  type="text"
                  value={voiceRef}
                  onChange={(e) => setVoiceRef(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white font-mono"
                />
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Reference Transcript Path (.txt)</label>
                <input
                  type="text"
                  value={voiceRefText}
                  onChange={(e) => setVoiceRefText(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white font-mono"
                />
              </div>
            </div>
          </section>

          {/* Ingestion & Moderation Defaults */}
          <section className="space-y-2.5 pt-3 border-t border-white/10">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-zinc-400 mb-1">Default Cookie Browser</label>
                <select
                  value={cookieBrowser}
                  onChange={(e) => setCookieBrowser(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                >
                  <option value="none">None / cookies.txt</option>
                  <option value="chrome">Chrome</option>
                  <option value="edge">Edge</option>
                  <option value="firefox">Firefox</option>
                  <option value="brave">Brave</option>
                </select>
              </div>
              <div>
                <label className="block text-zinc-400 mb-1">Default Words to Avoid</label>
                <input
                  type="text"
                  value={wordsToAvoid}
                  onChange={(e) => setWordsToAvoid(e.target.value)}
                  placeholder="comma-separated filter list"
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                />
              </div>
            </div>
          </section>

          {/* Storage Paths (F: / D:) + Permanent Glossary Summary */}
          <section className="space-y-2 pt-3 border-t border-white/10">
            <div className="flex items-center gap-2 font-semibold text-zinc-200 uppercase tracking-wider text-[11px]">
              <HardDrive className="w-3.5 h-3.5 text-amber-400" />
              Storage & Cache Paths ({Object.keys(glossary).length} permanent glossary rules)
            </div>
            <div className="p-3 rounded-xl bg-black/50 border border-white/10 font-mono text-[11px] text-zinc-300 space-y-1">
              <div>Shorts: {data?.storage?.output_shorts || 'F:\\ClipHavoc\\output\\shorts'}</div>
              <div>Temp/SQLite: {data?.storage?.output_tmp || 'F:\\ClipHavoc\\output\\tmp'}</div>
              <div>Qwen Python: {data?.storage?.qwen_python || 'D:\\tools\\qwen-tts-env\\.venv\\Scripts\\python.exe'}</div>
              <div>
                F: Free: {data?.storage?.disk?.['F:']?.free_gb ?? '--'} GB | D: Free:{' '}
                {data?.storage?.disk?.['D:']?.free_gb ?? '--'} GB
              </div>
            </div>
          </section>

          <div className="flex items-center justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-xl bg-white/5 hover:bg-white/10 text-zinc-300 font-medium"
            >
              Close
            </button>
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black font-bold"
            >
              {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
              Save Settings
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
