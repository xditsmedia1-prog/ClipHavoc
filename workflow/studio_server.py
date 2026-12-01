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
import html
import json
import logging
import os

logger = logging.getLogger(__name__)
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from workflow.audio_master import master_and_remux
from workflow.audio_qa import measure_audio_qa
from workflow.core.fast_ingest import probe_youtube_metadata
from workflow.core.hinglish_captions import (
    DEFAULT_GLOSSARY_PATH,
    add_permanent_glossary_entry,
    apply_glossary,
    export_srt,
    load_permanent_glossary,
    sanitize_caption_text,
)
from workflow.core.job_queue import (
    DEFAULT_JOBS_DB_PATH,
    LANE_PIPELINE,
    LANE_REEXPORT,
    JobQueue,
)
from workflow.core.live_radar import (
    capture_live_recent_segment,
    fetch_live_streams,
    load_watchlist,
    update_watchlist,
)
from workflow.core.publisher import (
    PUBLISH_PLATFORMS,
    PublishQueue,
    build_youtube_oauth_url,
    exchange_youtube_oauth_code,
    get_accounts_overview,
    save_platform_config,
    test_instagram_connection,
    test_webhook_connection,
    test_youtube_connection,
    verify_and_consume_youtube_oauth_state,
)
from workflow.core.storage_cleaner import (
    _all_manifests_refs,
    delete_clips,
    get_drive_telemetry,
    get_storage_summary,
    inspect_clip_footprint,
    purge_orphan_temp,
    resolve_ai_cache_root,
)
from workflow.core.media_guard import probe_best_h264_encoder
from workflow.core.tts_client import DEFAULT_VOICE_REF, DEFAULT_VOICE_REF_TEXT, resolve_qwen_python
from workflow.media_utils import FFMPEG_BIN, probe_media
from workflow.remotion_bridge import (
    REMOTION_DIR,
    REMOTION_JOB_DIR,
    extract_preview_frame,
    prepare_paced_clip_source,
    preprocess_intermediate_panes,
    render_still_review_sheet,
    render_with_remotion,
    sync_assets_to_remotion,
)
from workflow.style_registry import load_preset, resolve_text_style_colors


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


_ALLOWED_SOURCE_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}


def _is_within_dir(real_path: str, real_base: str) -> bool:
    np = os.path.normcase(real_path)
    nb = os.path.normcase(real_base)
    if np == nb:
        return False
    try:
        return os.path.commonpath([nb, np]) == nb
    except ValueError:
        return False


def _is_safe_source_video_path(cand_path: str, repo_root: str = _REPO_ROOT) -> Optional[str]:
    """
    Validate that `cand_path` resolves via `os.path.realpath` to a real video file
    strictly inside `<repo_root>/output/` or `<repo_root>/remotion/public/job/`
    and never inside `tokens/` or non-video files.
    """
    if not cand_path or not str(cand_path).strip():
        return None
    try:
        real_p = os.path.realpath(str(cand_path).strip())
    except OSError:
        return None
    if not os.path.isfile(real_p):
        return None
    if os.path.splitext(real_p)[1].lower() not in _ALLOWED_SOURCE_VIDEO_EXTS:
        return None

    real_output = os.path.realpath(os.path.join(repo_root, "output"))
    real_remotion_job = os.path.realpath(os.path.join(repo_root, "remotion", "public", "job"))
    real_tokens = os.path.realpath(os.path.join(repo_root, "output", "tmp", "tokens"))

    if _is_within_dir(real_p, real_tokens) or os.path.normcase(real_p) == os.path.normcase(real_tokens):
        return None

    if _is_within_dir(real_p, real_output):
        rel_parts = os.path.relpath(real_p, real_output).split(os.sep)
        if any(part.lower() == "tokens" for part in rel_parts):
            return None
        return real_p

    if _is_within_dir(real_p, real_remotion_job):
        return real_p

    return None


def _expand_source_candidates(raw_val: Optional[str], repo_root: str) -> List[str]:
    s = str(raw_val or "").strip()
    if not s:
        return []
    if os.path.isabs(s):
        return [s]
    rel_clean = s.lstrip("/\\")
    return [
        os.path.join(repo_root, "remotion", "public", rel_clean),
        os.path.join(repo_root, rel_clean),
    ]


def _resolve_clip_source_video(
    clip_id: str,
    manifest: Optional[Dict[str, Any]] = None,
    side: Optional[str] = None,
    repo_root: str = _REPO_ROOT,
) -> Optional[str]:
    """
    Safely resolve the underlying playable MP4 source for `clip_id` (and optional
    `side=a|b` for comparison_split clips), enforcing realpath containment.
    """
    side_norm = (side or "").strip().lower()
    m = manifest if isinstance(manifest, dict) else {}
    comp = m.get("comparison") if isinstance(m.get("comparison"), dict) else {}
    candidates: List[str] = []

    if side_norm == "b":
        candidates.extend(_expand_source_candidates(comp.get("bottomSrc"), repo_root))
        candidates.extend(_expand_source_candidates(m.get("bottomVideoSrc"), repo_root))
        candidates.append(os.path.join(repo_root, "remotion", "public", "job", f"{clip_id}_comp_bottom.mp4"))
    else:
        if side_norm == "a":
            candidates.extend(_expand_source_candidates(comp.get("topSrc"), repo_root))
            candidates.extend(_expand_source_candidates(m.get("topVideoSrc"), repo_root))
            candidates.append(os.path.join(repo_root, "remotion", "public", "job", f"{clip_id}_comp_top.mp4"))
        candidates.extend(_expand_source_candidates(m.get("sourceClipPath"), repo_root))
        if not side_norm and comp:
            candidates.extend(_expand_source_candidates(comp.get("topSrc"), repo_root))
        candidates.append(os.path.join(_tmp_dir(repo_root), clip_id, "source_clip.mp4"))
        candidates.append(os.path.join(repo_root, "remotion", "public", "job", f"{clip_id}_source.mp4"))
        candidates.extend(_expand_source_candidates(m.get("videoSrc"), repo_root))
        candidates.append(os.path.join(_shorts_dir(repo_root), f"{clip_id}.mp4"))

    for cand in candidates:
        safe = _is_safe_source_video_path(cand, repo_root=repo_root)
        if safe:
            return safe
    return None


def _find_cached_source_clip(clip_id: str, manifest: Optional[Dict[str, Any]] = None, repo_root: str = _REPO_ROOT) -> Optional[str]:
    candidates: List[str] = []
    if manifest and manifest.get("sourceClipPath"):
        candidates.append(str(manifest["sourceClipPath"]))
    candidates.extend([
        os.path.join(_tmp_dir(repo_root), clip_id, "source_clip.mp4"),
        os.path.join(repo_root, "remotion", "public", "job", f"{clip_id}_source.mp4"),
    ])
    if manifest and manifest.get("videoSrc"):
        rel = str(manifest["videoSrc"]).lstrip("/\\")
        candidates.append(os.path.join(repo_root, "remotion", "public", rel))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return None


