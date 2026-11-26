"""
workflow/studio_server.py

Clean-Room FastAPI + Uvicorn Backend for ClipHavoc Studio:
  - Runs cleanly on http://127.0.0.1:8787
  - Backed by SQLite JobQueue (output/tmp/jobs.sqlite3) with atomic BEGIN IMMEDIATE
    job claiming, strictly 1 heavy render worker, independent cached re-export lane,
    startup interrupted-job recovery, and non-blocking Cancel / Retry + SSE stream.
  - Endpoints:
      GET  /api/health
      GET  /api/jobs
      POST /api/jobs
      POST /api/jobs/{job_id}/cancel
      POST /api/jobs/{job_id}/retry
      GET  /api/jobs/{job_id}/events
      GET  /api/clips
      GET  /api/clips/{clip_id}
      GET  /api/clips/{clip_id}/frame
      POST /api/clips/{clip_id}/reexport
      GET  /api/creators
      POST /api/creators/{name}/layout
      GET  /api/glossary
      POST /api/glossary/add
      GET  /api/presets
      GET  /api/settings
      POST /api/settings
      POST /api/upload
      GET  /api/media/{folder}/{filepath:path}
  - Serves built studio/dist frontend when present without blocking /api routes.
"""

import asyncio
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from workflow.audio_master import master_and_remux
from workflow.audio_qa import measure_audio_qa
from workflow.core.hinglish_captions import (
    DEFAULT_GLOSSARY_PATH,
    add_permanent_glossary_entry,
    apply_glossary,
    load_permanent_glossary,
    sanitize_caption_text,
)
from workflow.core.job_queue import (
    DEFAULT_JOBS_DB_PATH,
    LANE_PIPELINE,
    LANE_REEXPORT,
    JobQueue,
)
from workflow.core.media_guard import probe_best_h264_encoder
from workflow.core.tts_client import DEFAULT_VOICE_REF, DEFAULT_VOICE_REF_TEXT, resolve_qwen_python
from workflow.media_utils import FFMPEG_BIN
from workflow.remotion_bridge import (
    REMOTION_DIR,
    REMOTION_JOB_DIR,
    preprocess_intermediate_panes,
    render_still_review_sheet,
    render_with_remotion,
    sync_assets_to_remotion,
)
from workflow.style_registry import load_preset


# ---------------------------------------------------------------------------
# Paths & Helper Utilities
# ---------------------------------------------------------------------------

def _shorts_dir(repo_root: str = _REPO_ROOT) -> str:
    path = os.path.join(repo_root, "output", "shorts")
    os.makedirs(path, exist_ok=True)
    return path


def _tmp_dir(repo_root: str = _REPO_ROOT) -> str:
    path = os.path.join(repo_root, "output", "tmp")
    os.makedirs(path, exist_ok=True)
    return path


def _candidates_dir(repo_root: str = _REPO_ROOT) -> str:
    path = os.path.join(repo_root, "output", "candidates")
    os.makedirs(path, exist_ok=True)
    return path


def _voices_dir(repo_root: str = _REPO_ROOT) -> str:
    path = os.path.join(repo_root, "assets", "voices")
    os.makedirs(path, exist_ok=True)
    return path


def _creators_path(repo_root: str = _REPO_ROOT) -> str:
    return os.path.join(repo_root, "profiles", "creators.json")


def _settings_path(repo_root: str = _REPO_ROOT) -> str:
    return os.path.join(repo_root, "profiles", "studio_settings.json")


def _presets_dir(repo_root: str = _REPO_ROOT) -> str:
    return os.path.join(repo_root, "presets")


def _env_path(repo_root: str = _REPO_ROOT) -> str:
    return os.path.join(repo_root, ".env")


