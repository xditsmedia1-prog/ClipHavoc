"""
workflow/studio_server.py

Local Studio API backend for ClipHavoc Studio:
- FastAPI + Uvicorn on http://127.0.0.1:8787
- Scans and loads output/shorts/*.manifest.json projects with companion metadata
- Live manifest updates with style_registry.validate_overrides() and in-memory undo/redo
- Natural language style prompt parser via Gemini / heuristic fallback
- Real-time SSE job runner for stills, exports, and full pipeline analysis (6 stages)
- HTTP Range-enabled media streaming for seamless scrubbing in browsers
"""

import os
import sys
import json
import time
import math
import uuid
import queue
import shutil
import asyncio
import threading
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional, List, Union

# Ensure repo root is on sys.path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from fastapi import FastAPI, HTTPException, Request, Response, BackgroundTasks, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from pydantic import BaseModel

from workflow.style_registry import (
    load_preset,
    validate_overrides,
    apply_overrides_to_preset,
    apply_style_prompt_ai,
)
from workflow.remotion_bridge import (
    render_with_remotion,
    render_still_review_sheet,
)
from workflow.audio_master import master_and_remux
from workflow.audio_qa import measure_audio_qa

app = FastAPI(title="ClipHavoc Studio Server", version="1.0.0")

# Enable CORS for Vite dev server (5173) and local access
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8787",
        "http://127.0.0.1:8787",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# In-Memory Project History (Undo / Redo Stacks)
# ---------------------------------------------------------------------------
_project_undo_stacks: Dict[str, List[Dict[str, Any]]] = {}
_project_redo_stacks: Dict[str, List[Dict[str, Any]]] = {}
_MAX_HISTORY = 30

# ---------------------------------------------------------------------------
# Active Background Jobs and SSE Streams
# ---------------------------------------------------------------------------
class JobState:
    def __init__(self, job_id: str, action: str):
        self.job_id = job_id
        self.action = action
        self.stage = "ingest"
        self.progress = 0.0
        self.frame = 0
        self.total_frames = 0
        self.eta = ""
        self.log = "Job initialized"
        self.done = False
        self.error: Optional[str] = None
        self.qa_result: Optional[Dict[str, Any]] = None
        self.output_video: Optional[str] = None
        self.sheet_url: Optional[str] = None
        self.event_queue: queue.Queue = queue.Queue()

    def emit(self, event_dict: Dict[str, Any]):
        for k, v in event_dict.items():
            setattr(self, k, v)
        payload = {
            "job_id": self.job_id,
            "action": self.action,
            "stage": self.stage,
            "progress": round(self.progress, 3),
            "frame": self.frame,
            "total_frames": self.total_frames,
            "eta": self.eta,
            "log": self.log,
            "done": self.done,
            "error": self.error,
            "qa_result": self.qa_result,
            "output_video": self.output_video,
            "sheet_url": self.sheet_url,
        }
        self.event_queue.put(payload)

_active_jobs: Dict[str, JobState] = {}

# ---------------------------------------------------------------------------
# Helper Utilities
# ---------------------------------------------------------------------------
def get_shorts_dir() -> str:
    path = os.path.join(_REPO_ROOT, "output", "shorts")
    os.makedirs(path, exist_ok=True)
    return path

def get_candidates_dir() -> str:
    path = os.path.join(_REPO_ROOT, "output", "candidates")
    os.makedirs(path, exist_ok=True)
    return path

def get_presets_dir() -> str:
    path = os.path.join(_REPO_ROOT, "presets")
    os.makedirs(path, exist_ok=True)
    return path

def clean_project_id(pid: str) -> str:
    p = os.path.basename(pid)
    if p.endswith(".manifest.json"):
        return p[:-14]
    if p.endswith(".manifest"):
        return p[:-9]
    if p.endswith(".json"):
        return p[:-5]
    return p

