import { ProjectSummary, PresetItem, JobEvent, ClipManifest, AudioQA, LayoutRange } from './types';

const API_BASE = '/api';

export async function fetchProjects(): Promise<ProjectSummary[]> {
  const res = await fetch(`${API_BASE}/projects`);
  if (!res.ok) throw new Error('Failed to load projects');
  const data = await res.json();
  return data.projects || [];
}

export async function fetchProject(id: string): Promise<{
  manifest: ClipManifest;
  metadata: any;
  sheet_url: string | null;
  video_url: string | null;
  has_sheet: boolean;
  has_video: boolean;
  can_undo: boolean;
  can_redo: boolean;
}> {
  const res = await fetch(`${API_BASE}/projects/${id}`);
  if (!res.ok) throw new Error(`Failed to load project ${id}`);
  return await res.json();
}

export async function updateProject(
  id: string,
  manifest: ClipManifest,
  styleOverrides?: Record<string, any>
): Promise<{ status: string; manifest: ClipManifest; can_undo: boolean; can_redo: boolean }> {
  const res = await fetch(`${API_BASE}/projects/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ manifest, style_overrides: styleOverrides }),
  });
  if (!res.ok) throw new Error('Failed to update project');
  return await res.json();
}

export async function undoProject(id: string): Promise<{ status: string; manifest: ClipManifest; can_undo: boolean; can_redo: boolean }> {
  const res = await fetch(`${API_BASE}/projects/${id}/undo`, { method: 'POST' });
  if (!res.ok) throw new Error('Undo failed');
  return await res.json();
}

export async function redoProject(id: string): Promise<{ status: string; manifest: ClipManifest; can_undo: boolean; can_redo: boolean }> {
  const res = await fetch(`${API_BASE}/projects/${id}/redo`, { method: 'POST' });
  if (!res.ok) throw new Error('Redo failed');
  return await res.json();
}

export async function fetchPresets(): Promise<PresetItem[]> {
  const res = await fetch(`${API_BASE}/presets`);
  if (!res.ok) throw new Error('Failed to load presets');
  const data = await res.json();
  return data.presets || [];
}

export async function sendStylePrompt(
  projectId: string,
  prompt: string,
  preset?: string
): Promise<{
  summary?: string;
  actions?: Record<string, any>;
  diff: Record<string, any>;
  applied_preset?: any;
  applied_manifest?: any;
  can_undo?: boolean;
}> {
  const res = await fetch(`${API_BASE}/style-prompt`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, prompt, preset }),
  });
  if (!res.ok) throw new Error('Style prompt failed');
  return await res.json();
}

export async function autoSwitchProject(projectId: string): Promise<{
  status: string;
  project_id: string;
  layoutRanges: LayoutRange[];
  manifest: ClipManifest;
  can_undo: boolean;
  can_redo: boolean;
}> {
  const res = await fetch(`${API_BASE}/projects/${projectId}/auto-switch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
  });
  if (!res.ok) throw new Error('Auto-switch failed');
  return await res.json();
}

export async function startJob(payload: {
  action: 'stills' | 'export' | 'analyze';
  project_id?: string;
  input_url?: string;
  streamer?: string;
  preset?: string;
  hook_text?: string;
}): Promise<string> {
  const res = await fetch(`${API_BASE}/jobs/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error('Failed to start job');
  const data = await res.json();
  return data.job_id;
}

export function subscribeJob(
  jobId: string,
  onEvent: (event: JobEvent) => void,
  onError?: (err: any) => void
): () => void {
  const eventSource = new EventSource(`${API_BASE}/jobs/${jobId}/stream`);

  eventSource.onmessage = (e) => {
    try {
      const data = JSON.parse(e.data);
      onEvent(data);
      if (data.done) {
        eventSource.close();
      }
    } catch (err) {
      if (onError) onError(err);
    }
  };

  eventSource.onerror = (err) => {
    if (onError) onError(err);
    eventSource.close();
  };

  return () => {
    eventSource.close();
  };
}

export async function uploadMediaFile(file: File): Promise<{ filename: string; path: string }> {
  const formData = new FormData();
  formData.append('file', file);
  const res = await fetch(`${API_BASE}/upload`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) throw new Error('Upload failed');
  return await res.json();
}