def _clean_id(cid: str) -> str:
    base = os.path.basename(cid.strip())
    for suffix in (".manifest.json", ".manifest", ".json"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", base)


def _atomic_write_json(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_p = f"{path}.tmp"
    with open(tmp_p, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp_p, path)


def _norm_crop(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    if not raw or not isinstance(raw, dict):
        return None
    x = float(raw.get("x", raw.get("xPct", 0.0)))
    y = float(raw.get("y", raw.get("yPct", 0.0)))
    w = float(raw.get("w", raw.get("wPct", 0.25)))
    h = float(raw.get("h", raw.get("hPct", 0.28)))
    x = round(max(0.0, min(0.95, x)), 4)
    y = round(max(0.0, min(0.95, y)), 4)
    w = round(max(0.05, min(1.0 - x, w)), 4)
    h = round(max(0.05, min(1.0 - y, h)), 4)
    return {
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "xPct": x,
        "yPct": y,
        "wPct": w,
        "hPct": h,
    }


def _find_cached_source_clip(clip_id: str, manifest: Optional[Dict[str, Any]] = None, repo_root: str = _REPO_ROOT) -> Optional[str]:
    candidates: List[str] = [
        os.path.join(_tmp_dir(repo_root), clip_id, "source_clip.mp4"),
        os.path.join(repo_root, "remotion", "public", "job", f"{clip_id}_source.mp4"),
    ]
    if manifest and manifest.get("videoSrc"):
        rel = str(manifest["videoSrc"]).lstrip("/\\")
        candidates.append(os.path.join(repo_root, "remotion", "public", rel))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return None


def _mask_secret(val: str) -> str:
    clean = (val or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}...{clean[-4:]}"


def _read_env_map(env_path: str) -> Dict[str, str]:
    dotenv.load_dotenv(env_path, override=False)
    if os.path.isfile(env_path):
        parsed = dotenv.dotenv_values(env_path)
        return {k: str(v or "") for k, v in parsed.items() if k}
    return {}


def _write_env_updates(env_path: str, updates: Dict[str, str]) -> None:
    lines: List[str] = []
    if os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    remaining = dict(updates)
    new_lines: List[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        k = line.split("=", 1)[0].strip()
        if k in remaining:
            val = remaining.pop(k)
            new_lines.append(f"{k}={val}")
            os.environ[k] = val
        else:
            new_lines.append(line)

    for k, val in remaining.items():
        new_lines.append(f"{k}={val}")
        os.environ[k] = val

    tmp_p = f"{env_path}.tmp"
    with open(tmp_p, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")
    os.replace(tmp_p, env_path)


def _load_studio_settings(repo_root: str = _REPO_ROOT) -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "default_cookie_browser": "none",
        "words_to_avoid": "",
        "default_tts_engine": "qwen3",
        "default_voice_ref": os.path.relpath(DEFAULT_VOICE_REF, _REPO_ROOT).replace("\\", "/"),
        "default_voice_ref_text": os.path.relpath(DEFAULT_VOICE_REF_TEXT, _REPO_ROOT).replace("\\", "/"),
        "default_qwen_model": "1.7b",
        "default_llm_provider": "auto",
    }
    p = _settings_path(repo_root)
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                defaults.update(data)
        except Exception:
            pass
    return defaults


def _save_studio_settings(updates: Dict[str, Any], repo_root: str = _REPO_ROOT) -> Dict[str, Any]:
    current = _load_studio_settings(repo_root)
    allowed = {
        "default_cookie_browser",
        "words_to_avoid",
        "default_tts_engine",
        "default_voice_ref",
        "default_voice_ref_text",
        "default_qwen_model",
        "default_llm_provider",
    }
    for k, v in updates.items():
        if k in allowed and v is not None:
            current[k] = v
    _atomic_write_json(_settings_path(repo_root), current)
    return current


# ---------------------------------------------------------------------------
# Cached Heavy System Health Probes
# ---------------------------------------------------------------------------

_HEALTH_CACHE_LOCK = threading.Lock()
_HEALTH_CACHE: Dict[str, Any] = {"ts": 0.0, "heavy": None}
_HEALTH_TTL_SEC = 45.0


def _probe_heavy_health(force_refresh: bool = False) -> Dict[str, Any]:
    now = time.time()
    with _HEALTH_CACHE_LOCK:
        if not force_refresh and _HEALTH_CACHE["heavy"] and (now - _HEALTH_CACHE["ts"]) < _HEALTH_TTL_SEC:
            return dict(_HEALTH_CACHE["heavy"])

    # 1. FFmpeg
    ffmpeg_ok = False
    ffmpeg_ver = ""
    try:
        res = subprocess.run(
            [FFMPEG_BIN, "-version"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
        )
        if res.returncode == 0:
            ffmpeg_ok = True
            ffmpeg_ver = (res.stdout.splitlines()[0] if res.stdout else "ok").replace("ffmpeg version ", "").split(" Copyright")[0].strip()
    except Exception:
        pass

    # 2. NVENC
    encoder = "libx264"
    nvenc_ok = False
    try:
        encoder = probe_best_h264_encoder(force_reprobe=force_refresh)
        nvenc_ok = encoder == "h264_nvenc"
    except Exception:
        pass

    # 3. Node + Remotion
    node_path = shutil.which("node") or ""
    npx_path = shutil.which("npx.cmd") or shutil.which("npx") or ""
    node_ver = ""
    if node_path:
        try:
            res_n = subprocess.run(
                [node_path, "-v"],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
            )
            if res_n.returncode == 0:
                node_ver = res_n.stdout.strip()
        except Exception:
            pass
    remotion_ready = os.path.isdir(os.path.join(REMOTION_DIR, "node_modules"))

    # 4. Qwen3-TTS (D: cache/venv + CUDA probe)
    qwen_py = resolve_qwen_python()
    qwen_exists = os.path.isfile(qwen_py)
    d_cache_exists = os.path.exists(r"D:\ai-cache") or os.path.exists(r"C:\tools\qwen-tts-env")
    qwen_cuda = False
    if qwen_exists:
        try:
            res_q = subprocess.run(
                [qwen_py, "-c", "import torch; print('CUDA_OK' if torch.cuda.is_available() else 'NO_CUDA')"],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
            )
            qwen_cuda = "CUDA_OK" in (res_q.stdout or "")
        except Exception:
            qwen_cuda = False

    heavy = {
        "ffmpeg": {"ok": ffmpeg_ok, "path": FFMPEG_BIN, "version": ffmpeg_ver},
        "h264_nvenc": {"ok": nvenc_ok, "encoder": encoder},
        "remotion_node": {
            "ok": bool(node_path and npx_path and remotion_ready),
            "node_path": node_path,
            "npx_path": npx_path,
            "node_version": node_ver,
            "remotion_ready": remotion_ready,
        },
        "qwen3_tts": {
            "ok": bool(qwen_exists and d_cache_exists and qwen_cuda),
            "python_path": qwen_py,
            "python_exists": qwen_exists,
            "d_cache_exists": d_cache_exists,
            "cuda_available": qwen_cuda,
            "voice_ref_exists": os.path.isfile(DEFAULT_VOICE_REF),
            "voice_ref_path": DEFAULT_VOICE_REF,
        },
    }
    with _HEALTH_CACHE_LOCK:
        _HEALTH_CACHE["heavy"] = heavy
        _HEALTH_CACHE["ts"] = now
    return dict(heavy)


def compute_health_snapshot(repo_root: str = _REPO_ROOT, refresh: bool = False) -> Dict[str, Any]:
    heavy = _probe_heavy_health(force_refresh=refresh)

    env_vals = _read_env_map(_env_path(repo_root))
    gemini_set = bool(env_vals.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY"))
    groq_set = bool(env_vals.get("GROQ_API_KEY") or os.getenv("GROQ_API_KEY"))

    ollama_url = (env_vals.get("OLLAMA_BASE_URL") or os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").rstrip("/")
    ollama_ok = False
    try:
        with urllib.request.urlopen(f"{ollama_url}/api/tags", timeout=0.45) as resp:
            ollama_ok = resp.status == 200
    except Exception:
        ollama_ok = False

    settings = _load_studio_settings(repo_root)
    pref_llm = str(settings.get("default_llm_provider") or "auto").lower()

    if pref_llm == "groq" and groq_set:
        active_provider = "groq"
        active_model = env_vals.get("GROQ_MODEL") or os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile"
    elif pref_llm == "ollama" and ollama_ok:
        active_provider = "ollama"
        active_model = env_vals.get("OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or "llama3.1"
    elif gemini_set:
        active_provider = "gemini"
        active_model = env_vals.get("DIRECTOR_MODEL") or os.getenv("DIRECTOR_MODEL") or "gemini-3.8-flash"
    elif groq_set:
        active_provider = "groq"
        active_model = env_vals.get("GROQ_MODEL") or os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile"
    elif ollama_ok:
        active_provider = "ollama"
        active_model = env_vals.get("OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or "llama3.1"
    else:
        active_provider = "none"
        active_model = "deterministic"

    disk: Dict[str, Any] = {}
    for drive in ("F:", "D:"):
        drive_root = f"{drive}\\" if sys.platform == "win32" else "/"
        if sys.platform != "win32" and drive == "D:":
            exists = False
        else:
            exists = os.path.exists(drive_root)
        if exists:
            try:
                du = shutil.disk_usage(drive_root)
                disk[drive] = {
                    "exists": True,
                    "free_gb": round(du.free / 1e9, 2),
                    "total_gb": round(du.total / 1e9, 2),
                    "free_bytes": du.free,
                }
            except Exception:
                disk[drive] = {"exists": False, "free_gb": 0.0, "total_gb": 0.0, "free_bytes": 0}
        else:
            disk[drive] = {"exists": False, "free_gb": 0.0, "total_gb": 0.0, "free_bytes": 0}

    return {
        "ok": bool(heavy["ffmpeg"]["ok"] and heavy["remotion_node"]["ok"]),
        "ffmpeg": heavy["ffmpeg"],
        "h264_nvenc": heavy["h264_nvenc"],
        "remotion_node": heavy["remotion_node"],
        "qwen3_tts": heavy["qwen3_tts"],
        "llm": {
            "ok": active_provider != "none",
            "provider": active_provider,
            "model": active_model,
            "configured": {
                "gemini": gemini_set,
                "groq": groq_set,
                "ollama": ollama_ok,
            },
        },
        "disk": disk,
        "timestamp": round(time.time(), 3),
    }


# ---------------------------------------------------------------------------
# Fast Single-Clip Re-Export Executor (Independent Lane)
# ---------------------------------------------------------------------------

def _apply_reexport_edits_to_manifest(
    clip_id: str,
    payload: Dict[str, Any],
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    shorts_dir = _shorts_dir(repo_root)
    manifest_path = os.path.join(shorts_dir, f"{clip_id}.manifest.json")
    if not os.path.isfile(manifest_path):
        raise FileNotFoundError(f"Manifest not found for clip '{clip_id}'")

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    # 1. Geometry & Layout Preset
    if payload.get("facecamCrop") is not None:
        norm_fc = _norm_crop(payload["facecamCrop"])
        if norm_fc:
            manifest["facecamCrop"] = norm_fc

    if payload.get("gameplayCrop") is not None:
        norm_gp = _norm_crop(payload["gameplayCrop"])
        if norm_gp:
            manifest["gameplayCrop"] = norm_gp

    if payload.get("faceSizePercent") is not None:
        manifest["faceSizePercent"] = max(20, min(80, int(payload["faceSizePercent"])))

    if payload.get("facePosition") in ("top", "bottom"):
        manifest["facePosition"] = payload["facePosition"]

    layout_preset = payload.get("layoutPreset")
    if layout_preset:
        norm_layout = "blurred_pillarbox" if layout_preset == "blurred" else str(layout_preset)
        manifest["layoutPreset"] = norm_layout
        manifest.setdefault("styleConfig", {}).setdefault("layout", {})
        manifest["styleConfig"]["layout"]["name"] = norm_layout
        dur = float(manifest.get("durationSec", 30.0))
        manifest["layoutRanges"] = [
            {"start": 0.0, "end": round(dur, 2), "layout": norm_layout, "content": [0.0, 1.0]}
        ]

    # 2. Caption Style Preset
    caption_style = payload.get("captionStyle")
    if caption_style:
        try:
            preset_cfg = load_preset(str(caption_style))
            cur_layout = dict(manifest.get("styleConfig", {}).get("layout") or preset_cfg.get("layout") or {})
            preset_cfg["layout"] = cur_layout
            manifest["styleConfig"] = preset_cfg
            typo = preset_cfg.get("typography", {})
            manifest["textStyle"] = {
                "baseColor": typo.get("inactiveWordColor", "#FFFFFF"),
                "highlightColor": typo.get("accentColor") or typo.get("activeWordColor") or "#FFD400",
                "effect": manifest.get("textStyle", {}).get("effect", "normal"),
            }
        except Exception:
            manifest.setdefault("styleConfig", {})["caption_style"] = str(caption_style)
            manifest["styleConfig"]["name"] = str(caption_style)

    if payload.get("textStyle") and isinstance(payload["textStyle"], dict):
        ts = dict(manifest.get("textStyle") or {})
        ts.update(payload["textStyle"])
        manifest["textStyle"] = ts

    if payload.get("hookCard") is not None and isinstance(payload["hookCard"], dict):
        manifest["hookCard"] = payload["hookCard"]

    if payload.get("preEffect") is not None and isinstance(payload["preEffect"], dict):
        manifest["preEffect"] = payload["preEffect"]

    # 3. Transcript words update (exact timestamp lock + sanitize + glossary)
    if isinstance(payload.get("words"), list):
        perm_glossary = load_permanent_glossary() if payload.get("applyGlossary", True) else {}
        updated_words: List[Dict[str, Any]] = []
        for w in payload["words"]:
            raw_txt = sanitize_caption_text(str(w.get("text") or w.get("word") or ""))
            if not raw_txt:
                continue
            item = {
                "text": raw_txt,
                "start": round(float(w.get("start", 0.0)), 3),
                "end": round(float(w.get("end", float(w.get("start", 0.0)) + 0.25)), 3),
                "style": w.get("style") if w.get("style") in ("normal", "scream", "profanity") else "normal",
            }
            updated_words.append(item)

        if perm_glossary:
            updated_words = apply_glossary(updated_words, perm_glossary)
            for uw in updated_words:
                txt = str(uw.pop("word", None) or uw.get("text") or "").upper()
                uw["text"] = txt

        manifest["words"] = updated_words

    manifest["showSafeZones"] = False
    _atomic_write_json(manifest_path, manifest)
    return manifest


def _execute_reexport_job(
    job: Dict[str, Any],
    progress_cb: Callable[..., None],
    is_cancelled_cb: Callable[[], bool],
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    payload = job.get("payload") or {}
    clip_id = _clean_id(str(payload.get("clip_id") or ""))
    if not clip_id:
        raise ValueError("clip_id missing in reexport payload")

    shorts_dir = _shorts_dir(repo_root)
    tmp_clip_dir = os.path.join(_tmp_dir(repo_root), clip_id)
    os.makedirs(tmp_clip_dir, exist_ok=True)

    progress_cb(stage="Remotion", progress=0.08, log_line=f"[reexport] Updating manifest for {clip_id}...")
    manifest = _apply_reexport_edits_to_manifest(clip_id, payload, repo_root=repo_root)
    manifest_path = os.path.join(shorts_dir, f"{clip_id}.manifest.json")

    cached_src = _find_cached_source_clip(clip_id, manifest, repo_root=repo_root)
    sync_assets_to_remotion()

    # Re-slice intermediate facecam/gameplay panes when layout is split
    eff_layout = manifest.get("layoutPreset") or manifest.get("styleConfig", {}).get("layout", {}).get("name") or "split_50_50"
    if cached_src and eff_layout in ("split_50_50", "split_30_70", "split_42_58") and manifest.get("facecamCrop"):
        progress_cb(stage="Remotion", progress=0.20, log_line=f"[reexport] Re-slicing 1080p panes from cached source...")
        top_src, bot_src = preprocess_intermediate_panes(
            source_clip_path=cached_src,
            facecam_crop=manifest.get("facecamCrop"),
            dest_dir=REMOTION_JOB_DIR,
            job_stem=clip_id,
            layout_preset=eff_layout,
            face_size_percent=int(manifest.get("faceSizePercent") or (30 if eff_layout == "split_30_70" else 50)),
            gameplay_crop=manifest.get("gameplayCrop"),
        )
        manifest["topVideoSrc"] = top_src
        manifest["bottomVideoSrc"] = bot_src
        _atomic_write_json(manifest_path, manifest)

    if is_cancelled_cb():
        return {"cancelled": True}

    raw_mp4 = os.path.join(tmp_clip_dir, f"{clip_id}_remotion_raw.mp4")
    final_mp4 = os.path.join(shorts_dir, f"{clip_id}.mp4")

    progress_cb(stage="Remotion", progress=0.35, log_line=f"[reexport] Starting Remotion re-render for {clip_id} (cached media, 0 Whisper/yt-dlp)...")
    render_with_remotion(manifest_path, raw_mp4)

    if is_cancelled_cb():
        return {"cancelled": True}

    progress_cb(stage="Remotion", progress=0.88, log_line="[reexport] Mastering audio (-14.0 LUFS)...")
    master_and_remux(raw_mp4, final_mp4, target_lufs=-14.0)
    qa_result = measure_audio_qa(final_mp4, is_master=True)

    sheet_url = None
    if payload.get("reviewSheet"):
        progress_cb(stage="Remotion", progress=0.95, log_line="[reexport] Rendering updated 5-panel review sheet...")
        sheet_jpg = os.path.join(shorts_dir, f"{clip_id}_sheet.jpg")
        render_still_review_sheet(manifest_path, sheet_jpg, show_safe_zones=False)
        sheet_url = f"/api/media/shorts/{clip_id}_sheet.jpg?mtime={int(time.time())}"

    meta_path = os.path.join(shorts_dir, f"{clip_id}_metadata.json")
    _atomic_write_json(
        meta_path,
        {
            "output_video": f"output/shorts/{clip_id}.mp4",
            "manifest_used": f"output/shorts/{clip_id}.manifest.json",
            "preset_used": manifest.get("styleConfig", {}).get("name", "viral_pop"),
            "audio_qa": qa_result,
            "reexported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    )

    if os.path.isfile(raw_mp4):
        try:
            os.remove(raw_mp4)
        except Exception:
            pass

    ts = int(time.time())
    return {
        "clip_id": clip_id,
        "video_url": f"/api/media/shorts/{clip_id}.mp4?mtime={ts}",
        "sheet_url": sheet_url,
        "audio_qa": qa_result,
        "manifest_path": manifest_path,
    }


# ---------------------------------------------------------------------------
# Pydantic Request Schemas
# ---------------------------------------------------------------------------

class CreateJobPayload(BaseModel):
    mode: str = "stream_clip"
    input_source: Optional[str] = None
    input_url: Optional[str] = None
    preset: Optional[str] = "split_50_50"
    caption_style: Optional[str] = "viral_pop"
    quality_preset: str = "balanced"
    features: Optional[Dict[str, bool]] = None
    streamer: Optional[str] = None
    hook_text: Optional[str] = None
    game_badge: Optional[str] = None
    watermark: Optional[str] = None
    start: Optional[float] = None
    end: Optional[float] = None
    window_sec: Optional[float] = 35.0
    clip_b: Optional[str] = None
    start_b: Optional[float] = 0.0
    end_b: Optional[float] = None
    label_a: Optional[str] = "BEFORE"
    label_b: Optional[str] = "AFTER"
    audio_source: Optional[str] = "both"
    topic: Optional[str] = None
    words_to_avoid: Optional[Any] = None
    cookies_from_browser: Optional[str] = None
    tts_engine: Optional[str] = None
    voice_ref: Optional[str] = None
    voice_ref_text: Optional[str] = None
    qwen_model: Optional[str] = None
    face_size_percent: Optional[int] = None
    pre_effect: Optional[str] = None
    bgm: Optional[str] = None
    no_sfx: Optional[bool] = False
    render: bool = True
    review_sheet: bool = True
    output_name: Optional[str] = None


class CreatorLayoutPayload(BaseModel):
    facecam_crop: Optional[Dict[str, float]] = None
    facecamCrop: Optional[Dict[str, float]] = None
    gameplay_crop: Optional[Dict[str, float]] = None
    gameplayCrop: Optional[Dict[str, float]] = None
    faceSizePercent: Optional[int] = None
    face_size_percent: Optional[int] = None
    facePosition: Optional[str] = None
    default_layout: Optional[str] = None


class GlossaryAddPayload(BaseModel):
    wrong: str
    right: str


class ReexportPayload(BaseModel):
    facecamCrop: Optional[Dict[str, float]] = None
    gameplayCrop: Optional[Dict[str, float]] = None
    faceSizePercent: Optional[int] = None
    facePosition: Optional[str] = None
    layoutPreset: Optional[str] = None
    captionStyle: Optional[str] = None
    textStyle: Optional[Dict[str, Any]] = None
    hookCard: Optional[Dict[str, Any]] = None
    preEffect: Optional[Dict[str, Any]] = None
    words: Optional[List[Dict[str, Any]]] = None
    applyGlossary: bool = True
    saveCreatorLayout: bool = False
    creatorName: Optional[str] = None
    reviewSheet: bool = False


class SettingsUpdatePayload(BaseModel):
    default_cookie_browser: Optional[str] = None
    words_to_avoid: Optional[str] = None
    default_tts_engine: Optional[str] = None
    default_voice_ref: Optional[str] = None
    default_voice_ref_text: Optional[str] = None
    default_qwen_model: Optional[str] = None
    default_llm_provider: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    GROQ_API_KEY: Optional[str] = None
    OLLAMA_BASE_URL: Optional[str] = None
    OLLAMA_MODEL: Optional[str] = None
    GROQ_MODEL: Optional[str] = None
    DIRECTOR_MODEL: Optional[str] = None


# ---------------------------------------------------------------------------
# App Factory (Supports Live Server & Isolated Tests Cleanly)
# ---------------------------------------------------------------------------

def create_app(
    db_path: Optional[str] = None,
    start_workers: bool = True,
    repo_root: str = _REPO_ROOT,
    reexport_handler: Optional[Callable] = None,
    pipeline_runner_fn: Optional[Callable] = None,
) -> FastAPI:
    queue_ref: Dict[str, Optional[JobQueue]] = {"q": None}

    def get_queue() -> JobQueue:
        if queue_ref["q"] is None:
            jq = JobQueue(
                db_path=db_path or DEFAULT_JOBS_DB_PATH,
                start_worker=start_workers,
                recover_stale=True,
                repo_root=repo_root,
                reexport_handler=reexport_handler or (lambda j, pcb, icb: _execute_reexport_job(j, pcb, icb, repo_root)),
                pipeline_runner_fn=pipeline_runner_fn,
            )
            queue_ref["q"] = jq
        return queue_ref["q"]

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        get_queue()
        yield
        if queue_ref["q"] is not None:
            queue_ref["q"].shutdown(wait=False)
            queue_ref["q"] = None

    application = FastAPI(
        title="ClipHavoc Studio Server",
        version="2.0.0",
        lifespan=lifespan,
    )
    application.state.get_queue = get_queue

    application.add_middleware(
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

    # -----------------------------------------------------------------------
    # 1. Health Endpoint
    # -----------------------------------------------------------------------
    @application.get("/api/health")
    def api_health(refresh: bool = Query(default=False)):
        return compute_health_snapshot(repo_root=repo_root, refresh=refresh)

    # -----------------------------------------------------------------------
    # 2. Job Queue & SSE Endpoints
    # -----------------------------------------------------------------------
    @application.get("/api/jobs")
    def api_list_jobs(limit: int = Query(default=50, ge=1, le=200), status: Optional[str] = None):
        jq = get_queue()
        jobs = jq.list_jobs(limit=limit, status=status)
        active_count = sum(1 for j in jobs if j["status"] in ("queued", "running"))
        return {
            "jobs": jobs,
            "active_count": active_count,
        }

    @application.post("/api/jobs")
    def api_create_job(payload: CreateJobPayload):
        jq = get_queue()
        raw = payload.model_dump()
        input_src = (raw.get("input_source") or raw.get("input_url") or "").strip()
        if not input_src:
            raise HTTPException(status_code=400, detail="input_source is required")
        raw["input_source"] = input_src

        settings = _load_studio_settings(repo_root)
        if not raw.get("cookies_from_browser"):
            raw["cookies_from_browser"] = settings.get("default_cookie_browser")
        if not raw.get("words_to_avoid") and settings.get("words_to_avoid"):
            raw["words_to_avoid"] = settings["words_to_avoid"]
        if not raw.get("tts_engine") and raw.get("mode") in ("faceless_guide", "comparison_split"):
            raw["tts_engine"] = settings.get("default_tts_engine")
        if not raw.get("voice_ref") and settings.get("default_voice_ref"):
            cand_vr = os.path.join(repo_root, str(settings["default_voice_ref"]))
            if os.path.isfile(cand_vr):
                raw["voice_ref"] = cand_vr
        if not raw.get("voice_ref_text") and settings.get("default_voice_ref_text"):
            cand_vrt = os.path.join(repo_root, str(settings["default_voice_ref_text"]))
            if os.path.isfile(cand_vrt):
                raw["voice_ref_text"] = cand_vrt
        if not raw.get("qwen_model"):
            raw["qwen_model"] = settings.get("default_qwen_model", "1.7b")

        job = jq.enqueue(action="create", payload=raw, lane=LANE_PIPELINE, mode=raw["mode"])
        return {"status": "queued", "job_id": job["id"], "job": job}

    @application.get("/api/jobs/{job_id}")
    def api_get_job(job_id: str):
        jq = get_queue()
        job = jq.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        return {"job": job}

    @application.post("/api/jobs/{job_id}/cancel")
    def api_cancel_job(job_id: str):
        jq = get_queue()
        job = jq.cancel_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        return {"status": "ok", "job": job}

    @application.post("/api/jobs/{job_id}/retry")
    def api_retry_job(job_id: str):
        jq = get_queue()
        job = jq.retry_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        return {"status": "ok", "job": job}

    async def _sse_job_generator(job_id: str):
        jq = get_queue()
        initial = jq.get_job(job_id)
        if not initial:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")

        sub_q = jq.subscribe(job_id)
        try:
            yield f"data: {json.dumps(initial)}\n\n"
            if initial["done"]:
                return

            last_heartbeat = time.monotonic()
            while True:
                try:
                    ev = sub_q.get_nowait()
                    yield f"data: {json.dumps(ev)}\n\n"
                    last_heartbeat = time.monotonic()
                    if ev.get("done"):
                        break
                except queue.Empty:
                    cur = jq.get_job(job_id)
                    if cur and cur["done"]:
                        yield f"data: {json.dumps(cur)}\n\n"
                        break
                    if time.monotonic() - last_heartbeat >= 10.0:
                        yield ": keepalive\n\n"
                        last_heartbeat = time.monotonic()
                    await asyncio.sleep(0.15)
        finally:
            jq.unsubscribe(job_id, sub_q)

    @application.get("/api/jobs/{job_id}/events")
    async def api_job_events(job_id: str):
        return StreamingResponse(
            _sse_job_generator(job_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/api/jobs/{job_id}/stream")
    async def api_job_stream_alias(job_id: str):
        return await api_job_events(job_id)

    # -----------------------------------------------------------------------
    # 3. Clips Scanning, Detail, Source Frame & Fast Re-Export
    # -----------------------------------------------------------------------
    def _build_clip_summary(stem: str, manifest_path: str) -> Optional[Dict[str, Any]]:
        try:
            with open(manifest_path, "r", encoding="utf-8") as mf:
                data = json.load(mf)
        except Exception:
            return None

        shorts_dir = _shorts_dir(repo_root)
        mtime = os.path.getmtime(manifest_path)
        iso_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))

        tags = data.get("narratorTags", [])
        hook_card = data.get("hookCard") or {}
        hook_tag = ""
        if isinstance(hook_card, dict) and hook_card.get("text"):
            hook_tag = str(hook_card["text"])
        elif tags and isinstance(tags, list) and isinstance(tags[0], dict):
            hook_tag = str(tags[0].get("text", ""))
        if not hook_tag:
            hook_tag = stem.replace("_", " ").title()

        video_file = os.path.join(shorts_dir, f"{stem}.mp4")
        sheet_file = os.path.join(shorts_dir, f"{stem}_sheet.jpg")
        meta_file = os.path.join(shorts_dir, f"{stem}_metadata.json")
        meta = None
        if os.path.isfile(meta_file):
            try:
                with open(meta_file, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception:
                meta = None

        cached_src = _find_cached_source_clip(stem, data, repo_root=repo_root)
        style_cfg = data.get("styleConfig") or {}
        caption_style = style_cfg.get("caption_style") or style_cfg.get("name") or "viral_pop"
        layout_preset = data.get("layoutPreset") or style_cfg.get("layout", {}).get("name") or "split_50_50"

        return {
            "id": stem,
            "clip_id": stem,
            "title": hook_tag,
            "mode": data.get("mode") or "stream_clip",
            "duration": float(data.get("durationSec", 30.0)),
            "fps": int(data.get("fps", 60)),
            "caption_style": caption_style,
            "layout_preset": layout_preset,
            "face_size_percent": int(data.get("faceSizePercent") or (30 if layout_preset == "split_30_70" else 50)),
            "words_count": len(data.get("words", [])),
            "video_url": f"/api/media/shorts/{stem}.mp4?mtime={int(os.path.getmtime(video_file))}" if os.path.isfile(video_file) else None,
            "sheet_url": f"/api/media/shorts/{stem}_sheet.jpg?mtime={int(os.path.getmtime(sheet_file))}" if os.path.isfile(sheet_file) else None,
            "source_frame_url": f"/api/clips/{stem}/frame" if cached_src else None,
            "has_video": os.path.isfile(video_file),
            "has_sheet": os.path.isfile(sheet_file),
            "has_cached_source": bool(cached_src),
            "audio_qa": meta.get("audio_qa") if isinstance(meta, dict) else None,
            "game_badge": data.get("gameBadge", ""),
            "modified_at": iso_time,
            "modified_timestamp": mtime,
        }

    @application.get("/api/clips")
    def api_list_clips():
        shorts_dir = _shorts_dir(repo_root)
        clips: List[Dict[str, Any]] = []
        for fn in os.listdir(shorts_dir):
            if not fn.endswith(".manifest.json"):
                continue
            stem = fn[:-14]
            summary = _build_clip_summary(stem, os.path.join(shorts_dir, fn))
            if summary:
                clips.append(summary)
        clips.sort(key=lambda c: c["modified_timestamp"], reverse=True)
        return {"clips": clips}

    @application.get("/api/projects")
    def api_list_projects_compat():
        data = api_list_clips()
        return {"projects": data["clips"], "clips": data["clips"]}

    @application.get("/api/clips/{clip_id}")
    def api_get_clip(clip_id: str):
        cid = _clean_id(clip_id)
        shorts_dir = _shorts_dir(repo_root)
        manifest_path = os.path.join(shorts_dir, f"{cid}.manifest.json")
        if not os.path.isfile(manifest_path):
            raise HTTPException(status_code=404, detail=f"Clip '{cid}' not found")

        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        summary = _build_clip_summary(cid, manifest_path) or {}
        return {
            "clip_id": cid,
            "manifest": manifest,
            "summary": summary,
            "glossary": load_permanent_glossary(),
        }

    @application.get("/api/clips/{clip_id}/frame")
    def api_get_clip_frame(clip_id: str, t: float = Query(default=1.0, ge=0.0, le=300.0)):
        cid = _clean_id(clip_id)
        manifest_path = os.path.join(_shorts_dir(repo_root), f"{cid}.manifest.json")
        manifest = None
        if os.path.isfile(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)

        src = _find_cached_source_clip(cid, manifest, repo_root=repo_root)
        if not src:
            raise HTTPException(status_code=404, detail=f"No cached source clip found for '{cid}'")

        out_dir = os.path.join(_tmp_dir(repo_root), cid)
        os.makedirs(out_dir, exist_ok=True)
        frame_jpg = os.path.join(out_dir, f"editor_frame_{int(round(t * 10))}.jpg")
        if not os.path.isfile(frame_jpg):
            cmd = [
                FFMPEG_BIN, "-y", "-v", "error",
                "-ss", f"{t:.2f}",
                "-i", src,
                "-frames:v", "1",
                "-q:v", "2",
                frame_jpg,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if res.returncode != 0 or not os.path.isfile(frame_jpg):
                raise HTTPException(status_code=500, detail=f"Failed extracting frame: {res.stderr.strip()}")

        return FileResponse(frame_jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @application.post("/api/clips/{clip_id}/reexport")
    def api_reexport_clip(clip_id: str, payload: ReexportPayload):
        cid = _clean_id(clip_id)
        manifest_path = os.path.join(_shorts_dir(repo_root), f"{cid}.manifest.json")
        if not os.path.isfile(manifest_path):
            raise HTTPException(status_code=404, detail=f"Clip '{cid}' not found")

        raw = payload.model_dump()
        raw["clip_id"] = cid

        if payload.saveCreatorLayout and payload.creatorName:
            _persist_creator_layout(
                creator_name=payload.creatorName,
                facecam_crop=payload.facecamCrop,
                gameplay_crop=payload.gameplayCrop,
                face_size_percent=payload.faceSizePercent,
                face_position=payload.facePosition,
                default_layout=payload.layoutPreset,
                repo_root=repo_root,
            )

        # Update manifest synchronously first so immediate inspection matches, then enqueue fast Remotion lane
        updated_manifest = _apply_reexport_edits_to_manifest(cid, raw, repo_root=repo_root)
        jq = get_queue()
        job = jq.enqueue(action="reexport", payload=raw, lane=LANE_REEXPORT, mode="reexport")
        return {
            "status": "queued",
            "clip_id": cid,
            "job_id": job["id"],
            "job": job,
            "manifest": updated_manifest,
        }

    # -----------------------------------------------------------------------
    # 4. Creators Layout & Glossary & Presets & Settings
    # -----------------------------------------------------------------------
    def _load_creators(repo_root_p: str = _REPO_ROOT) -> Dict[str, Any]:
        c_path = _creators_path(repo_root_p)
        if not os.path.isfile(c_path):
            return {"creators": {}}
        with open(c_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "creators" not in data or not isinstance(data["creators"], dict):
            data["creators"] = {}
        return data

    def _persist_creator_layout(
        creator_name: str,
        facecam_crop: Optional[Dict[str, Any]] = None,
        gameplay_crop: Optional[Dict[str, Any]] = None,
        face_size_percent: Optional[int] = None,
        face_position: Optional[str] = None,
        default_layout: Optional[str] = None,
        repo_root: str = _REPO_ROOT,
        **_: Any,
    ) -> Dict[str, Any]:
        data = _load_creators(repo_root)
        creators = data["creators"]

        target_key = None
        q = creator_name.strip().lower()
        for k, v in creators.items():
            if q in (k.lower(), str(v.get("name", "")).lower(), str(v.get("handle", "")).lower().lstrip("@")):
                target_key = k
                break
        if target_key is None:
            target_key = creator_name.strip()
            creators[target_key] = {
                "name": target_key,
                "handle": f"@{re.sub(r'[^a-zA-Z0-9_]', '', target_key)}",
                "region": "intl",
                "spoken_language": "en",
                "default_style": "viral_split_topcam",
                "default_credit": "none",
                "hook_mode": "auto",
                "tags": ["#Gaming", "#Shorts"],
            }

        profile = creators[target_key]
        if facecam_crop is not None:
            norm_fc = _norm_crop(facecam_crop)
            if norm_fc:
                profile["facecam_crop"] = {
                    "xPct": norm_fc["xPct"],
                    "yPct": norm_fc["yPct"],
                    "wPct": norm_fc["wPct"],
                    "hPct": norm_fc["hPct"],
                }
        if gameplay_crop is not None:
            norm_gp = _norm_crop(gameplay_crop)
            if norm_gp:
                profile["gameplay_crop"] = {
                    "xPct": norm_gp["xPct"],
                    "yPct": norm_gp["yPct"],
                    "wPct": norm_gp["wPct"],
                    "hPct": norm_gp["hPct"],
                }
        if face_size_percent is not None:
            profile["faceSizePercent"] = max(20, min(80, int(face_size_percent)))
        if face_position in ("top", "bottom"):
            profile["facePosition"] = face_position
        if default_layout:
            profile["default_layout"] = default_layout

        _atomic_write_json(_creators_path(repo_root), data)
        return profile

    @application.get("/api/creators")
    def api_list_creators():
        data = _load_creators(repo_root)
        return {"creators": data["creators"]}

    @application.post("/api/creators/{name}/layout")
    def api_save_creator_layout(name: str, payload: CreatorLayoutPayload):
        fc = payload.facecam_crop or payload.facecamCrop
        gp = payload.gameplay_crop or payload.gameplayCrop
        fsp = payload.faceSizePercent if payload.faceSizePercent is not None else payload.face_size_percent
        if fc is None and gp is None and fsp is None:
            raise HTTPException(status_code=400, detail="Provide facecam_crop, gameplay_crop, or faceSizePercent")

        profile = _persist_creator_layout(
            creator_name=name,
            facecam_crop=fc,
            gameplay_crop=gp,
            face_size_percent=fsp,
            face_position=payload.facePosition,
            default_layout=payload.default_layout,
            repo_root=repo_root,
        )
        return {"status": "ok", "creator": name, "profile": profile}

    @application.get("/api/glossary")
    def api_get_glossary():
        return {"glossary": load_permanent_glossary(), "path": DEFAULT_GLOSSARY_PATH}

    @application.post("/api/glossary/add")
    def api_add_glossary(payload: GlossaryAddPayload):
        try:
            updated = add_permanent_glossary_entry(payload.wrong, payload.right)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "status": "ok",
            "added": {"wrong": payload.wrong.strip().lower(), "right": payload.right.strip()},
            "glossary": updated,
        }

    @application.get("/api/presets")
    def api_list_presets():
        p_dir = _presets_dir(repo_root)
        items: List[Dict[str, Any]] = []
        if os.path.isdir(p_dir):
            for fn in os.listdir(p_dir):
                if not fn.endswith(".json"):
                    continue
                stem = fn[:-5]
                try:
                    with open(os.path.join(p_dir, fn), "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                    items.append(
                        {
                            "id": stem,
                            "name": cfg.get("name", stem),
                            "caption_style": cfg.get("caption_style", stem),
                            "description": cfg.get("description", ""),
                            "config": cfg,
                        }
                    )
                except Exception:
                    continue
        order = ["viral_pop", "gaming_hype", "glow_pill", "reach_zero_logo", "minimal_bar", "clean_authority"]
        items.sort(key=lambda x: order.index(x["id"]) if x["id"] in order else 99)
        return {"presets": items}

    @application.get("/api/settings")
    def api_get_settings():
        settings = _load_studio_settings(repo_root)
        env_vals = _read_env_map(_env_path(repo_root))
        secret_keys = ("GEMINI_API_KEY", "GROQ_API_KEY")
        plain_keys = ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "GROQ_MODEL", "DIRECTOR_MODEL")

        keys_info: Dict[str, Any] = {}
        for sk in secret_keys:
            raw_v = env_vals.get(sk) or os.getenv(sk) or ""
            keys_info[sk] = {"set": bool(raw_v), "masked": _mask_secret(raw_v)}
        for pk in plain_keys:
            keys_info[pk] = env_vals.get(pk) or os.getenv(pk) or ""

        voices_dir = _voices_dir(repo_root)
        voices = sorted(os.listdir(voices_dir)) if os.path.isdir(voices_dir) else []
        health = compute_health_snapshot(repo_root=repo_root, refresh=False)

        return {
            "settings": settings,
            "env": keys_info,
            "voices": voices,
            "storage": {
                "repo_root": repo_root,
                "output_shorts": _shorts_dir(repo_root),
                "output_tmp": _tmp_dir(repo_root),
                "qwen_python": resolve_qwen_python(),
                "d_cache": r"D:\ai-cache" if os.path.exists(r"D:\ai-cache") else "",
                "disk": health["disk"],
            },
        }

    @application.post("/api/settings")
    def api_update_settings(payload: SettingsUpdatePayload):
        data = payload.model_dump(exclude_none=True)
        saved = _save_studio_settings(data, repo_root=repo_root)

        env_updates: Dict[str, str] = {}
        for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OLLAMA_BASE_URL", "OLLAMA_MODEL", "GROQ_MODEL", "DIRECTOR_MODEL"):
            if k in data:
                val = str(data[k]).strip()
                # Never overwrite a real key with its masked preview
                if "..." in val or val.startswith("****"):
                    continue
                if val:
                    env_updates[k] = val

        if env_updates:
            _write_env_updates(_env_path(repo_root), env_updates)

        return api_get_settings()

    # -----------------------------------------------------------------------
    # 5. File Upload & HTTP Range Media Serving
    # -----------------------------------------------------------------------
    @application.post("/api/upload")
    async def api_upload(
        file: UploadFile = File(...),
        kind: str = Query(default="video"),
    ):
        clean_name = re.sub(r"[^a-zA-Z0-9._\-]", "_", os.path.basename(file.filename or "upload.mp4"))
        if kind == "voice":
            dest_dir = _voices_dir(repo_root)
        else:
            dest_dir = _candidates_dir(repo_root)
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, clean_name)

        with open(dest_path, "wb") as buf:
            shutil.copyfileobj(file.file, buf)

        return {
            "status": "ok",
            "filename": clean_name,
            "path": dest_path,
            "size": os.path.getsize(dest_path),
            "kind": kind,
        }

    @application.get("/api/media/{folder}/{filepath:path}")
    async def api_stream_media(folder: str, filepath: str, request: Request):
        folder_map = {
            "shorts": _shorts_dir(repo_root),
            "candidates": _candidates_dir(repo_root),
            "job": os.path.join(repo_root, "remotion", "public", "job"),
            "tmp": _tmp_dir(repo_root),
            "voices": _voices_dir(repo_root),
        }
        if folder not in folder_map:
            raise HTTPException(status_code=400, detail=f"Invalid media folder: {folder}")

        base_dir = os.path.abspath(folder_map[folder])
        resolved = os.path.abspath(os.path.join(base_dir, filepath))
        if not resolved.startswith(base_dir + os.sep) and resolved != base_dir:
            raise HTTPException(status_code=403, detail="Invalid media path")
        if not os.path.isfile(resolved):
            raise HTTPException(status_code=404, detail=f"File not found: {filepath}")

        file_size = os.path.getsize(resolved)
        ext = os.path.splitext(resolved)[1].lower()
        content_types = {
            ".mp4": "video/mp4",
            ".webm": "video/webm",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4",
            ".json": "application/json",
            ".txt": "text/plain; charset=utf-8",
        }
        content_type = content_types.get(ext, "application/octet-stream")

        range_header = request.headers.get("Range")
        if not range_header or ext not in (".mp4", ".webm", ".wav", ".mp3", ".m4a"):
            return FileResponse(
                resolved,
                media_type=content_type,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(file_size),
                    "Access-Control-Allow-Origin": "*",
                },
            )

        try:
            h = range_header.replace("bytes=", "").strip()
            parts = h.split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
            start = max(0, min(start, file_size - 1))
            end = max(start, min(end, file_size - 1))
            length = end - start + 1
        except Exception:
            raise HTTPException(status_code=416, detail="Invalid Range header")

        def iter_file():
            with open(resolved, "rb") as f:
                f.seek(start)
                rem = length
                chunk_size = 512 * 1024
                while rem > 0:
                    data = f.read(min(rem, chunk_size))
                    if not data:
                        break
                    rem -= len(data)
                    yield data

        return StreamingResponse(
            iter_file(),
            status_code=206,
            headers={
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
                "Content-Type": content_type,
                "Access-Control-Allow-Origin": "*",
            },
        )

    # -----------------------------------------------------------------------
    # 6. Built Studio SPA Serving (studio/dist)
    # -----------------------------------------------------------------------
    dist_dir = os.path.join(repo_root, "studio", "dist")
    assets_dir = os.path.join(dist_dir, "assets")
    index_html = os.path.join(dist_dir, "index.html")

    if os.path.isdir(assets_dir):
        application.mount("/assets", StaticFiles(directory=assets_dir), name="studio_assets")

    @application.get("/", include_in_schema=False)
    def serve_spa_root():
        if os.path.isfile(index_html):
            return FileResponse(index_html, media_type="text/html")
        return JSONResponse({"service": "ClipHavoc Studio API", "status": "running", "frontend_built": False})

    @application.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        cand = os.path.abspath(os.path.join(dist_dir, full_path))
        if os.path.isdir(dist_dir) and cand.startswith(os.path.abspath(dist_dir) + os.sep) and os.path.isfile(cand):
            return FileResponse(cand)
        if os.path.isfile(index_html):
            return FileResponse(index_html, media_type="text/html")
        raise HTTPException(status_code=404, detail="Frontend not built yet. Run npm run build in studio/.")

    return application


app = create_app()


if __name__ == "__main__":
    import uvicorn

    print("\n[studio_server] Starting ClipHavoc Studio Server on http://127.0.0.1:8787...")
    uvicorn.run(app, host="127.0.0.1", port=8787, log_level="info")