def load_project_manifest(project_id: str) -> Dict[str, Any]:
    pid = clean_project_id(project_id)
    manifest_path = os.path.join(get_shorts_dir(), f"{pid}.manifest.json")
    if not os.path.isfile(manifest_path):
        raise HTTPException(status_code=404, detail=f"Manifest not found for project '{pid}'")
    with open(manifest_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if "preEffect" not in data:
        data["preEffect"] = {
            "enabled": False,
            "preset": "none",
            "durationSec": 1.5,
            "sourceOffsetSec": 0,
            "zoomFrom": 1.05,
            "zoomTo": 1.24,
            "hookText": "",
            "sfx": ""
        }
    return data

def save_project_manifest(project_id: str, manifest_data: Dict[str, Any]):
    pid = clean_project_id(project_id)
    manifest_path = os.path.join(get_shorts_dir(), f"{pid}.manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest_data, f, indent=2)

def load_project_metadata(project_id: str) -> Optional[Dict[str, Any]]:
    pid = clean_project_id(project_id)
    meta_path = os.path.join(get_shorts_dir(), f"{pid}_metadata.json")
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None

# ---------------------------------------------------------------------------
# API: Projects
# ---------------------------------------------------------------------------
@app.get("/api/projects")
def list_projects():
    """
    Scans output/shorts/*.manifest.json and returns an enriched list of all existing projects.
    """
    shorts_dir = get_shorts_dir()
    projects = []

    for f in os.listdir(shorts_dir):
        if not f.endswith(".manifest.json"):
            continue
        stem = f[:-14]
        manifest_file = os.path.join(shorts_dir, f)
        mtime = os.path.getmtime(manifest_file)
        iso_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))

        try:
            with open(manifest_file, "r", encoding="utf-8") as mf:
                data = json.load(mf)
        except Exception:
            continue

        # Extract title from hook narrator tags or stem
        hook_tag = ""
        tags = data.get("narratorTags", [])
        if tags and isinstance(tags, list):
            hook_tag = tags[0].get("text", "") if isinstance(tags[0], dict) else ""
        if not hook_tag:
            hook_tag = stem.replace("_", " ").title()

        # Inferred streamer name
        streamer = "Streamer"
        if "jynx" in stem.lower():
            streamer = "Jynxzi"
        elif "jiya" in stem.lower():
            streamer = "Jiya Shankar"
        elif "lacy" in stem.lower():
            streamer = "Lacy"
        elif "speed" in stem.lower():
            streamer = "IShowSpeed"
        elif "krysttl" in stem.lower():
            streamer = "Krysttl"

        # Check for sheet & video
        sheet_file = os.path.join(shorts_dir, f"{stem}_sheet.jpg")
        if not os.path.isfile(sheet_file):
            # Fallback to prefix matching (e.g. jynxzi_reel1_sheet.jpg for jynxzi_reel1_narrator)
            parts = stem.split("_")
            if len(parts) >= 2:
                prefix = f"{parts[0]}_{parts[1]}_sheet.jpg"
                cand = os.path.join(shorts_dir, prefix)
                if os.path.isfile(cand):
                    sheet_file = cand

        video_file = os.path.join(shorts_dir, f"{stem}.mp4")

        sheet_url = f"/api/media/shorts/{os.path.basename(sheet_file)}?mtime={int(os.path.getmtime(sheet_file))}" if os.path.isfile(sheet_file) else None
        video_url = f"/api/media/shorts/{stem}.mp4?mtime={int(os.path.getmtime(video_file))}" if os.path.isfile(video_file) else None

        # Check metadata
        meta = load_project_metadata(stem)
        audio_qa = meta.get("audio_qa") if meta else None

        preset_name = data.get("styleConfig", {}).get("name") or "reach_zero_logo"

        projects.append({
            "id": stem,
            "title": hook_tag,
            "streamer": streamer,
            "duration": float(data.get("durationSec", 30.0)),
            "fps": int(data.get("fps", 60)),
            "preset": preset_name,
            "words_count": len(data.get("words", [])),
            "sheet_url": sheet_url,
            "video_url": video_url,
            "has_sheet": os.path.isfile(sheet_file),
            "has_video": os.path.isfile(video_file),
            "audio_qa": audio_qa,
            "modified_at": iso_time,
            "modified_timestamp": mtime,
        })

    # Sort most recently modified first
    projects.sort(key=lambda p: p["modified_timestamp"], reverse=True)
    return {"projects": projects}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    pid = clean_project_id(project_id)
    manifest = load_project_manifest(pid)
    meta = load_project_metadata(pid)

    shorts_dir = get_shorts_dir()
    sheet_file = os.path.join(shorts_dir, f"{pid}_sheet.jpg")
    if not os.path.isfile(sheet_file):
        parts = pid.split("_")
        if len(parts) >= 2:
            prefix = f"{parts[0]}_{parts[1]}_sheet.jpg"
            cand = os.path.join(shorts_dir, prefix)
            if os.path.isfile(cand):
                sheet_file = cand

    video_file = os.path.join(shorts_dir, f"{pid}.mp4")

    sheet_url = f"/api/media/shorts/{os.path.basename(sheet_file)}?mtime={int(os.path.getmtime(sheet_file))}" if os.path.isfile(sheet_file) else None
    video_url = f"/api/media/shorts/{pid}.mp4?mtime={int(os.path.getmtime(video_file))}" if os.path.isfile(video_file) else None

    # Undo/redo stack depths
    can_undo = bool(_project_undo_stacks.get(pid))
    can_redo = bool(_project_redo_stacks.get(pid))

    return {
        "project_id": pid,
        "manifest": manifest,
        "metadata": meta,
        "sheet_url": sheet_url,
        "video_url": video_url,
        "has_sheet": os.path.isfile(sheet_file),
        "has_video": os.path.isfile(video_file),
        "can_undo": can_undo,
        "can_redo": can_redo,
    }


