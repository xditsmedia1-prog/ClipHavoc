import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Calendar,
  CheckCircle2,
  Clock,
  ExternalLink,
  Instagram,
  Loader2,
  RefreshCw,
  RotateCcw,
  Send,
  Settings2,
  ShieldCheck,
  Webhook,
  X,
  XCircle,
  Youtube,
} from 'lucide-react';
import {
  cancelPublishJob,
  enqueuePublishJobs,
  getClip,
  getPublishAccounts,
  getPublishQueue,
  getYouTubeOAuthUrl,
  retryPublishJob,
  savePublishAccountConfig,
  testPublishAccount,
} from '../api';
import {
  ClipSummary,
  PublishAccountInfo,
  PublishJobRecord,
  PublishPlatformId,
  PublishQueueResponse,
} from '../types';
import CountUp from './CountUp';
import SpotlightCard from './SpotlightCard';

interface PublishPortalViewProps {
  clips: ClipSummary[];
  initialClipId?: string;
  onScheduledCountChange?: (count: number) => void;
}

const PLATFORM_META: Record<
  PublishPlatformId,
  { name: string; icon: React.ReactNode; badgeClass: string }
> = {
  youtube: {
    name: 'YouTube Shorts',
    icon: <Youtube className="w-4 h-4 text-red-400" />,
    badgeClass: 'bg-red-500/15 text-red-300 border-red-500/35',
  },
  instagram: {
    name: 'Instagram Reels',
    icon: <Instagram className="w-4 h-4 text-pink-400" />,
    badgeClass: 'bg-pink-500/15 text-pink-300 border-pink-500/35',
  },
  webhook: {
    name: 'Multi-Platform Webhook',
    icon: <Webhook className="w-4 h-4 text-sky-400" />,
    badgeClass: 'bg-sky-500/15 text-sky-300 border-sky-500/35',
  },
};

const statusPillClass = (status: PublishJobRecord['status']) => {
  switch (status) {
    case 'published':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'dry_run_ok':
      return 'bg-teal-500/15 text-teal-300 border-teal-500/40';
    case 'uploading':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    case 'scheduled':
      return 'bg-sky-500/15 text-sky-300 border-sky-500/40';
    case 'draft':
      return 'bg-zinc-500/15 text-zinc-300 border-zinc-500/40';
    case 'canceled':
      return 'bg-zinc-600/15 text-zinc-400 border-zinc-600/40';
    default:
      return 'bg-red-500/15 text-red-300 border-red-500/40';
  }
};

