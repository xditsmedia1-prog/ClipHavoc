import React, { useEffect, useRef, useState } from 'react';
import {
  Check,
  Clock,
  Eye,
  Flame,
  ListPlus,
  Loader2,
  Plus,
  Radio,
  RefreshCw,
  Search,
  Send,
  Trash2,
  X,
} from 'lucide-react';
import { getLiveStreams, getWatchlist, updateWatchlist, watchLiveVod } from '../api';
import { LiveRadarResponse, LiveStreamItem, WatchlistData } from '../types';
import CountUp from './CountUp';
import SpotlightCard from './SpotlightCard';

interface LiveStreamsViewProps {
  onSendToCreateClips: (stream: LiveStreamItem) => void;
  onLiveCountChange: (count: number) => void;
  onWatcherQueued?: () => void;
}

const AUTO_REFRESH_INTERVAL_MS = 5 * 60 * 1000; // 5 minutes (uses 15-min backend TTL cache)

export const LiveStreamsView: React.FC<LiveStreamsViewProps> = ({
  onSendToCreateClips,
  onLiveCountChange,
  onWatcherQueued,
}) => {
  const [radar, setRadar] = useState<LiveRadarResponse | null>(null);
  const [watchlist, setWatchlist] = useState<WatchlistData | null>(null);
  const [selectedGame, setSelectedGame] = useState<string>('All');
  const [customQuery, setCustomQuery] = useState<string>('');
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [loading, setLoading] = useState<boolean>(false);
  const [showWatchlist, setShowWatchlist] = useState<boolean>(false);

  const [newGameInput, setNewGameInput] = useState('');
  const [newHandleInput, setNewHandleInput] = useState('');
  const [watchBusy, setWatchBusy] = useState<Record<string, boolean>>({});
  const [watchDone, setWatchDone] = useState<Record<string, string>>({});
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const requestSeqRef = useRef<number>(0);

  const loadStreams = async (force = false) => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setErrMsg(null);
    try {
      const [res, wl] = await Promise.all([
        getLiveStreams({
          game: selectedGame === 'All' ? '' : selectedGame,
          q: customQuery.trim(),
          force,
        }),
        getWatchlist(),
      ]);
      if (seq !== requestSeqRef.current) return;
      setRadar(res);
      setWatchlist(wl);
      onLiveCountChange(res.streams?.length || 0);
    } catch (err: any) {
      if (seq !== requestSeqRef.current) return;
      setErrMsg(err?.message || 'Failed loading live streams');
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    loadStreams(false);
  }, [selectedGame]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = setInterval(() => {
      loadStreams(false);
    }, AUTO_REFRESH_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [autoRefresh, selectedGame, customQuery]);

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    loadStreams(false);
  };

  const handleAddGame = async () => {
    if (!newGameInput.trim()) return;
    setErrMsg(null);
    try {
      const wl = await updateWatchlist({ action: 'add_game', value: newGameInput.trim() });
      setWatchlist(wl);
      setNewGameInput('');
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed adding custom game');
    }
  };

  const handleAddChannel = async () => {
    if (!newHandleInput.trim()) return;
    setErrMsg(null);
    try {
      const wl = await updateWatchlist({ action: 'add_channel', handle: newHandleInput.trim() });
      setWatchlist(wl);
      setNewHandleInput('');
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed tracking channel');
    }
  };

  const handleRemoveGame = async (gameName: string) => {
    setErrMsg(null);
    try {
      setWatchlist(await updateWatchlist({ action: 'remove_game', value: gameName }));
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed removing custom game');
    }
  };

  const handleRemoveChannel = async (handle: string) => {
    setErrMsg(null);
    try {
      setWatchlist(await updateWatchlist({ action: 'remove_channel', handle }));
    } catch (err: any) {
      setErrMsg(err?.message || 'Failed removing tracked channel');
    }
  };

  const handleWatchVod = async (stream: LiveStreamItem, action: 'auto_clip_on_end' | 'capture_recent') => {
    setWatchBusy((prev) => ({ ...prev, [stream.video_id]: true }));
    setErrMsg(null);
    try {
      await watchLiveVod({
        url: stream.url,
        mode_action: action,
        streamer: stream.channel,
        prepare_only: true,
        clip_count: 3,
      });
      setWatchDone((prev) => ({
        ...prev,
        [stream.video_id]: action === 'capture_recent' ? 'Recent segment queued!' : 'Watching until stream ends',
      }));
      if (onWatcherQueued) onWatcherQueued();
    } catch (err: any) {
      setErrMsg(err?.message || 'Watch action failed');
    } finally {
      setWatchBusy((prev) => ({ ...prev, [stream.video_id]: false }));
    }
  };

  const games = ['All', ...(watchlist?.games || radar?.games || [])];
  const streams = radar?.streams || [];
  const lastUpdatedText = radar?.last_updated
    ? new Date(radar.last_updated * 1000).toLocaleTimeString()
    : '--';

  return (
    <div className="h-full overflow-y-auto p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white flex items-center gap-2.5">
            <Radio className="w-5 h-5 text-red-400" />
            <span>Multi-Game Live Streams Hub</span>
            <span className="px-2 py-0.5 rounded-md bg-white/[0.04] border border-white/[0.08] text-xs font-mono-numbers text-zinc-300">
              <CountUp to={streams.length} duration={0.35} /> live
            </span>
          </h1>
          <p className="text-xs text-zinc-400 mt-1">
            15-minute server-side TTL cache protects YouTube quota • Last updated:{' '}
            <span className="font-mono-numbers text-zinc-200">{lastUpdatedText}</span>{' '}
            {radar?.cache_hit && (
              <span className="ml-1 px-1.5 py-0.5 rounded-md bg-emerald-500/[0.12] border border-emerald-500/25 text-emerald-300 text-[10px]">
                Cached ({Math.round(radar.cache_age_sec)}s ago)
              </span>
            )}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <label className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl bg-[#111114] border border-white/[0.08] text-xs text-zinc-300 cursor-pointer hover:border-white/[0.15] transition">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
              className="accent-amber-500"
            />
            <span>Auto-refresh (5m)</span>
          </label>
          <button
            type="button"
            onClick={() => setShowWatchlist((s) => !s)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white/[0.04] hover:bg-white/[0.08] border border-white/[0.08] text-xs text-zinc-200 transition"
          >
            <ListPlus className="w-3.5 h-3.5 text-amber-400" />
            Manage Watchlist
          </button>
          <button
            type="button"
            onClick={() => loadStreams(true)}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-amber-500 hover:bg-amber-400 text-black font-semibold text-xs shadow-sm shadow-amber-500/20 transition"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh Now
          </button>
        </div>
      </div>

      {/* Multi-Game Filter Pills + Custom Search */}
      <div className="p-4 rounded-2xl bg-[#111114] border border-white/[0.08] space-y-3">
        <div className="flex flex-wrap gap-1.5">
          {games.map((g) => {
            const active = selectedGame.toLowerCase() === g.toLowerCase();
            return (
              <button
                key={g}
                type="button"
                onClick={() => setSelectedGame(g)}
                className={`px-3 py-1.5 rounded-xl text-xs font-semibold border transition ${
                  active
                    ? 'bg-amber-500 text-black border-amber-400'
                    : 'bg-dark-control text-zinc-300 border-white/10 hover:border-white/25'
                }`}
              >
                {g}
              </button>
            );
          })}
        </div>

        <form onSubmit={handleSearchSubmit} className="flex gap-2">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={customQuery}
              onChange={(e) => setCustomQuery(e.target.value)}
              placeholder="Search any game, event, or streamer keyword..."
              className="w-full pl-9 pr-3 py-2 rounded-xl bg-dark-control border border-white/10 text-xs text-white placeholder:text-zinc-500"
            />
          </div>
          <button
            type="submit"
            disabled={loading}
            className="px-4 py-2 rounded-xl bg-white/10 hover:bg-white/15 border border-white/10 text-xs font-semibold text-white"
          >
            Filter
          </button>
        </form>
      </div>

      {/* Manage Watchlist Drawer */}
      {showWatchlist && watchlist && (
        <div className="p-4 rounded-2xl bg-[#121318] border border-amber-500/30 space-y-3 text-xs">
          <div className="flex items-center justify-between">
            <span className="font-bold text-amber-300 uppercase tracking-wider text-[11px]">
              Persistent Watchlist (`profiles/watchlist.json`)
            </span>
            <button
              type="button"
              onClick={() => setShowWatchlist(false)}
              className="p-1 rounded hover:bg-white/10 text-zinc-400"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="space-y-2">
              <div className="text-zinc-400 font-medium">Custom Games</div>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={newGameInput}
                  onChange={(e) => setNewGameInput(e.target.value)}
                  placeholder="Add game (e.g. Fortnite, Apex)"
                  className="flex-1 px-2.5 py-1.5 rounded-lg bg-dark-control border border-white/10 text-white"
                />
                <button
                  type="button"
                  onClick={handleAddGame}
                  className="px-3 py-1.5 rounded-lg bg-amber-500 text-black font-bold inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> Add
                </button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {watchlist.games.map((g) => (
                  <span
                    key={g}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-white/5 border border-white/10 text-zinc-200"
                  >
                    {g}
                    <button
                      type="button"
                      onClick={() => handleRemoveGame(g)}
                      className="text-zinc-500 hover:text-red-400"
                      title="Remove custom game"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </span>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <div className="text-zinc-400 font-medium">Tracked Creator Handles</div>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={newHandleInput}
                  onChange={(e) => setNewHandleInput(e.target.value)}
                  placeholder="Add @handle (e.g. @TechnoGamerz)"
                  className="flex-1 px-2.5 py-1.5 rounded-lg bg-dark-control border border-white/10 text-white"
                />
                <button
                  type="button"
                  onClick={handleAddChannel}
                  className="px-3 py-1.5 rounded-lg bg-amber-500 text-black font-bold inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> Track
                </button>
              </div>
              <div className="flex flex-wrap gap-1.5 max-h-24 overflow-y-auto">
                {watchlist.channels.map((ch) => (
                  <span
                    key={ch.handle}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-white/5 border border-white/10 text-zinc-200"
                  >
                    {ch.handle}
                    <button
                      type="button"
                      onClick={() => handleRemoveChannel(ch.handle)}
                      className="text-zinc-500 hover:text-red-400"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </span>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}

      {errMsg && (
        <div className="p-3 rounded-xl bg-red-500/15 border border-red-500/40 text-xs text-red-200">
          {errMsg}
        </div>
      )}

      {/* Stream Cards Grid */}
      {loading && streams.length === 0 ? (
        <div className="p-10 rounded-2xl bg-dark-surface border border-white/10 flex items-center justify-center gap-2 text-sm text-zinc-400">
          <Loader2 className="w-4 h-4 animate-spin text-amber-400" />
          Scanning active streams...
        </div>
      ) : streams.length === 0 ? (
        <div className="p-8 rounded-2xl bg-dark-surface border border-white/10 text-center text-sm text-zinc-500">
          No live streams returned for "{selectedGame}" yet. Click <span className="text-amber-300">Refresh Now</span>{' '}
          or add handles to your Watchlist.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {streams.map((st) => {
            const busy = watchBusy[st.video_id];
            const doneMsg = watchDone[st.video_id];
            return (
              <SpotlightCard
                key={st.video_id}
                intensity={0.07}
                borderGlow={0.45}
                spotlightColor="rgba(245, 158, 11, 0.65)"
                className="p-0 flex flex-col justify-between group"
              >
                <div>
                  <div className="relative h-44 bg-black overflow-hidden">
                    <img
                      src={st.thumbnail}
                      alt={st.title}
                      className="w-full h-full object-cover transition-transform duration-300 group-hover:scale-[1.02]"
                    />
                    <div className="pointer-events-none absolute inset-x-0 bottom-0 h-20 bg-gradient-to-t from-black/85 via-black/30 to-transparent" />
                    <div className="absolute top-2.5 left-2.5 flex items-center gap-1.5">
                      <span className="px-2 py-0.5 rounded-md bg-red-600/95 text-white text-[10px] font-bold flex items-center gap-1 shadow-sm">
                        <span className="w-1.5 h-1.5 rounded-full bg-white animate-pulse" />
                        LIVE
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-black/75 backdrop-blur-sm text-amber-300 text-[10px] font-semibold border border-white/15">
                        {st.game_tag}
                      </span>
                    </div>
                    <div
                      className="absolute bottom-2.5 right-2.5 px-2 py-0.5 rounded-md bg-black/75 backdrop-blur-sm text-white text-[10px] font-mono-numbers flex items-center gap-1 border border-white/10"
                      title={
                        st.viewers > 0
                          ? st.viewers_is_concurrent === false
                            ? 'Total views fallback (concurrent viewer count unavailable)'
                            : 'Live concurrent viewers'
                          : 'Live stream'
                      }
                    >
                      <Eye className="w-3 h-3 text-red-400" />
                      {st.viewers > 0
                        ? `${st.viewers.toLocaleString()} ${st.viewers_is_concurrent === false ? 'views' : 'watching'}`
                        : 'Live'}
                    </div>
                  </div>

                  <div className="p-3.5 space-y-1">
                    <div className="font-semibold text-sm text-white line-clamp-2" title={st.title}>
                      {st.title}
                    </div>
                    <div className="text-xs text-zinc-400 flex items-center justify-between pt-0.5">
                      <span className="font-medium text-zinc-300">{st.channel}</span>
                      <span className="font-mono-numbers text-[10px] text-zinc-500">{st.video_id}</span>
                    </div>
                  </div>
                </div>

                <div className="p-3.5 pt-0 space-y-2">
                  {doneMsg && (
                    <div className="px-2.5 py-1 rounded-lg bg-emerald-500/15 border border-emerald-500/35 text-[11px] text-emerald-200 flex items-center gap-1.5">
                      <Check className="w-3.5 h-3.5" />
                      {doneMsg}
                    </div>
                  )}
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => onSendToCreateClips(st)}
                      className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-black font-semibold text-xs transition"
                    >
                      <Send className="w-3.5 h-3.5" />
                      Send to Create Clips
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => handleWatchVod(st, 'auto_clip_on_end')}
                      title="Watch stream and auto-prepare draft clips once stream ends"
                      className="inline-flex items-center justify-center gap-1 px-2.5 py-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.09] text-xs text-zinc-200 transition"
                    >
                      {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Clock className="w-3.5 h-3.5 text-amber-400" />}
                      <span className="hidden sm:inline">Auto-Clip VOD</span>
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => handleWatchVod(st, 'capture_recent')}
                      title="Record next 40s live from stream as draft"
                      className="p-2 rounded-xl bg-white/[0.04] hover:bg-white/[0.09] border border-white/[0.09] text-zinc-200 transition"
                    >
                      <Flame className="w-3.5 h-3.5 text-orange-400" />
                    </button>
                  </div>
                </div>
              </SpotlightCard>
            );
          })}
        </div>
      )}
    </div>
  );
};