class UpdateManifestPayload(BaseModel):
    manifest: Dict[str, Any]
    style_overrides: Optional[Dict[str, Any]] = None


@app.put("/api/projects/{project_id}")
def update_project(project_id: str, payload: UpdateManifestPayload):
    pid = clean_project_id(project_id)
    current_manifest = load_project_manifest(pid)

    # 1. Push current state to undo stack
    if pid not in _project_undo_stacks:
        _project_undo_stacks[pid] = []
    _project_undo_stacks[pid].append(json.loads(json.dumps(current_manifest)))
    if len(_project_undo_stacks[pid]) > _MAX_HISTORY:
        _project_undo_stacks[pid].pop(0)

    # Reset redo stack on new edit
    _project_redo_stacks[pid] = []

    updated = payload.manifest

    # If style overrides are provided, validate and apply
    if payload.style_overrides:
        validated = validate_overrides(payload.style_overrides)
        cur_style = updated.get("styleConfig") or load_preset("reach_zero_logo")
        updated["styleConfig"] = apply_overrides_to_preset(cur_style, validated)

    save_project_manifest(pid, updated)
    return {
        "status": "ok",
        "project_id": pid,
        "manifest": updated,
        "can_undo": True,
        "can_redo": False
    }


@app.post("/api/projects/{project_id}/undo")
def undo_project(project_id: str):
    pid = clean_project_id(project_id)
    undo_stack = _project_undo_stacks.get(pid, [])
    if not undo_stack:
        raise HTTPException(status_code=400, detail="Nothing to undo")

    current = load_project_manifest(pid)
    prev = undo_stack.pop()

    if pid not in _project_redo_stacks:
        _project_redo_stacks[pid] = []
    _project_redo_stacks[pid].append(current)

    save_project_manifest(pid, prev)
    return {
        "status": "ok",
        "project_id": pid,
        "manifest": prev,
        "can_undo": bool(undo_stack),
        "can_redo": True,
    }


@app.post("/api/projects/{project_id}/redo")
def redo_project(project_id: str):
    pid = clean_project_id(project_id)
    redo_stack = _project_redo_stacks.get(pid, [])
    if not redo_stack:
        raise HTTPException(status_code=400, detail="Nothing to redo")

    current = load_project_manifest(pid)
    nxt = redo_stack.pop()

    if pid not in _project_undo_stacks:
        _project_undo_stacks[pid] = []
    _project_undo_stacks[pid].append(current)

    save_project_manifest(pid, nxt)
    return {
        "status": "ok",
        "project_id": pid,
        "manifest": nxt,
        "can_undo": True,
        "can_redo": bool(redo_stack),
    }

