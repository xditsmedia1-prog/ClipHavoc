import {
  ClipDetail,
  ClipSummary,
  CreateJobPayload,
  CreatorProfile,
  CropBox,
  HealthSnapshot,
  JobRecord,
  StudioSettingsResponse,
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

export async function getClip(clipId: string): Promise<ClipDetail> {
  return jsonFetch<ClipDetail>(`${API_BASE}/clips/${encodeURIComponent(clipId)}`);
}

export function getClipFrameUrl(clipId: string, t = 1.0): string {
  return `${API_BASE}/clips/${encodeURIComponent(clipId)}/frame?t=${t}`;
}

export async function reexportClip(
  clipId: string,
  payload: {
    facecamCrop?: CropBox | null;
    gameplayCrop?: CropBox | null;
    faceSizePercent?: number;
    facePosition?: 'top' | 'bottom';
    layoutPreset?: string;
    captionStyle?: string;
    words?: Word[];
    applyGlossary?: boolean;
    saveCreatorLayout?: boolean;
    creatorName?: string;
    reviewSheet?: boolean;
  }
): Promise<{ status: string; clip_id: string; job_id: string; job: JobRecord }> {
  return jsonFetch(`${API_BASE}/clips/${encodeURIComponent(clipId)}/reexport`, {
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
