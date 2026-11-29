import {
  ClipDetail,
  ClipManifest,
  ClipSegment,
  ClipSummary,
  CreateJobPayload,
  CreatorProfile,
  CropBox,
  FilmstripResponse,
  HealthSnapshot,
  JobRecord,
  LiveRadarResponse,
  PacingModeId,
  PublishAccountsResponse,
  PublishPlatformId,
  PublishQueueResponse,
  BulkDeleteResponse,
  PurgeOrphansResponse,
  StorageSummary,
  StudioSettingsResponse,
  WatchlistData,
  Word,
} from './types';

const API_BASE = '/api';

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const errData = await res.json();
      msg = errData.detail || errData.message || msg;
    } catch {
      // ignore non-json body
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export async function getHealth(refresh = false): Promise<HealthSnapshot> {
  return jsonFetch<HealthSnapshot>(`${API_BASE}/health${refresh ? '?refresh=1' : ''}`);
}

export async function listJobs(limit = 50): Promise<{ jobs: JobRecord[]; active_count: number }> {
  return jsonFetch(`${API_BASE}/jobs?limit=${limit}`);
}

export async function createJob(payload: CreateJobPayload): Promise<{ status: string; job_id: string; job: JobRecord }> {
  return jsonFetch(`${API_BASE}/jobs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function cancelJob(jobId: string): Promise<{ status: string; job: JobRecord }> {
  return jsonFetch(`${API_BASE}/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' });
}

export async function retryJob(jobId: string): Promise<{ status: string; job: JobRecord }> {
  return jsonFetch(`${API_BASE}/jobs/${encodeURIComponent(jobId)}/retry`, { method: 'POST' });
}

export function subscribeJobEvents(
  jobId: string,
  onEvent: (job: JobRecord) => void,
  onError?: (err: unknown) => void
): () => void {
  const es = new EventSource(`${API_BASE}/jobs/${encodeURIComponent(jobId)}/events`);
  es.onmessage = (evt) => {
    try {
      const data = JSON.parse(evt.data) as JobRecord;
      onEvent(data);
      if (data.done) {
        es.close();
      }
    } catch (e) {
      if (onError) onError(e);
    }
  };
  es.onerror = (err) => {
    if (onError) onError(err);
    es.close();
  };
  return () => es.close();
}

export async function listClips(): Promise<ClipSummary[]> {
  const data = await jsonFetch<{ clips: ClipSummary[] }>(`${API_BASE}/clips`);
  return data.clips || [];
}

export async function getClip(clipId: string, signal?: AbortSignal): Promise<ClipDetail> {
  const clean = (clipId || '').trim();
  if (!clean) {
    return {
      ok: true,
      available: false,
      clip_id: '',
      manifest: null,
      summary: null,
      glossary: {},
    };
  }
  return jsonFetch<ClipDetail>(`${API_BASE}/clips/${encodeURIComponent(clean)}`, { signal });
}

export function getClipFrameUrl(clipId: string, t = 1.0): string {
  const clean = (clipId || '').trim();
  if (!clean) return '';
  return `${API_BASE}/clips/${encodeURIComponent(clean)}/frame?t=${t}`;
}

export function getClipSourceUrl(clipId: string, side?: 'a' | 'b'): string {
  const clean = (clipId || '').trim();
  if (!clean) return '';
  const qs = side ? `?side=${side}` : '';
  return `${API_BASE}/clips/${encodeURIComponent(clean)}/source${qs}`;
}

export async function getClipFilmstrip(
  clipId: string,
  count = 10,
  signal?: AbortSignal
): Promise<FilmstripResponse> {
  const clean = (clipId || '').trim();
  if (!clean) {
    return { ok: false, durationSec: 0, frames: [] };
  }
  return jsonFetch<FilmstripResponse>(
    `${API_BASE}/clips/${encodeURIComponent(clean)}/filmstrip?count=${count}`,
    { signal }
  );
}

export interface ClipEditPayload {
  facecamCrop?: CropBox | null;
  gameplayCrop?: CropBox | null;
  faceSizePercent?: number;
  facePosition?: 'top' | 'bottom';
  layoutPreset?: string;
  captionStyle?: string;
  trimStartSec?: number;
  trimEndSec?: number;
  segments?: ClipSegment[];
  pacingMode?: PacingModeId;
  playbackSpeed?: number;
  words?: Word[];
  applyGlossary?: boolean;
  saveCreatorLayout?: boolean;
  creatorName?: string;
  reviewSheet?: boolean;
}

export async function patchClipDraft(
  clipId: string,
  payload: ClipEditPayload,
  signal?: AbortSignal
): Promise<{ ok: boolean; available: boolean; clip_id: string; manifest: ClipManifest | null }> {
  const clean = (clipId || '').trim();
  if (!clean) {
    return { ok: true, available: false, clip_id: '', manifest: null };
  }
  return jsonFetch(`${API_BASE}/clips/${encodeURIComponent(clean)}/draft`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  });
}

export async function reexportClip(
  clipId: string,
  payload: ClipEditPayload
): Promise<{ status: string; coalesced?: boolean; clip_id: string; job_id: string; job: JobRecord }> {
  const clean = (clipId || '').trim();
  if (!clean) throw new Error('clip_id is required');
  return jsonFetch(`${API_BASE}/clips/${encodeURIComponent(clean)}/reexport`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function listCreators(): Promise<Record<string, CreatorProfile>> {
  const data = await jsonFetch<{ creators: Record<string, CreatorProfile> }>(`${API_BASE}/creators`);
  return data.creators || {};
}

export async function saveCreatorLayout(
  creatorName: string,
  payload: {
    facecam_crop?: CropBox | null;
    gameplay_crop?: CropBox | null;
    faceSizePercent?: number;
    facePosition?: 'top' | 'bottom';
    default_layout?: string;
  }
): Promise<{ status: string; creator: string; profile: CreatorProfile }> {
  return jsonFetch(`${API_BASE}/creators/${encodeURIComponent(creatorName)}/layout`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function getGlossary(): Promise<Record<string, string>> {
  const data = await jsonFetch<{ glossary: Record<string, string> }>(`${API_BASE}/glossary`);
  return data.glossary || {};
}

export async function addGlossaryEntry(
  wrong: string,
  right: string
): Promise<{ status: string; glossary: Record<string, string> }> {
  return jsonFetch(`${API_BASE}/glossary/add`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ wrong, right }),
  });
}

export async function getSettings(): Promise<StudioSettingsResponse> {
  return jsonFetch<StudioSettingsResponse>(`${API_BASE}/settings`);
}

export async function updateSettings(payload: Record<string, any>): Promise<StudioSettingsResponse> {
  return jsonFetch<StudioSettingsResponse>(`${API_BASE}/settings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function uploadMedia(
  file: File,
  kind: 'video' | 'voice' = 'video'
): Promise<{ filename: string; path: string; size: number }> {
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch(`${API_BASE}/upload?kind=${kind}`, {
    method: 'POST',
    body: fd,
  });
  if (!res.ok) {
    throw new Error(`Upload failed (${res.status})`);
  }
  return await res.json();
}

export async function getLiveStreams(params: {
  game?: string;
  q?: string;
  force?: boolean;
}): Promise<LiveRadarResponse> {
  const qs = new URLSearchParams();
  if (params.game) qs.set('game', params.game);
  if (params.q) qs.set('q', params.q);
  if (params.force) qs.set('force', 'true');
  return jsonFetch<LiveRadarResponse>(`${API_BASE}/live?${qs.toString()}`);
}

export async function getWatchlist(): Promise<WatchlistData> {
  const data = await jsonFetch<{ watchlist: WatchlistData }>(`${API_BASE}/live/watchlist`);
  return data.watchlist;
}

export async function updateWatchlist(payload: {
  action: 'add_game' | 'remove_game' | 'add_query' | 'remove_query' | 'add_channel' | 'remove_channel';
  value?: string;
  name?: string;
  handle?: string;
  game?: string;
}): Promise<WatchlistData> {
  const data = await jsonFetch<{ watchlist: WatchlistData }>(`${API_BASE}/live/watchlist`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return data.watchlist;
}

export async function watchLiveVod(payload: {
  url: string;
  mode_action?: 'auto_clip_on_end' | 'capture_recent';
  duration_sec?: number;
  streamer?: string;
  preset?: string;
  caption_style?: string;
  clip_count?: number;
  prepare_only?: boolean;
}): Promise<any> {
  return jsonFetch(`${API_BASE}/live/watch-vod`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function getPublishAccounts(): Promise<PublishAccountsResponse> {
  return jsonFetch<PublishAccountsResponse>(`${API_BASE}/publish/accounts`);
}

export async function savePublishAccountConfig(
  platform: PublishPlatformId,
  payload: Record<string, any>
): Promise<PublishAccountsResponse & { status: string }> {
  return jsonFetch(`${API_BASE}/publish/accounts/${encodeURIComponent(platform)}/config`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function testPublishAccount(
  platform: PublishPlatformId
): Promise<{ ok: boolean; platform: string; account_name: string; message: string }> {
  return jsonFetch(`${API_BASE}/publish/accounts/${encodeURIComponent(platform)}/test`, {
    method: 'POST',
  });
}

export async function getYouTubeOAuthUrl(): Promise<{
  auth_url: string;
  redirect_uri: string;
  state: string;
}> {
  return jsonFetch(`${API_BASE}/publish/youtube/oauth-url`, {
    method: 'POST',
  });
}

export async function getPublishQueue(limit = 100): Promise<PublishQueueResponse> {
  return jsonFetch<PublishQueueResponse>(`${API_BASE}/publish/queue?limit=${limit}`);
}

export async function enqueuePublishJobs(payload: {
  clip_id: string;
  platforms: PublishPlatformId[];
  title: string;
  caption: string;
  tags: string[];
  hashtags: string[];
  visibility: 'public' | 'unlisted' | 'private';
  include_shorts_tag: boolean;
  mode: 'now' | 'schedule' | 'draft';
  scheduled_at?: string | number | null;
  publish_at_iso?: string | null;
  minutes_between_posts: number;
  daily_post_limit: number;
  dry_run: boolean;
}): Promise<{ status: string; jobs: PublishQueueResponse['jobs']; count: number }> {
  return jsonFetch(`${API_BASE}/publish/queue`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function cancelPublishJob(pubId: string): Promise<{ status: string; job: any }> {
  return jsonFetch(`${API_BASE}/publish/queue/${encodeURIComponent(pubId)}/cancel`, {
    method: 'POST',
  });
}

export async function retryPublishJob(pubId: string): Promise<{ status: string; job: any }> {
  return jsonFetch(`${API_BASE}/publish/queue/${encodeURIComponent(pubId)}/retry`, {
    method: 'POST',
  });
}

export async function getStorageSummary(): Promise<StorageSummary> {
  return jsonFetch<StorageSummary>(`${API_BASE}/storage/summary`);
}

export async function bulkDeleteClips(
  clipIds: string[],
  deleteUnreferencedRaw = true
): Promise<BulkDeleteResponse> {
  return jsonFetch<BulkDeleteResponse>(`${API_BASE}/clips/bulk-delete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      clip_ids: clipIds,
      delete_unreferenced_raw: deleteUnreferencedRaw,
    }),
  });
}

export async function purgeOrphanTemp(): Promise<PurgeOrphansResponse> {
  return jsonFetch<PurgeOrphansResponse>(`${API_BASE}/storage/purge-orphans`, {
    method: 'POST',
  });
}

// ---------------------------------------------------------------------------
// Preference Learning & Clip Rating
// ---------------------------------------------------------------------------

export interface PreferenceSummary {
  ratings_count: number;
  min_required: number;
  fitted: boolean;
  alpha: number;
  weights: Record<string, number>;
  default_weights: Record<string, number>;
}

export async function rateClip(
  clipId: string,
  rating: number,
  tags?: string[]
): Promise<{ ok: boolean; clip_id: string; rating: number; summary: PreferenceSummary }> {
  return jsonFetch(`${API_BASE}/clips/${encodeURIComponent(clipId)}/rate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rating, tags }),
  });
}

export async function getPreferenceSummary(): Promise<{ ok: boolean } & PreferenceSummary> {
  return jsonFetch(`${API_BASE}/preferences/summary`);
}

export async function resetPreferences(): Promise<{ ok: boolean; status: string }> {
  return jsonFetch(`${API_BASE}/preferences/reset`, { method: 'POST' });
}