# ---------------------------------------------------------------------------
# API: Presets
# ---------------------------------------------------------------------------
@app.get("/api/presets")
def list_presets():
    presets_dir = get_presets_dir()
    presets_list = []

    for f in os.listdir(presets_dir):
        if not f.endswith(".json"):
            continue
        stem = f[:-5]
        p_path = os.path.join(presets_dir, f)
        try:
            with open(p_path, "r", encoding="utf-8") as pf:
                cfg = json.load(pf)
                presets_list.append({
                    "id": stem,
                    "name": cfg.get("name", stem),
                    "caption_style": cfg.get("caption_style", stem),
                    "description": cfg.get("description", ""),
                    "config": cfg,
                })
        except Exception:
            continue

    # Order priority: reach_zero_logo, glow_pill, viral_pop, minimal_bar, clean_authority, gaming_hype
    order = ["reach_zero_logo", "glow_pill", "viral_pop", "minimal_bar", "clean_authority", "gaming_hype"]
    presets_list.sort(key=lambda x: order.index(x["id"]) if x["id"] in order else 99)

    return {"presets": presets_list}


class StylePromptPayload(BaseModel):
    project_id: Optional[str] = None
    preset: Optional[str] = None
    prompt: str
    no_ai: bool = False
    transcript: Optional[str] = None
    manifest: Optional[Dict[str, Any]] = None


@app.post("/api/style-prompt")
def handle_style_prompt(payload: StylePromptPayload):
    pid = clean_project_id(payload.project_id) if payload.project_id else None
    cur_manifest: Optional[Dict[str, Any]] = None

    if pid:
        try:
            cur_manifest = load_project_manifest(pid)
        except Exception:
            pass

    if payload.manifest and not cur_manifest:
        cur_manifest = payload.manifest

    # Determine base preset
    base_cfg = cur_manifest.get("styleConfig") if cur_manifest else None
    if not base_cfg and payload.preset:
        try:
            base_cfg = load_preset(payload.preset)
        except Exception:
            pass
    if not base_cfg:
        base_cfg = load_preset("reach_zero_logo")

    # Transcript extraction
    transcript = payload.transcript or ""
    if not transcript and cur_manifest and cur_manifest.get("words"):
        transcript = " ".join(w.get("text", "") for w in cur_manifest["words"])

    cur_layout = (cur_manifest or {}).get("styleConfig", {}).get("layout", {}).get("name", "split_50_50") if cur_manifest else "split_50_50"
    cur_hook = (cur_manifest or {}).get("hookCard")
    cur_backdrop = (cur_manifest or {}).get("backdrop")

    merged_preset, validated_diff, summary, actions = apply_style_prompt_ai(
        base_preset=base_cfg,
        style_prompt=payload.prompt,
        no_ai=payload.no_ai,
        transcript=transcript,
        current_layout=cur_layout,
        current_hook_card=cur_hook,
        current_backdrop=cur_backdrop,
    )

    updated_manifest = cur_manifest
    if cur_manifest and pid:
        # Push undo stack
        if pid not in _project_undo_stacks:
            _project_undo_stacks[pid] = []
        _project_undo_stacks[pid].append(json.loads(json.dumps(cur_manifest)))
        if len(_project_undo_stacks[pid]) > _MAX_HISTORY:
            _project_undo_stacks[pid].pop(0)
        _project_redo_stacks[pid] = []

        cur_manifest["styleConfig"] = merged_preset
        if actions.get("hookCard"):
            cur_manifest["hookCard"] = actions["hookCard"]
        if actions.get("backdrop"):
            cur_manifest["backdrop"] = actions["backdrop"]
        if actions.get("layoutMode"):
            cur_manifest["layoutPreset"] = actions["layoutMode"]
            if not isinstance(cur_manifest.get("styleConfig"), dict):
                cur_manifest["styleConfig"] = {}
            if not isinstance(cur_manifest["styleConfig"].get("layout"), dict):
                cur_manifest["styleConfig"]["layout"] = {}
            cur_manifest["styleConfig"]["layout"]["name"] = actions["layoutMode"]
            dur = float(cur_manifest.get("durationSec", 30.0))
            cur_manifest["layoutRanges"] = [
                {
                    "start": 0.0,
                    "end": round(dur, 2),
                    "layout": actions["layoutMode"],
                    "content": [0.0, 1.0]
                }
            ]

        save_project_manifest(pid, cur_manifest)
        updated_manifest = cur_manifest

    return {
        "status": "ok",
        "summary": summary,
        "actions": actions,
        "diff": validated_diff,
        "applied_preset": merged_preset,
        "applied_manifest": updated_manifest,
        "can_undo": bool(_project_undo_stacks.get(pid, [])) if pid else False,
        "can_redo": False
    }