def _get_or_create_placeholder_png(repo_root: str = _REPO_ROOT) -> str:
    """Create and return a clean 1280x720 dark slate PNG placeholder (never HTTP 404)."""
    import struct
    import zlib

    out_path = os.path.join(_tmp_dir(repo_root), "_placeholder_16x9.png")
    if os.path.isfile(out_path) and os.path.getsize(out_path) > 100:
        return out_path

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    w, h = 640, 360
    raw_row = b"\x00" + (b"\x14\x16\x1e" * w)
    raw_img = raw_row * h

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw_img, level=6))
        + chunk(b"IEND", b"")
    )
    with open(out_path, "wb") as f:
        f.write(png_bytes)
    return out_path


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
            if val == "":
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        else:
            new_lines.append(line)

    for k, val in remaining.items():
        new_lines.append(f"{k}={val}")
        if val == "":
            os.environ.pop(k, None)
        else:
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
        "cliphavoc_hinglish_model": "",
    }
    p = _settings_path(repo_root)
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                defaults.update(data)
        except Exception as exc:
            logger.warning("Failed reading Studio settings %s: %s", p, exc)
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
        "cliphavoc_hinglish_model",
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
    except Exception as exc:
        logger.debug("FFmpeg version probe failed: %s", exc)

    # 2. NVENC
    encoder = "libx264"
    nvenc_ok = False
    try:
        encoder = probe_best_h264_encoder(force_reprobe=force_refresh)
        nvenc_ok = encoder == "h264_nvenc"
    except Exception as exc:
        logger.debug("NVENC probe failed: %s", exc)

    # 3. Node + Remotion
    node_path = shutil.which("node") or ""
    preferred_npx = "npx.cmd" if os.name == "nt" else "npx"
    npx_path = shutil.which(preferred_npx) or shutil.which("npx") or ""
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
        except Exception as exc:
            logger.debug("Node version probe failed: %s", exc)
    remotion_ready = os.path.isdir(os.path.join(REMOTION_DIR, "node_modules"))

    # 4. Qwen3-TTS (portable cache/venv + CUDA probe)
    qwen_py = resolve_qwen_python()
    qwen_exists = bool(qwen_py and os.path.isfile(qwen_py))
    cache_root = resolve_ai_cache_root()
    d_cache_exists = os.path.exists(cache_root) or os.path.exists(r"C:\tools\qwen-tts-env")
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

    def _has_env_key(key: str) -> bool:
        val = env_vals[key] if key in env_vals else (os.getenv(key) or "")
        return bool(str(val).strip())

    gemini_set = _has_env_key("GEMINI_API_KEY")
    groq_set = _has_env_key("GROQ_API_KEY")
    openai_set = _has_env_key("OPENAI_API_KEY")

    ollama_url = (env_vals.get("OLLAMA_BASE_URL") or os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").rstrip("/")
    ollama_ok = False
    try:
        with urllib.request.urlopen(f"{ollama_url}/api/tags", timeout=0.45) as resp:
            ollama_ok = resp.status == 200
    except Exception:
        ollama_ok = False

    settings = _load_studio_settings(repo_root)
    pref_llm = str(settings.get("default_llm_provider") or "auto").lower()

    gemini_model = env_vals.get("DIRECTOR_MODEL") or os.getenv("DIRECTOR_MODEL") or "gemini-3.5-flash-lite"
    groq_model = env_vals.get("GROQ_MODEL") or os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile"
    openai_model = env_vals.get("OPENAI_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
    ollama_model = env_vals.get("OLLAMA_MODEL") or os.getenv("OLLAMA_MODEL") or "llama3.1"

    if pref_llm == "gemini" and gemini_set:
        active_provider, active_model = "gemini", gemini_model
    elif pref_llm == "groq" and groq_set:
        active_provider, active_model = "groq", groq_model
    elif pref_llm == "openai" and openai_set:
        active_provider, active_model = "openai", openai_model
    elif pref_llm == "ollama" and ollama_ok:
        active_provider, active_model = "ollama", ollama_model
    elif gemini_set:
        active_provider, active_model = "gemini", gemini_model
    elif groq_set:
        active_provider, active_model = "groq", groq_model
    elif openai_set:
        active_provider, active_model = "openai", openai_model
    elif ollama_ok:
        active_provider, active_model = "ollama", ollama_model
    else:
        active_provider, active_model = "none", "deterministic"

    telem = get_drive_telemetry(repo_root=repo_root, env_vals=env_vals)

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
                "openai": openai_set,
                "ollama": ollama_ok,
            },
        },
        "workspace_drive": telem["workspace_drive"],
        "workspace_free_gb": telem["workspace_free_gb"],
        "cache_drive": telem["cache_drive"],
        "cache_free_gb": telem["cache_free_gb"],
        "disk": telem["disk"],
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
            manifest["textStyle"] = resolve_text_style_colors(
                caption_style,
                preset_cfg,
                effect=manifest.get("textStyle", {}).get("effect", "normal"),
            )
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

    # Pacing, Segments & Trim fields (non-destructive)
    max_src_dur = float(manifest.get("sourceDurationSec") or 0.0)
    if payload.get("trimStartSec") is not None:
        ts_val = round(max(0.0, float(payload["trimStartSec"])), 3)
        if max_src_dur > 0.0:
            ts_val = min(max_src_dur, ts_val)
        manifest["trimStartSec"] = ts_val
    if payload.get("trimEndSec") is not None:
        te_val = round(max(0.5, float(payload["trimEndSec"])), 3)
        if max_src_dur > 0.0:
            te_val = min(max_src_dur, te_val)
        manifest["trimEndSec"] = te_val
    if "segments" in payload:
        raw_segs = payload.get("segments")
        cleaned_segs: List[Dict[str, Any]] = []
        if isinstance(raw_segs, list):
            for idx, seg in enumerate(raw_segs):
                if not isinstance(seg, dict):
                    continue
                try:
                    s_v = max(0.0, float(seg.get("start", 0.0)))
                    e_v = max(0.0, float(seg.get("end", 0.0)))
                except (TypeError, ValueError):
                    continue
                if max_src_dur > 0.0:
                    s_v = min(max_src_dur, s_v)
                    e_v = min(max_src_dur, e_v)
                if e_v - s_v >= 0.05:
                    cleaned_segs.append({
                        "id": str(seg.get("id") or f"seg_{idx + 1}"),
                        "start": round(s_v, 3),
                        "end": round(e_v, 3),
                    })
        manifest["segments"] = cleaned_segs
        if cleaned_segs:
            manifest["durationSec"] = round(sum(s["end"] - s["start"] for s in cleaned_segs), 2)
        elif max_src_dur > 0.0 and manifest.get("trimEndSec") is not None:
            t_in = float(manifest.get("trimStartSec") or 0.0)
            t_out = float(manifest.get("trimEndSec") or max_src_dur)
            manifest["durationSec"] = round(max(0.5, t_out - t_in), 2)
    elif max_src_dur > 0.0 and (payload.get("trimStartSec") is not None or payload.get("trimEndSec") is not None):
        if not (isinstance(manifest.get("segments"), list) and len(manifest["segments"]) > 0):
            t_in = float(manifest.get("trimStartSec") or 0.0)
            t_out = float(manifest.get("trimEndSec") or max_src_dur)
            manifest["durationSec"] = round(max(0.5, t_out - t_in), 2)

    if payload.get("pacingMode") in ("raw", "normal", "tight"):
        manifest["pacingMode"] = payload["pacingMode"]
    if payload.get("playbackSpeed") is not None:
        manifest["playbackSpeed"] = round(max(1.0, min(1.25, float(payload["playbackSpeed"]))), 2)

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
    proc_cb: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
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
    if not cached_src:
        raise FileNotFoundError(f"Cached source video missing for '{clip_id}'")
    sync_assets_to_remotion(repo_root=repo_root)
    eff_remotion_job_dir = os.path.join(repo_root, "remotion", "public", "job")

    # Non-destructive pacing / trim / segments / speed transform for Remotion render
    paced_dest = os.path.join(tmp_clip_dir, f"{clip_id}_paced_export.mp4")
    render_src_path, paced_words, paced_dur = prepare_paced_clip_source(
        source_clip_path=cached_src,
        raw_words=manifest.get("words", []),
        dest_video_path=paced_dest,
        trim_start_sec=float(manifest.get("trimStartSec") or 0.0),
        trim_end_sec=manifest.get("trimEndSec"),
        pacing_mode=str(manifest.get("pacingMode") or "normal"),
        playback_speed=float(manifest.get("playbackSpeed") or 1.0),
        segments=manifest.get("segments"),
    )

    render_manifest = json.loads(json.dumps(manifest))
    target_video_name = f"{clip_id}_source.mp4"
    dest_remotion_src = os.path.join(eff_remotion_job_dir, target_video_name)
    os.makedirs(eff_remotion_job_dir, exist_ok=True)
    if os.path.abspath(render_src_path) != os.path.abspath(dest_remotion_src):
        shutil.copy2(render_src_path, dest_remotion_src)
    render_manifest["videoSrc"] = f"job/{target_video_name}"
    render_manifest["words"] = paced_words
    render_manifest["durationSec"] = paced_dur
    render_manifest["layoutRanges"] = [
        {
            "start": 0.0,
            "end": paced_dur,
            "layout": render_manifest.get("layoutPreset") or "split_50_50",
            "content": [0.0, 1.0],
        }
    ]

    # Re-slice intermediate facecam/gameplay panes when layout is split
    eff_layout = render_manifest.get("layoutPreset") or render_manifest.get("styleConfig", {}).get("layout", {}).get("name") or "split_50_50"
    if eff_layout in ("split_50_50", "split_30_70", "split_42_58") and render_manifest.get("facecamCrop"):
        progress_cb(stage="Remotion", progress=0.22, log_line="[reexport] Slicing 1080p split panes from cached source...")
        top_src, bot_src = preprocess_intermediate_panes(
            source_clip_path=render_src_path,
            facecam_crop=render_manifest.get("facecamCrop"),
            dest_dir=eff_remotion_job_dir,
            job_stem=clip_id,
            layout_preset=eff_layout,
            face_size_percent=int(render_manifest.get("faceSizePercent") or (30 if eff_layout == "split_30_70" else 50)),
            gameplay_crop=render_manifest.get("gameplayCrop"),
        )
        render_manifest["topVideoSrc"] = top_src
        render_manifest["bottomVideoSrc"] = bot_src
        manifest["topVideoSrc"] = top_src
        manifest["bottomVideoSrc"] = bot_src
    else:
        render_manifest["topVideoSrc"] = ""
        render_manifest["bottomVideoSrc"] = ""

    render_props_path = os.path.join(tmp_clip_dir, f"{clip_id}_render_props.json")
    _atomic_write_json(render_props_path, render_manifest)

    if is_cancelled_cb():
        return {"cancelled": True}

    raw_mp4 = os.path.join(tmp_clip_dir, f"{clip_id}_remotion_raw.mp4")
    final_mp4 = os.path.join(shorts_dir, f"{clip_id}.mp4")

    progress_cb(stage="Remotion", progress=0.35, log_line=f"[reexport] Rendering {clip_id} via Remotion (0 Whisper/yt-dlp)...")
    render_with_remotion(render_props_path, raw_mp4, proc_cb=proc_cb)

    if is_cancelled_cb():
        return {"cancelled": True}

    progress_cb(stage="Remotion", progress=0.88, log_line="[reexport] Mastering audio (-14.0 LUFS)...")
    master_and_remux(raw_mp4, final_mp4, target_lufs=-14.0)
    qa_result = measure_audio_qa(final_mp4, is_master=True)

    srt_path = os.path.splitext(final_mp4)[0] + ".srt"
    export_srt(paced_words or manifest.get("words") or [], srt_path)

    manifest["status"] = "exported"
    manifest["audioQa"] = {
        "status": qa_result.get("status", "PASS"),
        "integrated_lufs": qa_result.get("integrated_lufs"),
        "true_peak_dbtp": qa_result.get("true_peak_dbtp"),
        "lra_lu": qa_result.get("lra_lu"),
        "warnings": qa_result.get("warnings") or [],
    }
    _atomic_write_json(manifest_path, manifest)

    sheet_url = None
    if payload.get("reviewSheet"):
        progress_cb(stage="Remotion", progress=0.95, log_line="[reexport] Rendering 5-panel review sheet...")
        sheet_jpg = os.path.join(shorts_dir, f"{clip_id}_sheet.jpg")
        render_still_review_sheet(render_props_path, sheet_jpg, show_safe_zones=False)
        sheet_url = f"/api/media/shorts/{clip_id}_sheet.jpg?mtime={int(time.time())}"

    meta_path = os.path.join(shorts_dir, f"{clip_id}_metadata.json")
    _atomic_write_json(
        meta_path,
        {
            "output_video": f"output/shorts/{clip_id}.mp4",
            "manifest_used": f"output/shorts/{clip_id}.manifest.json",
            "preset_used": manifest.get("styleConfig", {}).get("name", "viral_pop"),
            "audio_qa": qa_result,
            "status": "exported",
            "reexported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    )

    if os.path.isfile(raw_mp4):
        try:
            os.remove(raw_mp4)
        except Exception as exc:
            logger.debug("Failed removing temp raw_mp4 %s: %s", raw_mp4, exc)

    ts = int(time.time())
    return {
        "clip_id": clip_id,
        "status": "exported",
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
    spoken_language: Optional[str] = "auto"
    prepare_only: bool = True
    clip_count: int = 3
    render: bool = True
    review_sheet: bool = True
    output_name: Optional[str] = None
    intent_prompt: Optional[str] = None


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
    trimStartSec: Optional[float] = None
    trimEndSec: Optional[float] = None
    segments: Optional[List[Dict[str, Any]]] = None
    pacingMode: Optional[str] = None
    playbackSpeed: Optional[float] = None
    words: Optional[List[Dict[str, Any]]] = None
    applyGlossary: bool = True
    saveCreatorLayout: bool = False
    creatorName: Optional[str] = None
    reviewSheet: bool = False


class RateClipPayload(BaseModel):
    rating: int
    tags: Optional[List[str]] = None


class WatchlistUpdatePayload(BaseModel):
    action: str
    value: Optional[str] = None
    name: Optional[str] = None
    handle: Optional[str] = None
    game: Optional[str] = None


class WatchVodPayload(BaseModel):
    url: str
    mode_action: str = "auto_clip_on_end"  # "auto_clip_on_end" | "capture_recent"
    duration_sec: float = 40.0
    streamer: Optional[str] = None
    preset: str = "split_50_50"
    caption_style: str = "viral_pop"
    clip_count: int = 3
    prepare_only: bool = True


class WatchStopPayload(BaseModel):
    watch_id: Optional[str] = None


class SettingsUpdatePayload(BaseModel):
    default_cookie_browser: Optional[str] = None
    words_to_avoid: Optional[str] = None
    default_tts_engine: Optional[str] = None
    default_voice_ref: Optional[str] = None
    default_voice_ref_text: Optional[str] = None
    default_qwen_model: Optional[str] = None
    default_llm_provider: Optional[str] = None
    cliphavoc_hinglish_model: Optional[str] = None
    CLIPHAVOC_HINGLISH_MODEL: Optional[str] = None
    GEMINI_API_KEY: Optional[str] = None
    GROQ_API_KEY: Optional[str] = None
    OPENAI_API_KEY: Optional[str] = None
    YOUTUBE_API_KEY: Optional[str] = None
    OLLAMA_BASE_URL: Optional[str] = None
    OLLAMA_MODEL: Optional[str] = None
    GROQ_MODEL: Optional[str] = None
    DIRECTOR_MODEL: Optional[str] = None
    clear_keys: Optional[List[str]] = None


class PlatformConfigPayload(BaseModel):
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None
    refresh_token: Optional[str] = None
    IG_USER_ID: Optional[str] = None
    IG_ACCESS_TOKEN: Optional[str] = None
    webhook_url: Optional[str] = None
    webhook_token: Optional[str] = None
    send_mode: Optional[str] = None
    clear_token: Optional[bool] = False


class PublishQueueRequest(BaseModel):
    clip_id: str
    platforms: List[str]
    title: Optional[str] = None
    caption: Optional[str] = ""
    tags: Optional[List[str]] = None
    hashtags: Optional[List[str]] = None
    visibility: str = "private"
    include_shorts_tag: bool = True
    mode: str = "now"  # "now" | "schedule" | "draft"
    scheduled_at: Optional[Any] = None  # float epoch or ISO datetime string
    publish_at_iso: Optional[str] = None
    minutes_between_posts: int = 30
    daily_post_limit: int = 5
    dry_run: bool = False


class BulkDeleteClipsPayload(BaseModel):
    clip_ids: List[str]
    delete_unreferenced_raw: bool = True


# ---------------------------------------------------------------------------
# App Factory (Supports Live Server & Isolated Tests Cleanly)
# ---------------------------------------------------------------------------

def create_app(
    db_path: Optional[str] = None,
    start_workers: bool = True,
    repo_root: str = _REPO_ROOT,
    reexport_handler: Optional[Callable] = None,
    pipeline_runner_fn: Optional[Callable] = None,
    publish_upload_handler: Optional[Callable] = None,
) -> FastAPI:
    queue_ref: Dict[str, Optional[JobQueue]] = {"q": None}
    publish_ref: Dict[str, Optional[PublishQueue]] = {"pq": None}

    def get_queue() -> JobQueue:
        if queue_ref["q"] is None:
            jq = JobQueue(
                db_path=db_path or DEFAULT_JOBS_DB_PATH,
                start_worker=start_workers,
                recover_stale=True,
                repo_root=repo_root,
                reexport_handler=reexport_handler
                or (
                    lambda j, pcb, icb: _execute_reexport_job(
                        j,
                        pcb,
                        icb,
                        repo_root,
                        proc_cb=lambda p, _jid=j["id"]: get_queue().register_active_proc(_jid, p),
                    )
                ),
                pipeline_runner_fn=pipeline_runner_fn,
            )
            queue_ref["q"] = jq
        return queue_ref["q"]

    def get_publish_queue() -> PublishQueue:
        if publish_ref["pq"] is None:
            pq = PublishQueue(
                db_path=db_path or DEFAULT_JOBS_DB_PATH,
                repo_root=repo_root,
                start_scheduler=start_workers,
                poll_interval_sec=30.0,
                upload_handler=publish_upload_handler,
            )
            publish_ref["pq"] = pq
        return publish_ref["pq"]

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        get_queue()
        get_publish_queue()
        yield
        if publish_ref["pq"] is not None:
            publish_ref["pq"].shutdown(wait=False)
            publish_ref["pq"] = None
        if queue_ref["q"] is not None:
            queue_ref["q"].shutdown(wait=False)
            queue_ref["q"] = None

    application = FastAPI(
        title="ClipHavoc Studio Server",
        version="2.0.0",
        lifespan=lifespan,
    )
    application.state.get_queue = get_queue
    application.state.get_publish_queue = get_publish_queue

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
    # 0. Zero-404 Favicon & Health
    # -----------------------------------------------------------------------
    @application.get("/favicon.ico", include_in_schema=False)
    def api_favicon_no_content():
        return Response(status_code=204)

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

        raw["clip_count"] = max(1, min(15, int(raw.get("clip_count") or 3)))
        raw["prepare_only"] = bool(raw.get("prepare_only", True))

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
        try:
            job = jq.retry_job(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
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
    def _collect_active_ids() -> tuple:
        active_job_ids: set = set()
        active_clip_ids: set = set()
        try:
            jq = get_queue()
            for j in jq.list_jobs(limit=100):
                if j.get("status") in ("queued", "running"):
                    active_job_ids.add(str(j["id"]))
                    if j.get("clip_id"):
                        active_clip_ids.add(str(j["clip_id"]))
                    payload_cid = (j.get("payload") or {}).get("clip_id")
                    if payload_cid:
                        active_clip_ids.add(str(payload_cid))
                    for cid in (j.get("result") or {}).get("clip_ids") or []:
                        if cid:
                            active_clip_ids.add(str(cid))
        except Exception as exc:
            logger.debug("Failed listing active render jobs: %s", exc)
        try:
            pq = get_publish_queue()
            for pj in pq.list_jobs(limit=100):
                if pj.get("status") == "uploading" and pj.get("clip_id"):
                    active_clip_ids.add(str(pj["clip_id"]))
        except Exception as exc:
            logger.debug("Failed listing active publish jobs: %s", exc)
        return active_job_ids, active_clip_ids

    def _build_clip_summary(
        stem: str,
        manifest_path: str,
        all_refs: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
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
        known_preset_ids = {
            "viral_pop",
            "gaming_hype",
            "glow_pill",
            "reach_zero_logo",
            "minimal_bar",
            "clean_authority",
        }
        style_name_val = str(style_cfg.get("name") or "").strip()
        style_cap_val = str(style_cfg.get("caption_style") or "").strip()
        if style_name_val in known_preset_ids:
            caption_style = style_name_val
        elif style_cap_val == "reach_default":
            caption_style = "reach_zero_logo"
        else:
            caption_style = style_cap_val or style_name_val or "viral_pop"
        layout_preset = data.get("layoutPreset") or style_cfg.get("layout", {}).get("name") or "split_50_50"
        has_mp4 = os.path.isfile(video_file)
        has_sheet = os.path.isfile(sheet_file)
        frame_candidate = str(data.get("sourceFramePath") or os.path.join(_tmp_dir(repo_root), stem, "editor_frame.jpg"))
        has_source_frame = os.path.isfile(frame_candidate) or bool(cached_src) or has_mp4
        words_list = data.get("words") or []
        has_transcript = len(words_list) > 0
        raw_status = str(data.get("status") or "").lower()
        clip_status = raw_status if raw_status in ("draft", "exported") else ("exported" if has_mp4 else "draft")

        fp = inspect_clip_footprint(stem, repo_root=repo_root, _all_refs=all_refs)

        return {
            "id": stem,
            "clip_id": stem,
            "status": clip_status,
            "title": hook_tag,
            "mode": data.get("mode") or "stream_clip",
            "duration": float(data.get("durationSec", 30.0)),
            "source_duration_sec": float(data.get("sourceDurationSec") or data.get("durationSec") or 30.0),
            "pad_before_sec": float(data.get("padBeforeSec") or 0.0),
            "pad_after_sec": float(data.get("padAfterSec") or 0.0),
            "fps": int(data.get("fps", 60)),
            "caption_style": caption_style,
            "layout_preset": layout_preset,
            "face_size_percent": int(data.get("faceSizePercent") or (30 if layout_preset == "split_30_70" else 50)),
            "trim_start_sec": float(data.get("trimStartSec") or 0.0),
            "trim_end_sec": float(data.get("trimEndSec") or data.get("durationSec") or 30.0),
            "segments": data.get("segments") if isinstance(data.get("segments"), list) else [],
            "pacing_mode": data.get("pacingMode") or "normal",
            "playback_speed": float(data.get("playbackSpeed") or 1.0),
            "caption_route": data.get("captionRoute") or ("hinglish" if data.get("region") == "in" else "english"),
            "detected_language": data.get("detectedLanguage") or ("hi" if data.get("captionRoute") == "hinglish" else "en"),
            "words_count": len(words_list),
            "video_url": f"/api/media/shorts/{stem}.mp4?mtime={int(os.path.getmtime(video_file))}" if has_mp4 else None,
            "sheet_url": f"/api/media/shorts/{stem}_sheet.jpg?mtime={int(os.path.getmtime(sheet_file))}" if has_sheet else None,
            "source_frame_url": f"/api/clips/{stem}/frame",
            "has_mp4": has_mp4,
            "has_video": has_mp4,
            "has_sheet": has_sheet,
            "has_source_frame": has_source_frame,
            "has_transcript": has_transcript,
            "has_cached_source": bool(cached_src),
            "disk_bytes": fp["own_bytes"],
            "disk_mb": fp["own_mb"],
            "raw_shared": fp["shared_with_other_clips"],
            "unreferenced_raw_mb": fp["unreferenced_raw_mb"],
            "audio_qa": (meta.get("audio_qa") if isinstance(meta, dict) and meta.get("audio_qa") else None)
            or (data.get("audioQa") if isinstance(data.get("audioQa"), dict) else None),
            "game_badge": data.get("gameBadge", ""),
            "viral_score": data.get("viralScore"),
            "score_breakdown": data.get("scoreBreakdown"),
            "user_rating": data.get("userRating"),
            "modified_at": iso_time,
            "modified_timestamp": mtime,
        }

    @application.get("/api/clips")
    def api_list_clips():
        shorts_dir = _shorts_dir(repo_root)
        all_refs = _all_manifests_refs(repo_root)
        clips: List[Dict[str, Any]] = []
        for fn in os.listdir(shorts_dir):
            if not fn.endswith(".manifest.json"):
                continue
            stem = fn[:-14]
            summary = _build_clip_summary(stem, os.path.join(shorts_dir, fn), all_refs=all_refs)
            if summary:
                clips.append(summary)
        clips.sort(key=lambda c: c["modified_timestamp"], reverse=True)
        return {"ok": True, "clips": clips}

    @application.get("/api/storage/summary")
    def api_storage_summary():
        active_jobs, active_clips = _collect_active_ids()
        return {"ok": True, **get_storage_summary(active_jobs, active_clips, repo_root=repo_root)}

    @application.post("/api/storage/purge-orphans")
    def api_storage_purge_orphans():
        active_jobs, active_clips = _collect_active_ids()
        res = purge_orphan_temp(active_jobs, active_clips, repo_root=repo_root)
        _HEALTH_CACHE["ts"] = 0.0
        return {"ok": True, **res}

    @application.post("/api/clips/bulk-delete")
    def api_clips_bulk_delete(payload: BulkDeleteClipsPayload):
        clean_ids = [_clean_id(c) for c in (payload.clip_ids or []) if _clean_id(c)]
        if not clean_ids:
            raise HTTPException(status_code=400, detail="Provide at least one clip_id")
        _, active_clips = _collect_active_ids()
        res = delete_clips(
            clip_ids=clean_ids,
            delete_unreferenced_raw=payload.delete_unreferenced_raw,
            active_clip_ids=active_clips,
            repo_root=repo_root,
        )
        _HEALTH_CACHE["ts"] = 0.0
        return {"ok": True, **res}

    @application.get("/api/projects")
    def api_list_projects_compat():
        data = api_list_clips()
        return {"ok": True, "projects": data["clips"], "clips": data["clips"]}

    @application.get("/api/clips/{clip_id}")
    def api_get_clip(clip_id: str):
        cid = _clean_id(clip_id)
        shorts_dir = _shorts_dir(repo_root)
        manifest_path = os.path.join(shorts_dir, f"{cid}.manifest.json")
        if not cid or not os.path.isfile(manifest_path):
            return {
                "ok": True,
                "available": False,
                "clip_id": cid,
                "manifest": None,
                "summary": None,
                "glossary": load_permanent_glossary(),
            }

        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        summary = _build_clip_summary(cid, manifest_path) or {}
        return {
            "ok": True,
            "available": True,
            "clip_id": cid,
            "manifest": manifest,
            "summary": summary,
            "glossary": load_permanent_glossary(),
        }

    @application.get("/api/clips/{clip_id}/frame")
    def api_get_clip_frame(clip_id: str, t: float = Query(default=1.0, ge=0.0, le=300.0)):
        cid = _clean_id(clip_id)
        shorts_dir = _shorts_dir(repo_root)
        manifest_path = os.path.join(shorts_dir, f"{cid}.manifest.json")
        manifest = None
        if cid and os.path.isfile(manifest_path):
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)

        out_dir = os.path.join(_tmp_dir(repo_root), cid or "_empty")
        default_frame = os.path.join(out_dir, "editor_frame.jpg")
        timed_frame = os.path.join(out_dir, f"editor_frame_{int(round(t * 10))}.jpg")

        # 1. Exact timed frame cache, or default pre-extracted draft frame when t~1.0
        if os.path.isfile(timed_frame):
            return FileResponse(timed_frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        if abs(t - 1.0) <= 0.15 and os.path.isfile(default_frame):
            return FileResponse(default_frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

        # 2. Cached source slice -> fallback exported MP4
        src = _find_cached_source_clip(cid, manifest, repo_root=repo_root)
        if not src:
            exp_mp4 = os.path.join(shorts_dir, f"{cid}.mp4")
            if os.path.isfile(exp_mp4):
                src = exp_mp4

        if src:
            extracted = extract_preview_frame(src, timed_frame, timestamp_sec=t)
            if extracted and os.path.isfile(extracted):
                return FileResponse(extracted, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

        # 3. Clean 200 OK placeholder PNG fallback (zero 404 errors in Uvicorn logs)
        placeholder = _get_or_create_placeholder_png(repo_root)
        return FileResponse(
            placeholder,
            media_type="image/png",
            headers={"Cache-Control": "no-store", "X-ClipHavoc-Placeholder": "true"},
        )

    def _load_clip_manifest_safe(cid: str) -> Optional[Dict[str, Any]]:
        if not cid:
            return None
        manifest_path = os.path.join(_shorts_dir(repo_root), f"{cid}.manifest.json")
        if not os.path.isfile(manifest_path):
            return None
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    @application.get("/api/clips/{clip_id}/source")
    def api_get_clip_source(clip_id: str, side: Optional[str] = Query(default=None)):
        cid = _clean_id(clip_id)
        if not cid:
            raise HTTPException(status_code=404, detail="Clip not found")
        side_norm = (side or "").strip().lower()
        if side_norm and side_norm not in ("a", "b"):
            raise HTTPException(status_code=400, detail="Invalid side parameter; expected 'a' or 'b'")

        manifest = _load_clip_manifest_safe(cid)
        src_path = _resolve_clip_source_video(cid, manifest=manifest, side=side_norm or None, repo_root=repo_root)
        if not src_path:
            raise HTTPException(status_code=404, detail=f"No playable source video found for '{cid}'")
        return FileResponse(src_path, media_type="video/mp4")

    @application.get("/api/clips/{clip_id}/filmstrip")
    def api_get_clip_filmstrip(clip_id: str, count: int = Query(default=10)):
        cid = _clean_id(clip_id)
        eff_count = max(4, min(16, int(count)))
        if not cid:
            return {"ok": False, "durationSec": 0.0, "frames": []}

        manifest = _load_clip_manifest_safe(cid)
        src_path = _resolve_clip_source_video(cid, manifest=manifest, side="a", repo_root=repo_root)
        if not src_path:
            fallback_dur = float((manifest or {}).get("sourceDurationSec") or (manifest or {}).get("durationSec") or 0.0)
            return {"ok": False, "durationSec": round(fallback_dur, 3), "frames": []}

        try:
            st = os.stat(src_path)
            src_mtime = round(float(st.st_mtime), 3)
            src_size = int(st.st_size)
        except OSError:
            return {"ok": False, "durationSec": 0.0, "frames": []}

        filmstrip_dir = os.path.join(_tmp_dir(repo_root), cid, "filmstrip")
        meta_path = os.path.join(filmstrip_dir, "meta.json")
        real_src = os.path.realpath(src_path)

        # Return cached thumbnails if source file & count match
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as mf:
                    cached = json.load(mf)
                if (
                    isinstance(cached, dict)
                    and cached.get("source_path") == real_src
                    and cached.get("mtime") == src_mtime
                    and cached.get("size") == src_size
                    and cached.get("count") == eff_count
                    and isinstance(cached.get("frames"), list)
                    and len(cached["frames"]) == eff_count
                ):
                    all_present = all(
                        os.path.isfile(os.path.join(filmstrip_dir, f"frame_{idx:03d}.jpg"))
                        and os.path.getsize(os.path.join(filmstrip_dir, f"frame_{idx:03d}.jpg")) > 0
                        for idx in range(eff_count)
                    )
                    if all_present:
                        return {
                            "ok": True,
                            "durationSec": float(cached.get("durationSec") or 0.0),
                            "cached": True,
                            "frames": cached["frames"],
                        }
            except Exception:
                pass

        try:
            probe = probe_media(src_path)
            dur = float(probe.get("duration") or 0.0)
        except Exception:
            dur = 0.0
        if dur <= 0.0:
            dur = float((manifest or {}).get("sourceDurationSec") or (manifest or {}).get("durationSec") or 1.0)
        dur = max(0.1, dur)

        os.makedirs(filmstrip_dir, exist_ok=True)
        step = dur / float(eff_count)
        frames: List[Dict[str, Any]] = []
        mtime_tag = int(src_mtime)

        for idx in range(eff_count):
            t_sec = round(min(max(0.0, (idx + 0.5) * step), max(0.0, dur - 0.05)), 3)
            fname = f"frame_{idx:03d}.jpg"
            out_jpg = os.path.join(filmstrip_dir, fname)
            cmd = [
                FFMPEG_BIN, "-y", "-v", "error",
                "-ss", f"{t_sec:.3f}",
                "-i", src_path,
                "-frames:v", "1",
                "-vf", "scale=160:-2",
                "-q:v", "5",
                out_jpg,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if res.returncode != 0 or not os.path.isfile(out_jpg) or os.path.getsize(out_jpg) == 0:
                fallback_cmd = [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-ss", "0.0",
                    "-i", src_path,
                    "-frames:v", "1",
                    "-vf", "scale=160:-2",
                    "-q:v", "5",
                    out_jpg,
                ]
                subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=15)
            if os.path.isfile(out_jpg) and os.path.getsize(out_jpg) > 0:
                frames.append({
                    "time": t_sec,
                    "url": f"/api/media/tmp/{cid}/filmstrip/{fname}?v={mtime_tag}",
                })

        # Prune extra frames if count decreased
        for entry in os.listdir(filmstrip_dir):
            if entry.startswith("frame_") and entry.endswith(".jpg"):
                try:
                    idx_num = int(entry[6:-4])
                    if idx_num >= eff_count:
                        os.remove(os.path.join(filmstrip_dir, entry))
                except Exception:
                    pass

        meta_payload = {
            "source_path": real_src,
            "mtime": src_mtime,
            "size": src_size,
            "count": eff_count,
            "durationSec": round(dur, 3),
            "frames": frames,
        }
        _atomic_write_json(meta_path, meta_payload)
        return {
            "ok": len(frames) > 0,
            "durationSec": round(dur, 3),
            "cached": False,
            "frames": frames,
        }

    @application.patch("/api/clips/{clip_id}/draft")
    def api_patch_clip_draft(clip_id: str, payload: ReexportPayload):
        cid = _clean_id(clip_id)
        manifest_path = os.path.join(_shorts_dir(repo_root), f"{cid}.manifest.json")
        if not cid or not os.path.isfile(manifest_path):
            return {"ok": True, "available": False, "clip_id": cid, "manifest": None}

        raw = payload.model_dump(exclude_unset=True)
        raw["clip_id"] = cid
        updated = _apply_reexport_edits_to_manifest(cid, raw, repo_root=repo_root)
        return {"ok": True, "available": True, "clip_id": cid, "manifest": updated}

    @application.post("/api/clips/{clip_id}/reexport")
    def api_reexport_clip(clip_id: str, payload: ReexportPayload):
        cid = _clean_id(clip_id)
        manifest_path = os.path.join(_shorts_dir(repo_root), f"{cid}.manifest.json")
        if not os.path.isfile(manifest_path):
            return {"ok": False, "available": False, "clip_id": cid, "detail": f"Clip '{cid}' not found"}

        raw = payload.model_dump(exclude_unset=True)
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

        updated_manifest = _apply_reexport_edits_to_manifest(cid, raw, repo_root=repo_root)
        jq = get_queue()
        job = jq.enqueue(action="reexport", payload=raw, lane=LANE_REEXPORT, mode="reexport")
        return {
            "ok": True,
            "status": "queued",
            "coalesced": bool(job.get("coalesced")),
            "clip_id": cid,
            "job_id": job["id"],
            "job": job,
            "manifest": updated_manifest,
        }

    # -----------------------------------------------------------------------
    # 3A-bis. Clip Rating & Creator Preference Learning
    # -----------------------------------------------------------------------
    @application.post("/api/clips/{clip_id}/rate")
    def api_rate_clip(clip_id: str, payload: RateClipPayload):
        cid = _clean_id(clip_id)
        if not cid:
            raise HTTPException(status_code=400, detail="Invalid clip_id")
        rating = max(1, min(5, int(payload.rating)))
        shorts_dir = _shorts_dir(repo_root)
        manifest_path = os.path.join(shorts_dir, f"{cid}.manifest.json")

        # Read moment features from manifest (fallback to neutral defaults)
        features: Dict[str, float] = {
            "energy": 0.0, "shout": 0.0, "bang": 0.0,
            "exclamation": 0.0, "heatmap": 0.0,
            "speech_density": 0.0, "llm_score": 0.0,
        }
        if os.path.isfile(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    mdata = json.load(f)
                mf = mdata.get("momentFeatures")
                if isinstance(mf, dict):
                    for k in features:
                        if k in mf:
                            features[k] = float(mf[k])
                # Persist userRating back into manifest
                mdata["userRating"] = rating
                _atomic_write_json(manifest_path, mdata)
            except Exception:
                pass

        from workflow.core.preference_learner import PreferenceLearner
        db_path = os.path.join(_tmp_dir(repo_root), "jobs.sqlite3")
        learner = PreferenceLearner(db_path=db_path)
        learner.rate_clip(cid, rating, features, tags=payload.tags)
        summary = learner.get_summary()
        return {"ok": True, "clip_id": cid, "rating": rating, "summary": summary}

    @application.get("/api/preferences/summary")
    def api_preferences_summary():
        from workflow.core.preference_learner import PreferenceLearner
        db_path = os.path.join(_tmp_dir(repo_root), "jobs.sqlite3")
        learner = PreferenceLearner(db_path=db_path)
        summary = learner.get_summary()
        return {"ok": True, **summary}

    @application.post("/api/preferences/reset")
    def api_preferences_reset():
        from workflow.core.preference_learner import PreferenceLearner
        db_path = os.path.join(_tmp_dir(repo_root), "jobs.sqlite3")
        learner = PreferenceLearner(db_path=db_path)
        learner.reset_ratings()
        return {"ok": True, "status": "reset"}

    # -----------------------------------------------------------------------
    # 3B. Multi-Game Live Streams Hub & VOD Auto-Watcher
    # -----------------------------------------------------------------------
    watchlist_file = os.path.join(repo_root, "profiles", "watchlist.json")
    radar_cache_file = os.path.join(_tmp_dir(repo_root), "live_radar_cache.json")
    live_watchers: Dict[str, Dict[str, Any]] = {}
    live_watchers_lock = threading.Lock()

    def _serialize_watchers() -> List[Dict[str, Any]]:
        with live_watchers_lock:
            return [
                {k: v for k, v in w.items() if k != "stop_event"}
                for w in live_watchers.values()
            ]

    @application.get("/api/live")
    def api_list_live_streams(
        game: str = Query(default=""),
        q: str = Query(default=""),
        force: bool = Query(default=False),
    ):
        data = fetch_live_streams(
            game=game,
            q=q,
            force=force,
            cache_path=radar_cache_file,
            watchlist_path=watchlist_file,
        )
        data["watchers"] = _serialize_watchers()
        return data

    @application.get("/api/live/watchlist")
    def api_get_live_watchlist():
        return {"ok": True, "watchlist": load_watchlist(watchlist_file)}

    @application.post("/api/live/watchlist")
    def api_update_live_watchlist(payload: WatchlistUpdatePayload):
        wl = update_watchlist(
            action=payload.action,
            value=payload.value,
            name=payload.name,
            handle=payload.handle,
            game=payload.game,
            path=watchlist_file,
        )
        return {"ok": True, "watchlist": wl}

    @application.post("/api/live/watch-vod")
    def api_watch_live_vod(payload: WatchVodPayload):
        url = (payload.url or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail="Stream URL is required")

        if payload.mode_action == "capture_recent":
            captured_path = capture_live_recent_segment(
                url=url,
                duration_sec=payload.duration_sec,
                output_dir=_candidates_dir(repo_root),
            )
            jq = get_queue()
            job = jq.enqueue(
                action="create",
                payload={
                    "mode": "stream_clip",
                    "input_source": captured_path,
                    "preset": payload.preset,
                    "caption_style": payload.caption_style,
                    "streamer": payload.streamer,
                    "prepare_only": payload.prepare_only,
                    "clip_count": 1,
                },
                lane=LANE_PIPELINE,
                mode="stream_clip",
            )
            return {
                "ok": True,
                "action": "capture_recent",
                "captured_path": captured_path,
                "job_id": job["id"],
                "job": job,
            }

        # Watch active stream and auto-queue Draft batch once stream ends -> VOD
        watch_id = f"watch_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        stop_evt = threading.Event()
        max_ttl_sec = 6.0 * 3600.0
        watcher_info: Dict[str, Any] = {
            "watch_id": watch_id,
            "url": url,
            "streamer": payload.streamer or "",
            "status": "watching",
            "created_at": time.time(),
            "expires_at": time.time() + max_ttl_sec,
            "error_count": 0,
            "job_id": None,
            "stop_event": stop_evt,
        }
        with live_watchers_lock:
            live_watchers[watch_id] = watcher_info

        def _watch_until_end() -> None:
            while not stop_evt.wait(timeout=60.0):
                if time.time() >= watcher_info["expires_at"]:
                    with live_watchers_lock:
                        watcher_info["status"] = "expired"
                    return
                try:
                    meta = probe_youtube_metadata(url, reject_live=False, stall_timeout_sec=30.0)
                    with live_watchers_lock:
                        watcher_info["error_count"] = 0
                    is_still_live = bool(meta.get("is_live")) or str(meta.get("live_status", "")).lower() == "is_live"
                    if not is_still_live:
                        jq = get_queue()
                        queued = jq.enqueue(
                            action="create",
                            payload={
                                "mode": "stream_clip",
                                "input_source": url,
                                "preset": payload.preset,
                                "caption_style": payload.caption_style,
                                "streamer": payload.streamer,
                                "prepare_only": payload.prepare_only,
                                "clip_count": max(1, min(15, payload.clip_count)),
                            },
                            lane=LANE_PIPELINE,
                            mode="stream_clip",
                        )
                        with live_watchers_lock:
                            watcher_info["status"] = "queued_vod"
                            watcher_info["job_id"] = queued["id"]
                        return
                except Exception as exc:
                    with live_watchers_lock:
                        watcher_info["last_error"] = str(exc)
                        watcher_info["error_count"] = int(watcher_info.get("error_count", 0)) + 1
                        if watcher_info["error_count"] >= 5:
                            watcher_info["status"] = "stopped_error"
                            return

        threading.Thread(target=_watch_until_end, daemon=True, name=watch_id).start()
        return {
            "ok": True,
            "action": "auto_clip_on_end",
            "watcher": {k: v for k, v in watcher_info.items() if k != "stop_event"},
        }

    @application.post("/api/live/watch/stop")
    def api_stop_live_watch(payload: Optional[WatchStopPayload] = None):
        target_id = (payload.watch_id if payload else None) or ""
        target_id = target_id.strip()
        stopped_ids: List[str] = []
        with live_watchers_lock:
            if target_id:
                w = live_watchers.get(target_id)
                if not w:
                    raise HTTPException(status_code=404, detail=f"Watcher '{target_id}' not found")
                evt = w.get("stop_event")
                if evt is not None:
                    evt.set()
                w["status"] = "stopped"
                stopped_ids.append(target_id)
            else:
                for wid, w in live_watchers.items():
                    evt = w.get("stop_event")
                    if evt is not None:
                        evt.set()
                    if w.get("status") == "watching":
                        w["status"] = "stopped"
                        stopped_ids.append(wid)
        return {"ok": True, "stopped": stopped_ids, "watchers": _serialize_watchers()}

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
        secret_keys = ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "YOUTUBE_API_KEY")
        plain_keys = ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "GROQ_MODEL", "DIRECTOR_MODEL", "CLIPHAVOC_HINGLISH_MODEL")

        keys_info: Dict[str, Any] = {}
        for sk in secret_keys:
            raw_v = env_vals[sk] if sk in env_vals else (os.getenv(sk) or "")
            keys_info[sk] = {"set": bool(raw_v), "masked": _mask_secret(raw_v)}
        for pk in plain_keys:
            keys_info[pk] = env_vals[pk] if pk in env_vals else (os.getenv(pk) or "")

        voices_dir = _voices_dir(repo_root)
        voices = sorted(os.listdir(voices_dir)) if os.path.isdir(voices_dir) else []
        health = compute_health_snapshot(repo_root=repo_root, refresh=False)
        telem = get_drive_telemetry(repo_root=repo_root, env_vals=env_vals)

        return {
            "settings": settings,
            "env": keys_info,
            "voices": voices,
            "storage": {
                "repo_root": repo_root,
                "output_shorts": _shorts_dir(repo_root),
                "output_tmp": _tmp_dir(repo_root),
                "qwen_python": resolve_qwen_python(),
                "ai_cache": telem["cache_root"],
                "d_cache": telem["cache_root"] if os.path.exists(telem["cache_root"]) else "",
                "workspace_drive": telem["workspace_drive"],
                "workspace_free_gb": telem["workspace_free_gb"],
                "cache_drive": telem["cache_drive"],
                "cache_free_gb": telem["cache_free_gb"],
                "disk": health["disk"],
            },
        }

    @application.post("/api/settings")
    def api_update_settings(payload: SettingsUpdatePayload):
        data = payload.model_dump(exclude_none=True)
        clear_set = {str(k).strip() for k in (data.pop("clear_keys", None) or []) if str(k).strip()}
        _save_studio_settings(data, repo_root=repo_root)

        env_keys = (
            "GEMINI_API_KEY",
            "GROQ_API_KEY",
            "OPENAI_API_KEY",
            "YOUTUBE_API_KEY",
            "OLLAMA_BASE_URL",
            "OLLAMA_MODEL",
            "GROQ_MODEL",
            "DIRECTOR_MODEL",
            "CLIPHAVOC_HINGLISH_MODEL",
        )
        env_updates: Dict[str, str] = {}
        for k in env_keys:
            if k in clear_set:
                env_updates[k] = ""
                continue
            if k in data:
                val = str(data[k]).strip()
                # Never overwrite a real key with its masked preview
                if "..." in val or val.startswith("****"):
                    continue
                env_updates[k] = val

        if env_updates:
            _write_env_updates(_env_path(repo_root), env_updates)
        with _HEALTH_CACHE_LOCK:
            _HEALTH_CACHE["ts"] = 0.0

        return api_get_settings()

    # -----------------------------------------------------------------------
    # 4B. Multi-Platform Upload & Scheduling Portal API
    # -----------------------------------------------------------------------
    def _parse_schedule_epoch(raw_val: Any) -> Optional[float]:
        if raw_val is None or raw_val == "":
            return None
        if isinstance(raw_val, (int, float)):
            return float(raw_val)
        s = str(raw_val).strip()
        try:
            return float(s)
        except ValueError as exc:
            logger.debug("Schedule value %r is not epoch float, parsing as ISO-8601: %s", s, exc)
        try:
            from datetime import datetime as _dt

            s_iso = s.replace("Z", "+00:00")
            return _dt.fromisoformat(s_iso).timestamp()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid scheduled_at timestamp: {raw_val}") from exc

    @application.get("/api/publish/accounts")
    def api_publish_accounts(request: Request):
        base = str(request.base_url).rstrip("/")
        return {
            "accounts": get_accounts_overview(repo_root=repo_root),
            "oauth_callback_url": f"{base}/api/publish/youtube/callback",
        }

    @application.post("/api/publish/accounts/{platform}/config")
    def api_publish_save_config(platform: str, payload: PlatformConfigPayload, request: Request):
        plat = platform.strip().lower()
        if plat not in PUBLISH_PLATFORMS:
            raise HTTPException(status_code=400, detail=f"Unsupported platform: {platform}")
        try:
            accounts = save_platform_config(
                plat,
                payload.model_dump(exclude_none=True),
                repo_root=repo_root,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        base = str(request.base_url).rstrip("/")
        return {
            "status": "ok",
            "accounts": accounts,
            "oauth_callback_url": f"{base}/api/publish/youtube/callback",
        }

    @application.post("/api/publish/accounts/{platform}/test")
    def api_publish_test_connection(platform: str):
        plat = platform.strip().lower()
        try:
            if plat == "youtube":
                return test_youtube_connection(repo_root=repo_root)
            if plat == "instagram":
                return test_instagram_connection(repo_root=repo_root)
            if plat == "webhook":
                return test_webhook_connection(repo_root=repo_root)
            raise HTTPException(status_code=400, detail=f"Unsupported platform: {platform}")
        except HTTPException:
            raise
        except Exception as exc:
            return JSONResponse(
                status_code=200,
                content={
                    "ok": False,
                    "platform": plat,
                    "account_name": "",
                    "message": str(exc),
                },
            )

    @application.post("/api/publish/youtube/oauth-url")
    def api_publish_youtube_oauth_url(request: Request):
        base = str(request.base_url).rstrip("/")
        redirect_uri = f"{base}/api/publish/youtube/callback"
        try:
            return build_youtube_oauth_url(redirect_uri=redirect_uri, repo_root=repo_root)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @application.get("/api/publish/youtube/callback", include_in_schema=False)
    def api_publish_youtube_callback(
        request: Request,
        code: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
        error_description: Optional[str] = None,
    ):
        if error:
            safe_err = html.escape(str(error), quote=True)
            safe_desc = html.escape(str(error_description or ""), quote=True)
            desc_html = f"<p>{safe_desc}</p>" if safe_desc else ""
            html_body = (
                "<html><body style='background:#09090B;color:#FCA5A5;font-family:sans-serif;padding:40px;'>"
                f"<h2>YouTube OAuth Failed</h2><p>{safe_err}</p>{desc_html}</body></html>"
            )
            return Response(content=html_body, media_type="text/html", status_code=400)

        state_ok, state_reason = verify_and_consume_youtube_oauth_state(state, repo_root=repo_root)
        if not state_ok:
            safe_reason = html.escape(state_reason, quote=True)
            html_body = (
                "<html><body style='background:#09090B;color:#FCA5A5;font-family:sans-serif;padding:40px;'>"
                f"<h2>YouTube OAuth Blocked</h2><p>{safe_reason}</p></body></html>"
            )
            return Response(content=html_body, media_type="text/html", status_code=400)

        if not code:
            raise HTTPException(status_code=400, detail="Missing authorization code")

        base = str(request.base_url).rstrip("/")
        redirect_uri = f"{base}/api/publish/youtube/callback"
        try:
            exchange_youtube_oauth_code(code=code, redirect_uri=redirect_uri, repo_root=repo_root)
            msg = "YouTube Shorts OAuth token saved locally to output/tmp/tokens/youtube.json."
            try:
                chk = test_youtube_connection(repo_root=repo_root)
                msg = chk.get("message", msg)
            except Exception as exc:
                logger.debug("YouTube connection verification after OAuth callback failed: %s", exc)
            safe_msg = html.escape(str(msg), quote=True)
            html_body = (
                "<html><body style='background:#09090B;color:#E4E4E7;font-family:sans-serif;padding:40px;'>"
                "<h2 style='color:#34D399;'>YouTube Connected</h2>"
                f"<p>{safe_msg}</p>"
                "<p>You can close this window and click Refresh in ClipHavoc Studio.</p>"
                "<script>if(window.opener){window.opener.postMessage({type:'cliphavoc_yt_connected'},'*');}</script>"
                "</body></html>"
            )
            return Response(content=html_body, media_type="text/html")
        except Exception as exc:
            safe_exc = html.escape(str(exc), quote=True)
            html_body = (
                "<html><body style='background:#09090B;color:#FCA5A5;font-family:sans-serif;padding:40px;'>"
                f"<h2>Token Exchange Error</h2><pre>{safe_exc}</pre></body></html>"
            )
            return Response(content=html_body, media_type="text/html", status_code=500)

    @application.get("/api/publish/queue")
    def api_publish_list_queue(limit: int = Query(default=100, ge=1, le=500)):
        pq = get_publish_queue()
        jobs = pq.list_jobs(limit=limit)
        stats = pq.get_platform_stats()
        scheduled_count = sum(1 for j in jobs if j["status"] in ("scheduled", "uploading"))
        return {
            "jobs": jobs,
            "scheduled_count": scheduled_count,
            "counts": stats["counts"],
            "published_24h": stats["published_24h"],
        }

    @application.post("/api/publish/queue")
    def api_publish_enqueue(payload: PublishQueueRequest):
        cid = _clean_id(payload.clip_id)
        if not cid:
            raise HTTPException(status_code=400, detail="clip_id is required")

        shorts_dir = _shorts_dir(repo_root)
        mp4_path = os.path.join(shorts_dir, f"{cid}.mp4")
        if not os.path.isfile(mp4_path):
            raise HTTPException(
                status_code=400,
                detail=f"Exported MP4 not found for '{cid}'. Export the clip in Clip Editor first.",
            )

        manifest_path = os.path.join(shorts_dir, f"{cid}.manifest.json")
        manifest: Dict[str, Any] = {}
        if os.path.isfile(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as mf:
                    manifest = json.load(mf)
            except Exception:
                manifest = {}

        if not payload.platforms:
            raise HTTPException(status_code=400, detail="Select at least one target platform")

        for plat in payload.platforms:
            if plat.strip().lower() not in PUBLISH_PLATFORMS:
                raise HTTPException(status_code=400, detail=f"Unsupported platform: {plat}")

        default_title = (
            payload.title
            or (manifest.get("hookCard") or {}).get("text")
            or manifest.get("title")
            or cid
        )
        default_tags = payload.tags if payload.tags is not None else (
            ["Gaming", manifest.get("gameBadge") or "Shorts"]
        )
        default_hashtags = payload.hashtags if payload.hashtags is not None else [
            "Gaming",
            re.sub(r"[^a-zA-Z0-9]", "", str(manifest.get("gameBadge") or "Gameplay")),
            "Shorts",
        ]

        mode = (payload.mode or "now").strip().lower()
        status_to_use = "draft" if mode == "draft" else "scheduled"
        if mode == "schedule":
            if payload.scheduled_at is None or str(payload.scheduled_at).strip() == "":
                raise HTTPException(status_code=400, detail="scheduled_at is required when mode is 'schedule'")
            sched_epoch = _parse_schedule_epoch(payload.scheduled_at)
        else:
            sched_epoch = None

        pq = get_publish_queue()
        created: List[Dict[str, Any]] = []
        for plat in payload.platforms:
            job = pq.enqueue(
                clip_id=cid,
                video_path=mp4_path,
                platform=plat,
                title=str(default_title),
                caption=str(payload.caption or ""),
                tags=[str(t) for t in default_tags if str(t).strip()],
                hashtags=[str(h) for h in default_hashtags if str(h).strip()],
                visibility=payload.visibility,
                include_shorts_tag=payload.include_shorts_tag,
                status=status_to_use,
                scheduled_at=sched_epoch,
                publish_at_iso=payload.publish_at_iso,
                minutes_between_posts=payload.minutes_between_posts,
                daily_post_limit=payload.daily_post_limit,
                dry_run=payload.dry_run,
            )
            created.append(job)

        if mode == "now":
            # Process immediate dry-run / urgent jobs promptly without blocking response
            pq.trigger_tick()

        return {"status": "ok", "jobs": created, "count": len(created)}

    @application.post("/api/publish/queue/{pub_id}/cancel")
    def api_publish_cancel(pub_id: str):
        pq = get_publish_queue()
        try:
            job = pq.cancel_job(pub_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        if not job:
            raise HTTPException(status_code=404, detail=f"Publish job '{pub_id}' not found")
        return {"status": "ok", "job": job}

    @application.post("/api/publish/queue/{pub_id}/retry")
    def api_publish_retry(pub_id: str):
        pq = get_publish_queue()
        try:
            job = pq.retry_job(pub_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        if not job:
            raise HTTPException(status_code=404, detail=f"Publish job '{pub_id}' not found")
        return {"status": "ok", "job": job}

    # -----------------------------------------------------------------------
    # 5. File Upload & HTTP Range Media Serving
    # -----------------------------------------------------------------------
    ALLOWED_UPLOAD_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".mp3", ".wav", ".m4a"}
    MAX_UPLOAD_BYTES = int(os.getenv("CLIPHAVOC_MAX_UPLOAD_BYTES", str(2 * 1024 * 1024 * 1024)))
    TMP_ALLOWED_MEDIA_EXTS = {
        ".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp", ".wav", ".mp3", ".m4a", ".srt",
    }

    @application.post("/api/upload")
    async def api_upload(
        file: UploadFile = File(...),
        kind: str = Query(default="video"),
    ):
        raw_name = os.path.basename(file.filename or "upload.mp4")
        stem_raw, ext_raw = os.path.splitext(raw_name)
        ext = ext_raw.lower()
        if ext not in ALLOWED_UPLOAD_EXTS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file extension '{ext or '(none)'}'. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTS))}",
            )
        clean_stem = re.sub(r"[^a-zA-Z0-9._\-]", "_", stem_raw).strip("._") or "upload"
        clean_name = f"{clean_stem}_{uuid.uuid4().hex[:8]}{ext}"
        if kind == "voice":
            dest_dir = _voices_dir(repo_root)
        else:
            dest_dir = _candidates_dir(repo_root)
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, clean_name)

        total_written = 0
        chunk_size = 1024 * 1024
        try:
            with open(dest_path, "wb") as buf:
                while True:
                    chunk = await file.read(chunk_size)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Upload exceeds maximum limit ({MAX_UPLOAD_BYTES} bytes)",
                        )
                    buf.write(chunk)
        except HTTPException:
            try:
                if os.path.isfile(dest_path):
                    os.remove(dest_path)
            except OSError:
                pass
            raise
        except Exception as exc:
            try:
                if os.path.isfile(dest_path):
                    os.remove(dest_path)
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"Failed writing upload: {exc}")

        return {
            "status": "ok",
            "filename": clean_name,
            "path": dest_path,
            "size": total_written,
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

        base_dir = os.path.realpath(folder_map[folder])
        resolved = os.path.realpath(os.path.join(base_dir, filepath))
        if not resolved.startswith(base_dir + os.sep) and resolved != base_dir:
            raise HTTPException(status_code=403, detail="Invalid media path")

        ext = os.path.splitext(resolved)[1].lower()
        if folder == "tmp":
            rel_parts = os.path.relpath(resolved, base_dir).split(os.sep)
            if any(part.lower() == "tokens" for part in rel_parts):
                raise HTTPException(status_code=403, detail="Access to tokens directory denied")
            if ext not in TMP_ALLOWED_MEDIA_EXTS:
                raise HTTPException(status_code=403, detail="Media file type not permitted in tmp")

        if not os.path.isfile(resolved):
            raise HTTPException(status_code=404, detail=f"File not found: {filepath}")

        file_size = os.path.getsize(resolved)
        content_types = {
            ".mp4": "video/mp4",
            ".mov": "video/quicktime",
            ".webm": "video/webm",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4",
            ".json": "application/json",
            ".srt": "text/plain; charset=utf-8",
            ".txt": "text/plain; charset=utf-8",
        }
        content_type = content_types.get(ext, "application/octet-stream")

        range_header = request.headers.get("Range")
        if not range_header or ext not in (".mp4", ".mov", ".webm", ".wav", ".mp3", ".m4a"):
            return FileResponse(
                resolved,
                media_type=content_type,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(file_size),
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
