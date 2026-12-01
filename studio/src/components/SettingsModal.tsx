import React, { useEffect, useState } from 'react';
import { Check, HardDrive, Key, Loader2, Mic, Save, Trash2, Upload, X } from 'lucide-react';
import { getGlossary, getSettings, updateSettings, uploadMedia } from '../api';
import { StudioSettingsResponse } from '../types';

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSaved: (updated: StudioSettingsResponse) => void;
}

const SECRET_KEYS = ['GEMINI_API_KEY', 'GROQ_API_KEY', 'OPENAI_API_KEY', 'YOUTUBE_API_KEY'] as const;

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
  const [openaiKey, setOpenaiKey] = useState('');
  const [youtubeKey, setYoutubeKey] = useState('');
  const [clearKeys, setClearKeys] = useState<Record<string, boolean>>({});
  const [ollamaUrl, setOllamaUrl] = useState('http://127.0.0.1:11434');
  const [ollamaModel, setOllamaModel] = useState('llama3.1');
  const [directorModel, setDirectorModel] = useState('gemini-3.5-flash-lite');

  useEffect(() => {
    if (!isOpen) return;
    setLoading(true);
    setErrMsg(null);
    setToast(null);
    setClearKeys({});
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
        setOpenaiKey('');
        setYoutubeKey('');
        setOllamaUrl(res.env.OLLAMA_BASE_URL || 'http://127.0.0.1:11434');
        setOllamaModel(res.env.OLLAMA_MODEL || 'llama3.1');
        setDirectorModel(res.env.DIRECTOR_MODEL || 'gemini-3.5-flash-lite');
      })
      .catch((e) => setErrMsg(e?.message || 'Failed loading settings'))
      .finally(() => setLoading(false));
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose]);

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

  const toggleClearKey = (keyName: (typeof SECRET_KEYS)[number], setter: (v: string) => void) => {
    setClearKeys((prev) => {
      const nextVal = !prev[keyName];
      if (nextVal) setter('');
      return { ...prev, [keyName]: nextVal };
    });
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
        DIRECTOR_MODEL: directorModel,
      };
      if (geminiKey.trim()) payload.GEMINI_API_KEY = geminiKey.trim();
      if (groqKey.trim()) payload.GROQ_API_KEY = groqKey.trim();
      if (openaiKey.trim()) payload.OPENAI_API_KEY = openaiKey.trim();
      if (youtubeKey.trim()) payload.YOUTUBE_API_KEY = youtubeKey.trim();

      const toClear = SECRET_KEYS.filter((k) => clearKeys[k] && !payload[k]);
      if (toClear.length > 0) {
        payload.clear_keys = toClear;
      }

      const updated = await updateSettings(payload);
      setData(updated);
      setGeminiKey('');
      setGroqKey('');
      setOpenaiKey('');
      setYoutubeKey('');
      setClearKeys({});
      onSaved(updated);
      setToast('Settings saved cleanly.');
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed saving settings');
    } finally {
      setSaving(false);
    }
  };

  const renderSecretField = (
    keyName: (typeof SECRET_KEYS)[number],
    label: string,
    value: string,
    setter: (v: string) => void,
    placeholder: string
  ) => {
    const info = data?.env?.[keyName];
    const markedClear = Boolean(clearKeys[keyName]);
    return (
      <div>
        <div className="flex items-center justify-between gap-2 mb-1">
          <label className="text-zinc-400">
            {label}{' '}
            {info?.set && !markedClear && (
              <span className="font-mono text-emerald-400">({info.masked})</span>
            )}
            {markedClear && (
              <span className="font-mono text-red-400">(will clear on save)</span>
            )}
          </label>
          {(info?.set || markedClear) && (
            <button
              type="button"
              onClick={() => toggleClearKey(keyName, setter)}
              className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold border transition ${
                markedClear
                  ? 'bg-zinc-800 border-white/15 text-zinc-200 hover:bg-zinc-700'
                  : 'bg-red-500/10 border-red-500/30 text-red-300 hover:bg-red-500/20'
              }`}
            >
              <Trash2 className="w-2.5 h-2.5" />
              {markedClear ? 'Undo' : 'Clear'}
            </button>
          )}
        </div>
        <input
          type="password"
          value={value}
          onChange={(e) => {
            const v = e.target.value;
            setter(v);
            if (v.trim() && clearKeys[keyName]) {
              setClearKeys((prev) => ({ ...prev, [keyName]: false }));
            }
          }}
          placeholder={markedClear ? 'Key marked for removal on save' : placeholder}
          className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
        />
      </div>
    );
  };

  const wsDrive = data?.storage?.workspace_drive || Object.keys(data?.storage?.disk || {})[0] || 'Disk';
  const wsFreeGb = data?.storage?.workspace_free_gb ?? data?.storage?.disk?.[wsDrive]?.free_gb;
  const cacheDrive = data?.storage?.cache_drive;
  const cacheFreeGb = data?.storage?.cache_free_gb ?? (cacheDrive ? data?.storage?.disk?.[cacheDrive]?.free_gb : undefined);

  return (
    <div
      className="fixed inset-0 z-50 bg-black/80 backdrop-blur-md flex items-center justify-center p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-2xl max-h-[88vh] rounded-2xl bg-[#111114] border border-white/[0.12] flex flex-col overflow-hidden shadow-2xl">
        <div className="shrink-0 px-5 py-4 border-b border-white/[0.08] flex items-center justify-between bg-white/[0.015]">
          <span className="font-semibold text-sm tracking-tight text-white">Studio Settings & Environment</span>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close settings"
            className="p-1.5 rounded-lg hover:bg-white/10 text-zinc-400 hover:text-white"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form
          id="studio-settings-form"
          onSubmit={handleSave}
          className="flex-1 min-h-0 overflow-y-auto p-5 space-y-5 text-xs"
        >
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

          {/* API & LLM Keys (.env masked) */}
          <section className="space-y-2.5">
            <div className="flex items-center gap-2 font-semibold text-zinc-200 uppercase tracking-wider text-[11px]">
              <Key className="w-3.5 h-3.5 text-amber-400" />
              API & LLM Providers (.env masked)
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {renderSecretField('GEMINI_API_KEY', 'Gemini API Key', geminiKey, setGeminiKey, 'Enter new key (blank keeps current)')}
              {renderSecretField('GROQ_API_KEY', 'Groq API Key', groqKey, setGroqKey, 'Enter new key to update')}
              {renderSecretField('OPENAI_API_KEY', 'OpenAI API Key', openaiKey, setOpenaiKey, 'sk-... (optional failover)')}
              {renderSecretField('YOUTUBE_API_KEY', 'YouTube Data API Key', youtubeKey, setYoutubeKey, 'Optional for Live Radar / search')}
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
                    <option value="openai">OpenAI</option>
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
              <div>
                <label className="block text-zinc-400 mb-1">Gemini Model (DIRECTOR_MODEL)</label>
                <select
                  value={directorModel}
                  onChange={(e) => setDirectorModel(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/10 text-white"
                >
                  <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite (Default)</option>
                  <option value="gemini-3.8-flash">gemini-3.8-flash</option>
                  <option value="gemini-flash-latest">gemini-flash-latest</option>
                  {directorModel &&
                    !['gemini-3.5-flash-lite', 'gemini-3.8-flash', 'gemini-flash-latest'].includes(directorModel) && (
                      <option value={directorModel}>{directorModel}</option>
                    )}
                </select>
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
                    <option value="qwen3">Qwen3-TTS (CUDA / Local)</option>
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

          {/* Dynamic Storage Paths + Permanent Glossary Summary */}
          <section className="space-y-2 pt-3 border-t border-white/10">
            <div className="flex items-center gap-2 font-semibold text-zinc-200 uppercase tracking-wider text-[11px]">
              <HardDrive className="w-3.5 h-3.5 text-amber-400" />
              Storage & Cache Paths ({Object.keys(glossary).length} permanent glossary rules)
            </div>
            <div className="p-3 rounded-xl bg-black/50 border border-white/10 font-mono text-[11px] text-zinc-300 space-y-1 break-all">
              <div>Shorts: {data?.storage?.output_shorts || '--'}</div>
              <div>Temp/SQLite: {data?.storage?.output_tmp || '--'}</div>
              <div>AI Cache: {data?.storage?.ai_cache || data?.storage?.d_cache || '--'}</div>
              <div>Qwen Python: {data?.storage?.qwen_python || 'Unconfigured (optional)'}</div>
              <div>
                {wsDrive} Free: {typeof wsFreeGb === 'number' ? wsFreeGb.toFixed(1) : '--'} GB
                {cacheDrive && cacheDrive !== wsDrive
                  ? ` | ${cacheDrive} Free: ${typeof cacheFreeGb === 'number' ? cacheFreeGb.toFixed(1) : '--'} GB`
                  : ''}
              </div>
            </div>
          </section>
        </form>

        {/* Fixed Modal Footer outside scroll container */}
        <div className="shrink-0 px-5 py-3.5 border-t border-white/[0.08] bg-[#111114] flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-2 rounded-xl bg-white/5 hover:bg-white/10 text-zinc-300 text-xs font-medium transition"
          >
            Close
          </button>
          <button
            type="submit"
            form="studio-settings-form"
            disabled={saving}
            className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black text-xs font-bold transition disabled:opacity-60"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
            Save Settings
          </button>
        </div>
      </div>
    </div>
  );
};