export const PublishPortalView: React.FC<PublishPortalViewProps> = ({
  clips,
  initialClipId,
  onScheduledCountChange,
}) => {
  const exportedClips = useMemo(() => clips.filter((c) => c.has_mp4), [clips]);

  const [accounts, setAccounts] = useState<Record<PublishPlatformId, PublishAccountInfo> | null>(null);
  const [oauthCallbackUrl, setOauthCallbackUrl] = useState<string>('');
  const [queueData, setQueueData] = useState<PublishQueueResponse | null>(null);

  const [selectedClipId, setSelectedClipId] = useState<string>('');
  const [selectedPlatforms, setSelectedPlatforms] = useState<PublishPlatformId[]>(['youtube']);
  const [title, setTitle] = useState('');
  const [caption, setCaption] = useState('');
  const [hashtagsText, setHashtagsText] = useState('#Gaming #Shorts');
  const [tagsText, setTagsText] = useState('Gaming, Shorts');
  const [visibility, setVisibility] = useState<'public' | 'unlisted' | 'private'>('private');
  const [includeShortsTag, setIncludeShortsTag] = useState(true);
  const [publishMode, setPublishMode] = useState<'now' | 'schedule' | 'draft'>('now');
  const [scheduledLocal, setScheduledLocal] = useState<string>('');
  const [minutesBetweenPosts, setMinutesBetweenPosts] = useState<number>(30);
  const [dailyPostLimit, setDailyPostLimit] = useState<number>(5);
  const [dryRun, setDryRun] = useState<boolean>(false);

  const [submitting, setSubmitting] = useState(false);
  const [testingPlatform, setTestingPlatform] = useState<PublishPlatformId | null>(null);
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; message: string }>>({});
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusToast, setStatusToast] = useState<string | null>(null);

  // Platform Configuration Drawer/Modal
  const [configPlatform, setConfigPlatform] = useState<PublishPlatformId | null>(null);
  const [cfgClientId, setCfgClientId] = useState('');
  const [cfgClientSecret, setCfgClientSecret] = useState('');
  const [cfgIgUserId, setCfgIgUserId] = useState('');
  const [cfgIgToken, setCfgIgToken] = useState('');
  const [cfgWebhookUrl, setCfgWebhookUrl] = useState('');
  const [cfgWebhookToken, setCfgWebhookToken] = useState('');
  const [cfgWebhookMode, setCfgWebhookMode] = useState<'multipart' | 'json'>('multipart');
  const [savingConfig, setSavingConfig] = useState(false);
  const lastAppliedInitialRef = useRef<string>('');

  const loadAll = useCallback(async () => {
    try {
      const [accRes, qRes] = await Promise.all([getPublishAccounts(), getPublishQueue(100)]);
      setAccounts(accRes.accounts);
      setOauthCallbackUrl(accRes.oauth_callback_url);
      setQueueData(qRes);
      if (onScheduledCountChange) {
        onScheduledCountChange(qRes.scheduled_count || 0);
      }
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed loading publish portal state');
    }
  }, [onScheduledCountChange]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  // Listen for OAuth popup completion
  useEffect(() => {
    const onMsg = (evt: MessageEvent) => {
      if (evt.data?.type === 'cliphavoc_yt_connected') {
        loadAll();
        setStatusToast('YouTube OAuth connected!');
      }
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }, [loadAll]);

  // Pre-select clip from props once per initialClipId change, without snapping back user dropdown edits
  useEffect(() => {
    if (
      initialClipId &&
      initialClipId !== lastAppliedInitialRef.current &&
      exportedClips.some((c) => c.id === initialClipId)
    ) {
      lastAppliedInitialRef.current = initialClipId;
      setSelectedClipId(initialClipId);
    } else if (!initialClipId) {
      lastAppliedInitialRef.current = '';
    }
  }, [initialClipId, exportedClips]);

  // Keep selectedClipId valid if clips are added or deleted
  useEffect(() => {
    if (exportedClips.length === 0) {
      if (selectedClipId) setSelectedClipId('');
      setTitle('');
      setCaption('');
      return;
    }
    if (!selectedClipId || !exportedClips.some((c) => c.id === selectedClipId)) {
      setSelectedClipId(exportedClips[0].id);
    }
  }, [exportedClips, selectedClipId]);

  // Auto-fill title, caption & hashtags from selected clip's manifest.json
  useEffect(() => {
    if (!selectedClipId) return;
    const ac = new AbortController();
    getClip(selectedClipId, ac.signal)
      .then((detail) => {
        if (ac.signal.aborted || !detail.available || !detail.manifest) return;
        const m = detail.manifest;
        const sum = detail.summary;
        const autoTitle = (m.hookCard?.text || sum?.title || selectedClipId).trim();
        const wordsPreview = (m.words || [])
          .slice(0, 20)
          .map((w) => w.text || w.word || '')
          .join(' ')
          .trim();
        const gameTag = (m.gameBadge || sum?.game_badge || 'Gaming').replace(/[^a-zA-Z0-9]/g, '');
        setTitle(autoTitle);
        setCaption(wordsPreview ? `${autoTitle}\n\n${wordsPreview}` : autoTitle);
        setHashtagsText(`#Gaming #${gameTag || 'Gameplay'} #Shorts`);
        setTagsText(['Gaming', gameTag || 'Gameplay', 'Shorts'].join(', '));
      })
      .catch(() => {});
    return () => ac.abort();
  }, [selectedClipId]);

  // Poll queue every 5s when jobs are actively scheduled/uploading
  useEffect(() => {
    const active = (queueData?.jobs || []).some(
      (j) => j.status === 'scheduled' || j.status === 'uploading'
    );
    if (!active) return;
    const t = setInterval(loadAll, 5000);
    return () => clearInterval(t);
  }, [queueData, loadAll]);

  const togglePlatform = (plat: PublishPlatformId) => {
    setSelectedPlatforms((prev) =>
      prev.includes(plat) ? prev.filter((p) => p !== plat) : [...prev, plat]
    );
  };

  const handleOpenConfig = (plat: PublishPlatformId) => {
    setConfigPlatform(plat);
    setCfgClientId('');
    setCfgClientSecret('');
    setCfgIgUserId('');
    setCfgIgToken('');
    setCfgWebhookUrl(accounts?.webhook?.fields?.webhook_url || '');
    setCfgWebhookToken('');
    setCfgWebhookMode(
      (accounts?.webhook?.fields?.send_mode as 'multipart' | 'json') || 'multipart'
    );
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!configPlatform) return;
    setSavingConfig(true);
    setErrorMsg(null);
    try {
      const payload: Record<string, any> = {};
      if (configPlatform === 'youtube') {
        if (cfgClientId.trim()) payload.GOOGLE_CLIENT_ID = cfgClientId.trim();
        if (cfgClientSecret.trim()) payload.GOOGLE_CLIENT_SECRET = cfgClientSecret.trim();
      } else if (configPlatform === 'instagram') {
        if (cfgIgUserId.trim()) payload.IG_USER_ID = cfgIgUserId.trim();
        if (cfgIgToken.trim()) payload.IG_ACCESS_TOKEN = cfgIgToken.trim();
      } else if (configPlatform === 'webhook') {
        if (cfgWebhookUrl.trim()) payload.webhook_url = cfgWebhookUrl.trim();
        if (cfgWebhookToken.trim()) payload.webhook_token = cfgWebhookToken.trim();
        payload.send_mode = cfgWebhookMode;
      }
      const res = await savePublishAccountConfig(configPlatform, payload);
      setAccounts(res.accounts);
      setStatusToast(`Saved ${PLATFORM_META[configPlatform].name} configuration.`);
      setConfigPlatform(null);
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed saving platform config');
    } finally {
      setSavingConfig(false);
    }
  };

  const handleYouTubeOAuth = async () => {
    setErrorMsg(null);
    try {
      const res = await getYouTubeOAuthUrl();
      window.open(res.auth_url, 'cliphavoc_yt_oauth', 'width=540,height=680');
    } catch (err: any) {
      setErrorMsg(err?.message || 'Could not start YouTube OAuth flow');
    }
  };

  const handleTestConnection = async (plat: PublishPlatformId) => {
    setTestingPlatform(plat);
    setErrorMsg(null);
    try {
      const res = await testPublishAccount(plat);
      setTestResults((prev) => ({
        ...prev,
        [plat]: { ok: res.ok, message: res.message },
      }));
      loadAll();
    } catch (err: any) {
      setTestResults((prev) => ({
        ...prev,
        [plat]: { ok: false, message: err?.message || 'Connection test failed' },
      }));
    } finally {
      setTestingPlatform(null);
    }
  };

  const handleSubmitPublish = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedClipId) {
      setErrorMsg('Select an exported clip with an MP4 first.');
      return;
    }
    if (selectedPlatforms.length === 0) {
      setErrorMsg('Select at least one target platform.');
      return;
    }
    if (publishMode === 'schedule' && !scheduledLocal) {
      setErrorMsg('Pick a local date/time for scheduled publishing.');
      return;
    }

    setSubmitting(true);
    setErrorMsg(null);
    setStatusToast(null);
    try {
      const hashtags = hashtagsText
        .split(/[\s,]+/)
        .map((s) => s.replace(/^#/, '').trim())
        .filter(Boolean);
      const tags = tagsText
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);

      const schedEpoch =
        publishMode === 'schedule' && scheduledLocal
          ? Math.floor(new Date(scheduledLocal).getTime() / 1000)
          : null;

      const res = await enqueuePublishJobs({
        clip_id: selectedClipId,
        platforms: selectedPlatforms,
        title: title.trim() || selectedClipId,
        caption: caption.trim(),
        tags,
        hashtags,
        visibility,
        include_shorts_tag: includeShortsTag,
        mode: publishMode,
        scheduled_at: schedEpoch,
        publish_at_iso:
          publishMode === 'schedule' && scheduledLocal
            ? new Date(scheduledLocal).toISOString()
            : null,
        minutes_between_posts: minutesBetweenPosts,
        daily_post_limit: dailyPostLimit,
        dry_run: dryRun,
      });
      setStatusToast(
        `Queued ${res.count} publish job${res.count > 1 ? 's' : ''} (${publishMode.toUpperCase()}${
          dryRun ? ' • DRY RUN' : ''
        }).`
      );
      await loadAll();
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed queuing publish job');
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancel = async (id: string) => {
    try {
      await cancelPublishJob(id);
      await loadAll();
    } catch (err: any) {
      setErrorMsg(err?.message || 'Cancel failed');
    }
  };

  const handleRetry = async (id: string) => {
    try {
      await retryPublishJob(id);
      await loadAll();
    } catch (err: any) {
      setErrorMsg(err?.message || 'Retry failed');
    }
  };

  const jobs = queueData?.jobs || [];

  return (
    <div className="h-full overflow-y-auto p-6 space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-white flex items-center gap-2">
            <Send className="w-5 h-5 text-amber-400" />
            Multi-Platform Publish Portal
          </h1>
          <p className="text-xs text-zinc-400 mt-0.5">
            Local-only OAuth tokens (`output/tmp/tokens/`) • Scheduled upload queue with rate-limit spacing & daily caps • Publish only content you own or have explicit creator rights to upload.
          </p>
        </div>
        <button
          type="button"
          onClick={loadAll}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs text-zinc-200"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Refresh Queue
        </button>
      </div>

      {errorMsg && (
        <div className="p-3 rounded-xl bg-red-500/15 border border-red-500/40 text-xs text-red-200 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}
      {statusToast && (
        <div className="p-3 rounded-xl bg-emerald-500/15 border border-emerald-500/40 text-xs text-emerald-200 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{statusToast}</span>
        </div>
      )}

      {/* 1. Connected Platforms Strip */}
      <section className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {(['youtube', 'instagram', 'webhook'] as PublishPlatformId[]).map((plat) => {
          const acc = accounts?.[plat];
          const meta = PLATFORM_META[plat];
          const testRes = testResults[plat];
          const todayCount = queueData?.published_24h?.[plat] ?? 0;

          return (
            <SpotlightCard
              key={plat}
              intensity={0.07}
              borderGlow={0.45}
              spotlightColor={
                plat === 'youtube'
                  ? 'rgba(239, 68, 68, 0.7)'
                  : plat === 'instagram'
                  ? 'rgba(236, 72, 153, 0.7)'
                  : 'rgba(56, 189, 248, 0.7)'
              }
              className="p-4 space-y-3 flex flex-col justify-between"
            >
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 font-semibold text-sm text-white">
                    {meta.icon}
                    <span>{meta.name}</span>
                  </div>
                  <span
                    className={`shrink-0 whitespace-nowrap px-2 py-0.5 rounded-full text-[10px] font-bold border uppercase ${
                      acc?.connected
                        ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'
                        : acc?.configured
                        ? 'bg-amber-500/15 text-amber-300 border-amber-500/40'
                        : 'bg-zinc-500/15 text-zinc-400 border-zinc-500/40'
                    }`}
                  >
                    {acc?.connected ? 'Connected' : acc?.configured ? 'Needs Auth' : 'Not Configured'}
                  </span>
                </div>

                <div className="text-[11px] text-zinc-400 truncate">
                  {plat === 'youtube' &&
                    (acc?.channel_title
                      ? `Channel: ${acc.channel_title}`
                      : `Client ID: ${acc?.fields?.GOOGLE_CLIENT_ID || 'unset'}`)}
                  {plat === 'instagram' &&
                    (acc?.username
                      ? `Account: @${acc.username}`
                      : `IG User ID: ${acc?.fields?.IG_USER_ID || 'unset'}`)}
                  {plat === 'webhook' &&
                    (acc?.fields?.webhook_url
                      ? `${acc.send_mode || 'multipart'} → ${acc.fields.webhook_url}`
                      : 'Bridge to n8n / Make / Postiz / Zernio / Discord')}
                </div>

                <div className="text-[10px] font-mono-numbers text-zinc-500">
                  24h posts: <span className="text-zinc-300 font-semibold"><CountUp to={todayCount} duration={0.35} /></span>
                </div>

                {testRes && (
                  <div
                    className={`text-[11px] px-2.5 py-1.5 rounded-lg border ${
                      testRes.ok
                        ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-200'
                        : 'bg-red-500/10 border-red-500/30 text-red-200'
                    }`}
                  >
                    {testRes.message}
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => handleOpenConfig(plat)}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.08] text-xs text-zinc-200 font-medium transition"
                >
                  <Settings2 className="w-3.5 h-3.5" />
                  {acc?.configured ? 'Configure' : 'Connect'}
                </button>
                {plat === 'youtube' && acc?.configured && (
                  <button
                    type="button"
                    onClick={handleYouTubeOAuth}
                    className="px-2.5 py-1.5 rounded-xl bg-red-500/15 hover:bg-red-500/25 border border-red-500/35 text-xs text-red-200 font-semibold transition"
                  >
                    OAuth
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => handleTestConnection(plat)}
                  disabled={testingPlatform === plat}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.08] text-xs text-zinc-200 transition"
                >
                  {testingPlatform === plat ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
                  )}
                  Test
                </button>
              </div>
            </SpotlightCard>
          );
        })}
      </section>

      {/* 2. Compose & Schedule Panel */}
      <form
        onSubmit={handleSubmitPublish}
        className="p-5 rounded-2xl bg-[#111114] border border-white/[0.08] space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-white">Compose & Schedule Upload</h2>
          <label className="inline-flex items-center gap-2 text-xs text-amber-200 bg-amber-500/10 border border-amber-500/30 px-3 py-1 rounded-xl cursor-pointer">
            <input
              type="checkbox"
              checked={dryRun}
              onChange={(e) => setDryRun(e.target.checked)}
              className="accent-amber-500"
            />
            Dry-Run Mode (validate without uploading)
          </label>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Left Column: Clip & Copy */}
          <div className="space-y-3">
            <div>
              <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                Exported Clip (`output/shorts/*.mp4`)
              </label>
              <select
                value={selectedClipId}
                onChange={(e) => setSelectedClipId(e.target.value)}
                className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-sm text-white"
              >
                {exportedClips.length === 0 ? (
                  <option value="">No exported MP4 clips yet — export one in Clip Editor</option>
                ) : (
                  exportedClips.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.title} ({c.id} • {c.duration.toFixed(1)}s)
                    </option>
                  ))
                )}
              </select>
            </div>

            <div>
              <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                Video Title (auto-filled from `.manifest.json`)
              </label>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Insane GTA 6 Clutch Moment"
                className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-sm text-white"
              />
            </div>

            <div>
              <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                Caption / Description
              </label>
              <textarea
                rows={3}
                value={caption}
                onChange={(e) => setCaption(e.target.value)}
                className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white"
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                  Hashtags
                </label>
                <input
                  type="text"
                  value={hashtagsText}
                  onChange={(e) => setHashtagsText(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white"
                />
              </div>
              <div>
                <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                  Tags (comma-separated)
                </label>
                <input
                  type="text"
                  value={tagsText}
                  onChange={(e) => setTagsText(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white"
                />
              </div>
            </div>
          </div>

          {/* Right Column: Target Platforms, Schedule, Guardrails */}
          <div className="space-y-3">
            <div>
              <label className="block text-[11px] font-semibold text-zinc-400 mb-1.5">
                Target Platforms
              </label>
              <div className="grid grid-cols-3 gap-2">
                {(['youtube', 'instagram', 'webhook'] as PublishPlatformId[]).map((plat) => {
                  const active = selectedPlatforms.includes(plat);
                  const meta = PLATFORM_META[plat];
                  return (
                    <button
                      key={plat}
                      type="button"
                      onClick={() => togglePlatform(plat)}
                      className={`flex items-center justify-center gap-1.5 px-2.5 py-2.5 rounded-xl border text-xs font-semibold transition ${
                        active
                          ? 'bg-amber-500/20 border-amber-500/60 text-amber-200'
                          : 'bg-dark-control border-white/10 text-zinc-400 hover:text-zinc-200'
                      }`}
                    >
                      {meta.icon}
                      <span className="truncate">{plat === 'webhook' ? 'Webhook' : meta.name.split(' ')[0]}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                  Visibility (YouTube)
                </label>
                <select
                  value={visibility}
                  onChange={(e) => setVisibility(e.target.value as any)}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white"
                >
                  <option value="private">Private</option>
                  <option value="unlisted">Unlisted</option>
                  <option value="public">Public</option>
                </select>
              </div>
              <div className="flex items-end pb-1">
                <label className="inline-flex items-center gap-2 text-xs text-zinc-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={includeShortsTag}
                    onChange={(e) => setIncludeShortsTag(e.target.checked)}
                    className="accent-amber-500"
                  />
                  Auto-include `#Shorts` tag
                </label>
              </div>
            </div>

            <div>
              <label className="block text-[11px] font-semibold text-zinc-400 mb-1.5">
                Timing
              </label>
              <div className="grid grid-cols-3 gap-2 mb-2">
                {(
                  [
                    ['now', 'Publish Now'],
                    ['schedule', 'Schedule (Local)'],
                    ['draft', 'Save Draft'],
                  ] as const
                ).map(([m, lbl]) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setPublishMode(m)}
                    className={`px-2.5 py-2 rounded-xl border text-xs font-semibold transition ${
                      publishMode === m
                        ? 'bg-amber-500 text-black border-amber-400'
                        : 'bg-dark-control border-white/10 text-zinc-300 hover:border-white/25'
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
              {publishMode === 'schedule' && (
                <div className="flex items-center gap-2">
                  <Calendar className="w-4 h-4 text-amber-400 shrink-0" />
                  <input
                    type="datetime-local"
                    value={scheduledLocal}
                    onChange={(e) => setScheduledLocal(e.target.value)}
                    className="flex-1 px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white"
                  />
                </div>
              )}
            </div>

            <div className="grid grid-cols-2 gap-3 pt-1">
              <div>
                <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                  Minutes between posts
                </label>
                <input
                  type="number"
                  min={0}
                  max={1440}
                  value={minutesBetweenPosts}
                  onChange={(e) => setMinutesBetweenPosts(Math.max(0, Number(e.target.value)))}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white font-mono"
                />
              </div>
              <div>
                <label className="block text-[11px] font-semibold text-zinc-400 mb-1">
                  Daily post limit / platform
                </label>
                <input
                  type="number"
                  min={1}
                  max={50}
                  value={dailyPostLimit}
                  onChange={(e) => setDailyPostLimit(Math.max(1, Number(e.target.value)))}
                  className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-xs text-white font-mono"
                />
              </div>
            </div>
          </div>
        </div>

        <div className="flex justify-end pt-2">
          <button
            type="submit"
            disabled={submitting || !selectedClipId || selectedPlatforms.length === 0}
            className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-black font-bold text-sm shadow-lg shadow-amber-500/20 transition"
          >
            {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
            <span>
              {publishMode === 'now'
                ? 'Queue Publish Now'
                : publishMode === 'schedule'
                ? 'Schedule Upload'
                : 'Save Publish Draft'}
            </span>
          </button>
        </div>
      </form>

      {/* 3. Publish Queue Table */}
      <section className="space-y-3">
        <div className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
          Publish Queue ({jobs.length})
        </div>
        {jobs.length === 0 ? (
          <div className="p-6 rounded-2xl bg-[#111114] border border-white/[0.08] text-center text-xs text-zinc-500">
            No publish jobs queued yet. Select an exported clip above and choose target platforms.
          </div>
        ) : (
          <div className="overflow-x-auto rounded-2xl bg-[#111114] border border-white/[0.08]">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-zinc-400 bg-white/[0.02]">
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4">Platform</th>
                  <th className="py-3 px-4">Clip & Title</th>
                  <th className="py-3 px-4">Scheduled</th>
                  <th className="py-3 px-4">Result / Error</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/5">
                {jobs.map((job) => {
                  const meta = PLATFORM_META[job.platform] || PLATFORM_META.webhook;
                  const canCancel =
                    job.status === 'draft' || job.status === 'scheduled' || job.status === 'failed';
                  const canRetry = job.status === 'failed' || job.status === 'canceled' || job.status === 'draft';
                  const schedText = job.scheduled_at
                    ? new Date(job.scheduled_at * 1000).toLocaleString()
                    : 'Immediate';

                  return (
                    <tr key={job.id} className="hover:bg-white/[0.02]">
                      <td className="py-3 px-4">
                        <div className="flex items-center gap-1.5">
                          <span
                            className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase border ${statusPillClass(
                              job.status
                            )}`}
                          >
                            {job.status}
                          </span>
                          {job.dry_run && (
                            <span className="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 text-[9px] font-mono border border-amber-500/30">
                              DRY
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-4">
                        <span
                          className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-lg border text-[11px] font-semibold ${meta.badgeClass}`}
                        >
                          {meta.icon}
                          {meta.name}
                        </span>
                      </td>
                      <td className="py-3 px-4 max-w-xs">
                        <div className="font-semibold text-white truncate">{job.title}</div>
                        <div className="text-[10px] font-mono text-zinc-500 truncate">
                          {job.clip_id} • {job.visibility}
                        </div>
                      </td>
                      <td className="py-3 px-4 font-mono text-[11px] text-zinc-300 whitespace-nowrap">
                        <span className="inline-flex items-center gap-1">
                          <Clock className="w-3 h-3 text-zinc-500" />
                          {schedText}
                        </span>
                      </td>
                      <td className="py-3 px-4 max-w-xs">
                        {job.published_url ? (
                          <a
                            href={job.published_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 text-emerald-300 hover:underline font-mono"
                          >
                            <span>View Post</span>
                            <ExternalLink className="w-3 h-3" />
                          </a>
                        ) : job.error ? (
                          <span className="text-red-300 text-[11px] line-clamp-2" title={job.error}>
                            {job.error}
                          </span>
                        ) : job.status === 'published' && job.dry_run ? (
                          <span className="text-emerald-300 text-[11px]">Dry-run validated</span>
                        ) : (
                          <span className="text-zinc-500 text-[11px]">
                            Gap {job.minutes_between_posts}m • Cap {job.daily_post_limit}/day
                          </span>
                        )}
                      </td>
                      <td className="py-3 px-4 text-right whitespace-nowrap space-x-1.5">
                        {canRetry && (
                          <button
                            type="button"
                            onClick={() => handleRetry(job.id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-sky-500/15 hover:bg-sky-500/25 border border-sky-500/35 text-sky-200 text-[11px]"
                          >
                            <RotateCcw className="w-3 h-3" />
                            Retry
                          </button>
                        )}
                        {canCancel && (
                          <button
                            type="button"
                            onClick={() => handleCancel(job.id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-red-500/15 hover:bg-red-500/25 border border-red-500/35 text-red-200 text-[11px]"
                          >
                            <XCircle className="w-3 h-3" />
                            Cancel
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Platform Configure Modal */}
      {configPlatform && (
        <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
          <form
            onSubmit={handleSaveConfig}
            className="w-full max-w-lg rounded-2xl bg-[#111115] border border-white/15 p-5 space-y-4 shadow-2xl"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-bold text-white">
                {PLATFORM_META[configPlatform].icon}
                <span>Configure {PLATFORM_META[configPlatform].name}</span>
              </div>
              <button
                type="button"
                onClick={() => setConfigPlatform(null)}
                className="p-1 rounded-lg hover:bg-white/10 text-zinc-400 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {configPlatform === 'youtube' && (
              <div className="space-y-3 text-xs">
                <p className="text-zinc-400">
                  Authorized redirect URI in Google Cloud Console:{' '}
                  <code className="text-amber-300 font-mono">{oauthCallbackUrl}</code>
                </p>
                <div>
                  <label className="block text-zinc-400 mb-1">GOOGLE_CLIENT_ID</label>
                  <input
                    type="text"
                    value={cfgClientId}
                    onChange={(e) => setCfgClientId(e.target.value)}
                    placeholder={accounts?.youtube?.fields?.GOOGLE_CLIENT_ID || 'Paste Google OAuth Client ID'}
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white font-mono"
                  />
                </div>
                <div>
                  <label className="block text-zinc-400 mb-1">GOOGLE_CLIENT_SECRET</label>
                  <input
                    type="password"
                    value={cfgClientSecret}
                    onChange={(e) => setCfgClientSecret(e.target.value)}
                    placeholder={accounts?.youtube?.fields?.GOOGLE_CLIENT_SECRET || 'Paste Client Secret'}
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white font-mono"
                  />
                </div>
              </div>
            )}

            {configPlatform === 'instagram' && (
              <div className="space-y-3 text-xs">
                <div>
                  <label className="block text-zinc-400 mb-1">IG_USER_ID</label>
                  <input
                    type="text"
                    value={cfgIgUserId}
                    onChange={(e) => setCfgIgUserId(e.target.value)}
                    placeholder={accounts?.instagram?.fields?.IG_USER_ID || '1784...'}
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white font-mono"
                  />
                </div>
                <div>
                  <label className="block text-zinc-400 mb-1">Long-Lived IG_ACCESS_TOKEN</label>
                  <input
                    type="password"
                    value={cfgIgToken}
                    onChange={(e) => setCfgIgToken(e.target.value)}
                    placeholder={accounts?.instagram?.fields?.IG_ACCESS_TOKEN || 'EAAG...'}
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white font-mono"
                  />
                </div>
              </div>
            )}

            {configPlatform === 'webhook' && (
              <div className="space-y-3 text-xs">
                <div>
                  <label className="block text-zinc-400 mb-1">Webhook URL (n8n / Make / Postiz / Zernio / Custom)</label>
                  <input
                    type="url"
                    value={cfgWebhookUrl}
                    onChange={(e) => setCfgWebhookUrl(e.target.value)}
                    placeholder="https://your-n8n-or-zernio-webhook..."
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white font-mono"
                  />
                </div>
                <div>
                  <label className="block text-zinc-400 mb-1">Optional Bearer Token</label>
                  <input
                    type="password"
                    value={cfgWebhookToken}
                    onChange={(e) => setCfgWebhookToken(e.target.value)}
                    placeholder={accounts?.webhook?.fields?.webhook_token || 'Optional Bearer secret'}
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white font-mono"
                  />
                </div>
                <div>
                  <label className="block text-zinc-400 mb-1">Payload Mode</label>
                  <select
                    value={cfgWebhookMode}
                    onChange={(e) => setCfgWebhookMode(e.target.value as any)}
                    className="w-full px-3 py-2 rounded-xl bg-dark-control border border-white/15 text-white"
                  >
                    <option value="multipart">Multipart Form (MP4 binary + metadata JSON)</option>
                    <option value="json">JSON Only (metadata + local MP4 path)</option>
                  </select>
                </div>
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setConfigPlatform(null)}
                className="px-3 py-2 rounded-xl bg-white/5 hover:bg-white/10 text-xs text-zinc-300"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={savingConfig}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black font-bold text-xs"
              >
                {savingConfig && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                Save Credentials Locally
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