@app.post("/api/projects/{project_id}/auto-switch")
def auto_switch_project(project_id: str):
    pid = clean_project_id(project_id)
    cur_manifest = load_project_manifest(pid)
    dur = float(cur_manifest.get("durationSec", 30.0))
    words = cur_manifest.get("words", [])
    impacts = cur_manifest.get("impacts", [])

    # Push undo stack
    if pid not in _project_undo_stacks:
        _project_undo_stacks[pid] = []
    _project_undo_stacks[pid].append(json.loads(json.dumps(cur_manifest)))
    if len(_project_undo_stacks[pid]) > _MAX_HISTORY:
        _project_undo_stacks[pid].pop(0)
    _project_redo_stacks[pid] = []

    # Find reaction windows (streamer scream or hook)
    reaction_intervals = []
    reaction_intervals.append((0.0, min(2.5, dur)))

    for w in words:
        if w.get("style") == "scream":
            s = max(0.0, float(w.get("start", 0)) - 0.2)
            e = min(dur, float(w.get("end", 0)) + 1.2)
            reaction_intervals.append((s, e))

    for imp in impacts:
        t = float(imp.get("time", 0))
        reaction_intervals.append((max(0.0, t - 0.2), min(dur, t + 1.4)))

    reaction_intervals.sort(key=lambda x: x[0])
    merged_reactions = []
    for s, e in reaction_intervals:
        if not merged_reactions:
            merged_reactions.append([s, e])
        else:
            prev = merged_reactions[-1]
            if s <= prev[1] + 0.3:
                prev[1] = max(prev[1], e)
            else:
                merged_reactions.append([s, e])

    # Enforce minimum shot duration of 1.4s
    ranges = []
    cur_t = 0.0
    for s, e in merged_reactions:
        s = round(s, 2)
        e = round(e, 2)
        if s > cur_t:
            gap = round(s - cur_t, 2)
            if gap >= 1.4:
                ranges.append({"start": cur_t, "end": s, "layout": "fullscreen_gameplay", "content": [0, 1]})
                cur_t = s
            else:
                s = cur_t
        shot_dur = round(e - s, 2)
        if shot_dur < 1.4:
            e = min(dur, round(s + 1.4, 2))
        ranges.append({"start": s, "end": e, "layout": "fullscreen_cam", "content": [0, 1]})
        cur_t = e

    if cur_t < dur:
        ranges.append({"start": round(cur_t, 2), "end": round(dur, 2), "layout": "fullscreen_gameplay", "content": [0, 1]})

    cur_manifest["layoutRanges"] = ranges
    if not isinstance(cur_manifest.get("styleConfig"), dict):
        cur_manifest["styleConfig"] = {}
    if not isinstance(cur_manifest["styleConfig"].get("layout"), dict):
        cur_manifest["styleConfig"]["layout"] = {}
    cur_manifest["styleConfig"]["layout"]["name"] = "smart_switch"

    save_project_manifest(pid, cur_manifest)
    return {
        "status": "ok",
        "project_id": pid,
        "layoutRanges": ranges,
        "manifest": cur_manifest,
        "can_undo": True,
        "can_redo": False
    }

# ---------------------------------------------------------------------------
# API: Job Execution & SSE Streaming
# ---------------------------------------------------------------------------
class RunJobPayload(BaseModel):
    action: str  # "stills" | "export" | "analyze"
    project_id: Optional[str] = None
    input_url: Optional[str] = None
    streamer: Optional[str] = None
    preset: Optional[str] = None
    hook_text: Optional[str] = None


def _run_stills_task(job: JobState, project_id: str):
    try:
        pid = clean_project_id(project_id)
        manifest_path = os.path.join(get_shorts_dir(), f"{pid}.manifest.json")
        sheet_path = os.path.join(get_shorts_dir(), f"{pid}_sheet.jpg")

        job.emit({
            "stage": "render",
            "progress": 0.15,
            "log": f"Rendering 5-panel review sheet for {pid}...",
            "done": False,
        })

        render_still_review_sheet(manifest_path, sheet_path)

        job.emit({
            "stage": "render",
            "progress": 1.0,
            "log": "5-panel Review Sheet ready!",
            "done": True,
            "sheet_url": f"/api/media/shorts/{pid}_sheet.jpg?t={int(time.time())}"
        })
    except Exception as e:
        job.emit({
            "done": True,
            "error": str(e),
            "log": f"Error rendering review sheet: {e}"
        })


def _run_export_task(job: JobState, project_id: str):
    try:
        pid = clean_project_id(project_id)
        manifest_path = os.path.join(get_shorts_dir(), f"{pid}.manifest.json")
        raw_mp4 = os.path.join(get_shorts_dir(), f"{pid}_raw_render.mp4")
        final_mp4 = os.path.join(get_shorts_dir(), f"{pid}.mp4")

        # 1. Remotion Render
        job.emit({
            "stage": "render",
            "progress": 0.05,
            "log": f"Starting Remotion render for {pid}...",
            "done": False,
        })

        # Run remotion CLI directly with sub-line parsing for real-time progress
        with open(manifest_path, "r", encoding="utf-8") as mf:
            m_data = json.load(mf)
        dur = float(m_data.get("durationSec", 30.0))
        fps = int(m_data.get("fps", 60))
        total_frames = int(dur * fps)
        job.total_frames = total_frames

        abs_output_mp4 = os.path.abspath(raw_mp4)
        abs_manifest = os.path.abspath(manifest_path)
        remotion_dir = os.path.join(_REPO_ROOT, "remotion")

        cmd = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
            f"npx.cmd remotion render ClipHavocShort '{abs_output_mp4}' --props='{abs_manifest}' "
            f"--gl=swangle --disable-shared-memory-capture --concurrency=2 --crf=15 --pixel-format=yuv420p --x264-preset=fast --jpeg-quality=95"
        ]

        proc = subprocess.Popen(
            cmd,
            cwd=remotion_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace"
        )

        for line in proc.stdout:
            clean_l = line.strip()
            if "Rendered " in clean_l:
                # E.g. "Rendered 450/1800, time remaining: 1m 20s"
                parts = clean_l.split("Rendered ")[-1].split(",")
                frame_part = parts[0].strip()
                eta_part = parts[1].strip() if len(parts) > 1 else ""
                cur_f = 0
                if "/" in frame_part:
                    try:
                        cur_f = int(frame_part.split("/")[0])
                        tot = int(frame_part.split("/")[1])
                        prog = min(0.85, 0.05 + 0.80 * (cur_f / max(1, tot)))
                        job.emit({
                            "stage": "render",
                            "progress": prog,
                            "frame": cur_f,
                            "total_frames": tot,
                            "eta": eta_part,
                            "log": clean_l
                        })
                    except Exception:
                        pass

        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f"Remotion render failed with exit code {proc.returncode}")

        # 2. Master Audio
        job.emit({
            "stage": "master",
            "progress": 0.88,
            "log": "Applying ITU-R BS.1770 -14.0 LUFS broadcast mastering...",
            "done": False
        })

        master_and_remux(raw_mp4, final_mp4, target_lufs=-14.0)

        # 3. Audio QA
        job.emit({
            "stage": "master",
            "progress": 0.96,
            "log": "Running automated Audio QA compliance gate...",
            "done": False
        })
        qa_result = measure_audio_qa(final_mp4, is_master=True)

        # Update metadata
        meta_path = os.path.join(get_shorts_dir(), f"{pid}_metadata.json")
        meta_payload = {
            "output_video": f"output/shorts/{pid}.mp4",
            "manifest_used": f"output/shorts/{pid}.manifest.json",
            "preset_used": m_data.get("styleConfig", {}).get("name", "reach_zero_logo"),
            "audio_qa": qa_result,
            "approved": True
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta_payload, f, indent=2)

        # Clean raw intermediate
        if os.path.isfile(raw_mp4):
            try:
                os.remove(raw_mp4)
            except Exception:
                pass

        job.emit({
            "stage": "master",
            "progress": 1.0,
            "log": f"Export complete! {qa_result.get('qa_line', '')}",
            "qa_result": qa_result,
            "output_video": f"/api/media/shorts/{pid}.mp4?t={int(time.time())}",
            "done": True
        })

    except Exception as e:
        job.emit({
            "done": True,
            "error": str(e),
            "log": f"Error exporting MP4: {e}"
        })


def _run_analyze_task(job: JobState, input_url: str, streamer: str, preset: str, hook_text: Optional[str]):
    try:
        job.emit({"stage": "ingest", "progress": 0.05, "log": f"Ingesting input {input_url}..."})

        # Run pipeline script with line parsing
        cmd = [
            sys.executable,
            os.path.join(_REPO_ROOT, "workflow", "viral_short_pipeline.py"),
            "--input", input_url,
            "--streamer", streamer or "Streamer",
            "--preset", preset or "reach_zero_logo",
            "--engine", "remotion"
        ]
        if hook_text:
            cmd.extend(["--hook-text", hook_text])

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace"
        )

        for line in proc.stdout:
            clean_l = line.strip()
            # Map stdout keywords to stages
            if "audio_first" in clean_l.lower() or "bestaudio" in clean_l.lower():
                job.emit({"stage": "ingest", "progress": 0.10, "log": clean_l})
            elif "downloading section" in clean_l.lower() or "trimming slice" in clean_l.lower():
                job.emit({"stage": "ingest", "progress": 0.20, "log": clean_l})
            elif "Transcribing" in clean_l or "whisper" in clean_l.lower():
                job.emit({"stage": "transcribe", "progress": 0.35, "log": clean_l})
            elif "Gemini" in clean_l or "AI Director" in clean_l or "SFX" in clean_l:
                job.emit({"stage": "direct", "progress": 0.40, "log": clean_l})
            elif "Dead-air" in clean_l or "trimming" in clean_l.lower() or "cutting" in clean_l.lower():
                job.emit({"stage": "cut", "progress": 0.55, "log": clean_l})
            elif "Rendered " in clean_l:
                job.emit({"stage": "render", "progress": 0.75, "log": clean_l})
            elif "mastering" in clean_l.lower() or "LUFS" in clean_l:
                job.emit({"stage": "master", "progress": 0.90, "log": clean_l})
            elif "[Audio QA]" in clean_l:
                job.emit({"stage": "master", "progress": 0.98, "log": clean_l})
            else:
                job.emit({"log": clean_l})

        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f"Pipeline failed with exit code {proc.returncode}")

        job.emit({
            "stage": "master",
            "progress": 1.0,
            "log": "Analysis & generation complete!",
            "done": True
        })

    except Exception as e:
        job.emit({
            "done": True,
            "error": str(e),
            "log": f"Error running pipeline: {e}"
        })


@app.post("/api/jobs/run")
def run_job(payload: RunJobPayload, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())[:8]
    job = JobState(job_id=job_id, action=payload.action)
    _active_jobs[job_id] = job

    if payload.action == "stills":
        if not payload.project_id:
            raise HTTPException(status_code=400, detail="project_id required for stills")
        background_tasks.add_task(_run_stills_task, job, payload.project_id)
    elif payload.action == "export":
        if not payload.project_id:
            raise HTTPException(status_code=400, detail="project_id required for export")
        background_tasks.add_task(_run_export_task, job, payload.project_id)
    elif payload.action == "analyze":
        if not payload.input_url:
            raise HTTPException(status_code=400, detail="input_url required for analyze")
        background_tasks.add_task(_run_analyze_task, job, payload.input_url, payload.streamer or "", payload.preset or "reach_zero_logo", payload.hook_text)
    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: {payload.action}")

    return {"job_id": job_id, "status": "running"}


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str):
    job = _active_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    async def event_generator():
        # Emit current state immediately
        initial_payload = {
            "job_id": job.job_id,
            "action": job.action,
            "stage": job.stage,
            "progress": job.progress,
            "frame": job.frame,
            "total_frames": job.total_frames,
            "eta": job.eta,
            "log": job.log,
            "done": job.done,
            "error": job.error,
            "qa_result": job.qa_result,
            "output_video": job.output_video,
            "sheet_url": job.sheet_url,
        }
        yield f"data: {json.dumps(initial_payload)}\n\n"

        while True:
            try:
                # Wait for next event
                payload = job.event_queue.get_nowait()
                yield f"data: {json.dumps(payload)}\n\n"
                if payload.get("done"):
                    break
            except queue.Empty:
                if job.done:
                    break
                await asyncio.sleep(0.1)

    return StreamingResponse(event_generator(), media_type="text/event-stream")

# ---------------------------------------------------------------------------
# API: HTTP Range-Enabled Media Streaming
# ---------------------------------------------------------------------------
@app.get("/api/media/{folder}/{filename}")
async def stream_media(folder: str, filename: str, request: Request):
    """
    Serves files from output/shorts, output/candidates, or remotion/public/job
    with HTTP 206 Partial Content Range support for smooth video scrubbing.
    """
    if folder == "shorts":
        base_dir = get_shorts_dir()
    elif folder == "candidates":
        base_dir = get_candidates_dir()
    elif folder == "job":
        base_dir = os.path.join(_REPO_ROOT, "remotion", "public", "job")
    else:
        raise HTTPException(status_code=400, detail=f"Invalid media folder: {folder}")

    # Security check: prevent directory traversal
    clean_fn = os.path.basename(filename)
    filepath = os.path.join(base_dir, clean_fn)
    if not os.path.isfile(filepath):
        raise HTTPException(status_code=404, detail=f"File not found: {clean_fn}")

    file_size = os.path.getsize(filepath)
    ext = os.path.splitext(clean_fn)[1].lower()

    content_types = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".json": "application/json"
    }
    content_type = content_types.get(ext, "application/octet-stream")

    range_header = request.headers.get("Range")
    if not range_header or ext not in (".mp4", ".webm", ".wav", ".mp3", ".m4a"):
        # Normal full file response
        return FileResponse(
            filepath,
            media_type=content_type,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(file_size),
                "Access-Control-Allow-Origin": "*",
            }
        )

    # Parse Range Header: bytes=start-end
    try:
        h = range_header.replace("bytes=", "").strip()
        parts = h.split("-")
        start = int(parts[0]) if parts[0] else 0
        end = int(parts[1]) if parts[1] else file_size - 1
        end = min(end, file_size - 1)
        length = end - start + 1
    except Exception:
        raise HTTPException(status_code=416, detail="Invalid Range header")

    def iter_file():
        with open(filepath, "rb") as f:
            f.seek(start)
            remaining = length
            chunk_size = 1024 * 512  # 512 KB chunks
            while remaining > 0:
                read_bytes = min(remaining, chunk_size)
                data = f.read(read_bytes)
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Type": content_type,
        "Access-Control-Allow-Origin": "*",
    }
    return StreamingResponse(iter_file(), status_code=206, headers=headers)


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    cand_dir = get_candidates_dir()
    clean_name = os.path.basename(file.filename or "upload.mp4")
    dest_path = os.path.join(cand_dir, clean_name)

    with open(dest_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    return {
        "status": "ok",
        "filename": clean_name,
        "path": dest_path,
        "size": os.path.getsize(dest_path)
    }

if __name__ == "__main__":
    import uvicorn
    print("\n[studio_server] Starting ClipHavoc Studio Server on http://127.0.0.1:8787...")
    uvicorn.run(app, host="127.0.0.1", port=8787, log_level="info")
