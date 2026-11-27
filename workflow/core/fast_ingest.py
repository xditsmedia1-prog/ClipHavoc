"""
workflow/core/fast_ingest.py

Hardened Fast Ingestion & yt-dlp Wrapper:
  1. Auto-detects deno / node JS runtimes (--js-runtimes) for YouTube extraction.
  2. Fallback retry ladder on 403/429/bot checks:
       cookies.txt / optional --cookies-from-browser -> default -> ['tv', 'web_safari'] -> ['ios'] -> ['mweb'].
  3. Enforces a 60s stalled-download timeout so hung connections abort cleanly.
  4. Rejects active live streams with a clear LiveStreamRejectedError instead of hanging.
  5. Exposes probe_youtube_metadata (including 'Most Replayed' heatmap),
     fetch_youtube_word_captions (json3 -> 5-layer Hinglish), download_youtube_audio_resilient,
     download_youtube_video_slice_resilient, detect_audio_energy_windows, select_safe_whisper_model,
     and apply_glossary.
"""

import glob
import json
import logging
import os

logger = logging.getLogger(__name__)
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.core.hinglish_captions import (
    DEFAULT_HINGLISH_GLOSSARY,
    apply_glossary as _apply_glossary_core,
    sanitize_caption_text,
)
from workflow.media_utils import (
    FFMPEG_BIN,
    extract_youtube_id,
    is_youtube_url,
    load_audio_pcm,
    mask_profanity,
    probe_media,
)

DEFAULT_GTA_GLOSSARY: Dict[str, str] = dict(DEFAULT_HINGLISH_GLOSSARY)

_DEFAULT_COOKIES_PATH = os.path.join(_REPO_ROOT, "cookies.txt")
_DEFAULT_TMP_DIR = os.path.join(_REPO_ROOT, "output", "tmp")

_BOT_OR_RATE_LIMIT_MARKERS = (
    "403",
    "429",
    "sign in to confirm",
    "not a bot",
    "confirm your age",
    "cookies",
    "forbidden",
    "too many requests",
    "requested format is not available",
    "http error 403",
    "http error 429",
)


class LiveStreamRejectedError(ValueError):
    """Raised when an active YouTube live stream is passed to VOD ingestion."""


class StalledDownloadError(TimeoutError):
    """Raised when a yt-dlp download stalls with no output for >= 60s."""


def detect_js_runtimes() -> List[str]:
    """
    Auto-detect available deno / node JavaScript runtimes for yt-dlp (--js-runtimes).
    Returns yt-dlp formatted runtime specs like ['deno:C:\\...\\deno.exe', 'node:C:\\...\\node.exe'].
    """
    runtimes: List[str] = []
    candidates = [
        ("deno", ["deno", "deno.exe", os.path.expandvars(r"%USERPROFILE%\.deno\bin\deno.exe")]),
        ("node", ["node", "node.exe", r"C:\Program Files\nodejs\node.exe"]),
    ]
    for name, probes in candidates:
        found: Optional[str] = None
        for p in probes:
            which_p = shutil.which(p)
            if which_p:
                found = os.path.abspath(which_p)
                break
            if os.path.isfile(p):
                found = os.path.abspath(p)
                break
        if found:
            runtimes.append(f"{name}:{found}")
    return runtimes


def build_ytdlp_retry_ladder(
    cookies_path: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
) -> List[Tuple[str, List[str]]]:
    """
    Build the ordered yt-dlp auth/client retry ladder for 403/429/bot resilience:
      1. cookies.txt / optional --cookies-from-browser
      2. default (no cookies)
      3. player_client=['tv', 'web_safari']
      4. player_client=['ios']
      5. player_client=['mweb']
    """
    ladder: List[Tuple[str, List[str]]] = []

    c_path = cookies_path if cookies_path is not None else _DEFAULT_COOKIES_PATH
    auth_args: List[str] = []
    if c_path and os.path.isfile(c_path):
        auth_args.extend(["--cookies", c_path])
    elif cookies_from_browser:
        auth_args.extend(["--cookies-from-browser", cookies_from_browser])

    if auth_args:
        ladder.append(("cookies", auth_args))

    ladder.append(("default", []))
    ladder.append(("tv+web_safari", ["--extractor-args", "youtube:player_client=tv,web_safari"]))
    ladder.append(("ios", ["--extractor-args", "youtube:player_client=ios"]))
    ladder.append(("mweb", ["--extractor-args", "youtube:player_client=mweb"]))
    return ladder


def _run_subprocess_with_stall_timeout(
    cmd: List[str],
    stall_timeout_sec: float = 60.0,
    max_total_sec: float = 600.0,
) -> Tuple[int, str, str]:
    """
    Run a subprocess while monitoring stdout/stderr activity.
    Aborts cleanly with StalledDownloadError if no output arrives for >= stall_timeout_sec (60s)
    or total runtime exceeds max_total_sec.
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    stdout_lines: List[str] = []
    stderr_lines: List[str] = []
    last_activity = [time.monotonic()]
    lock = threading.Lock()

    def _drain(pipe: Any, target: List[str]) -> None:
        try:
            for line in iter(pipe.readline, ""):
                with lock:
                    last_activity[0] = time.monotonic()
                target.append(line)
        except Exception as exc:
            logger.debug("Subprocess pipe drain ended: %s", exc)
        finally:
            try:
                pipe.close()
            except Exception as exc:
                logger.debug("Subprocess pipe close failed: %s", exc)

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_lines), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_lines), daemon=True)
    t_out.start()
    t_err.start()

    start_time = time.monotonic()
    while proc.poll() is None:
        now = time.monotonic()
        with lock:
            idle = now - last_activity[0]
        if idle >= stall_timeout_sec:
            proc.kill()
            t_out.join(timeout=2)
            t_err.join(timeout=2)
            raise StalledDownloadError(
                f"yt-dlp stalled with no progress for {stall_timeout_sec:.0f}s."
            )
        if (now - start_time) >= max_total_sec:
            proc.kill()
            t_out.join(timeout=2)
            t_err.join(timeout=2)
            raise StalledDownloadError(
                f"yt-dlp exceeded max runtime of {max_total_sec:.0f}s."
            )
        time.sleep(0.25)

    t_out.join(timeout=2)
    t_err.join(timeout=2)
    return proc.returncode, "".join(stdout_lines), "".join(stderr_lines)


def _should_retry_ytdlp(stderr_text: str) -> bool:
    low = (stderr_text or "").lower()
    return any(marker in low for marker in _BOT_OR_RATE_LIMIT_MARKERS)


def run_ytdlp_resilient(
    base_args: List[str],
    url: str,
    cookies_path: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
    stall_timeout_sec: float = 60.0,
    max_total_sec: float = 600.0,
) -> Tuple[int, str, str, str]:
    """
    Execute yt-dlp with auto-detected JS runtimes, 60s stall watchdog,
    and automatic client/cookie retry ladder on 403/429/bot blocks.

    Returns (returncode, stdout, stderr, strategy_used).
    """
    js_runtimes = detect_js_runtimes()
    js_args: List[str] = []
    for rt in js_runtimes:
        js_args.extend(["--js-runtimes", rt])

    ladder = build_ytdlp_retry_ladder(
        cookies_path=cookies_path,
        cookies_from_browser=cookies_from_browser,
    )

    last_rc = 1
    last_out = ""
    last_err = ""
    last_strategy = "default"

    for idx, (strategy_name, extra_args) in enumerate(ladder):
        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--socket-timeout",
            "15",
            *js_args,
            *extra_args,
            *base_args,
            url,
        ]
        try:
            rc, out, err = _run_subprocess_with_stall_timeout(
                cmd,
                stall_timeout_sec=stall_timeout_sec,
                max_total_sec=max_total_sec,
            )
        except StalledDownloadError as stall_exc:
            last_rc = 124
            last_err = str(stall_exc)
            last_strategy = strategy_name
            print(f"[fast_ingest:yt-dlp] Strategy '{strategy_name}' stalled ({stall_exc}).")
            if idx < len(ladder) - 1:
                continue
            raise

        last_rc, last_out, last_err, last_strategy = rc, out, err, strategy_name
        if rc == 0:
            return rc, out, err, strategy_name

        if idx < len(ladder) - 1 and _should_retry_ytdlp(err):
            print(
                f"[fast_ingest:yt-dlp] Strategy '{strategy_name}' hit 403/429/bot check; "
                f"retrying next client strategy..."
            )
            continue

        # Also allow fallback across client ladder on generic extraction failures
        if idx < len(ladder) - 1:
            print(
                f"[fast_ingest:yt-dlp] Strategy '{strategy_name}' failed (rc={rc}); "
                f"trying next strategy..."
            )
            continue
        break

    return last_rc, last_out, last_err, last_strategy


def probe_youtube_metadata(
    url: str,
    cookies_path: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
    reject_live: bool = True,
    stall_timeout_sec: float = 60.0,
) -> Dict[str, Any]:
    """
    Probe YouTube video metadata (--dump-json --skip-download) via resilient yt-dlp wrapper.
    Rejects active live streams with LiveStreamRejectedError instead of hanging.
    Extracts title, description, duration, chapters, heatmap ('Most Replayed'), and live status.
    """
    rc, out, err, strategy = run_ytdlp_resilient(
        base_args=["--dump-json", "--skip-download", "--no-playlist"],
        url=url,
        cookies_path=cookies_path,
        cookies_from_browser=cookies_from_browser,
        stall_timeout_sec=stall_timeout_sec,
        max_total_sec=90.0,
    )
    if rc != 0 or not out.strip():
        raise RuntimeError(f"yt-dlp metadata probe failed ({strategy}): {err.strip()[:400]}")

    data = json.loads(out.splitlines()[0])
    is_live = bool(data.get("is_live")) or str(data.get("live_status", "")).lower() == "is_live"
    if reject_live and is_live:
        raise LiveStreamRejectedError(
            f"Rejected active live stream '{data.get('title', url)}': "
            "live broadcasts cannot be ingested as completed VODs without DVR capture."
        )

    return {
        "id": data.get("id") or extract_youtube_id(url) or "video",
        "title": data.get("title", ""),
        "description": data.get("description") or "",
        "duration": float(data.get("duration") or 0.0),
        "is_live": is_live,
        "live_status": data.get("live_status", ""),
        "chapters": data.get("chapters") or [],
        "heatmap": data.get("heatmap") or [],
        "uploader": data.get("uploader") or data.get("channel") or "",
        "strategy_used": strategy,
    }


def _json3_track_priority(path: str) -> Tuple[int, str]:
    """Order json3 subtitle files so Hindi tracks (.hi, .hi-orig, .hi-IN) beat English."""
    low = os.path.basename(path).lower()
    if low.endswith(".hi.json3"):
        return (0, low)
    if low.endswith(".hi-orig.json3"):
        return (1, low)
    if low.endswith(".hi-in.json3"):
        return (2, low)
    if re.search(r"\.hi(?:[-_][a-z0-9]+)*\.json3$", low):
        return (3, low)
    if low.endswith(".en.json3"):
        return (4, low)
    if low.endswith(".en-orig.json3"):
        return (5, low)
    if re.search(r"\.en(?:[-_][a-z0-9]+)*\.json3$", low):
        return (6, low)
    return (7, low)


def _prioritize_json3_files(paths: List[str]) -> List[str]:
    """Sort json3 subtitle paths prioritizing Hindi tracks ahead of English."""
    return sorted(paths, key=_json3_track_priority)


def fetch_youtube_word_captions(
    url: str,
    out_dir: Optional[str] = None,
    cookies_path: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
    stall_timeout_sec: float = 60.0,
) -> Optional[List[Dict[str, Any]]]:
    """
    Fast-path YouTube word-timed caption fetcher (~2-4 seconds).
    Dumps json3 format using hardened yt-dlp wrapper without downloading video/audio.
    Returns standard [{'word': str, 'start': float, 'end': float}, ...] with raw script
    preserved so downstream route detection can inspect Devanagari vs Latin,
    or None cleanly if captions are missing or fail.
    """
    if not is_youtube_url(url):
        return None

    video_id = extract_youtube_id(url) or "video"
    target_dir = out_dir or os.path.join(_DEFAULT_TMP_DIR, video_id)
    os.makedirs(target_dir, exist_ok=True)

    target_prefix = os.path.join(target_dir, f"subs_{video_id}")
    out_template = f"{target_prefix}.%(ext)s"

    # Check cached json3 subs (prefer Hindi tracks ahead of English)
    existing = _prioritize_json3_files(glob.glob(f"{target_prefix}*.json3"))
    for sub_file in existing:
        parsed = _parse_youtube_json3(sub_file)
        if parsed and len(parsed) >= 5:
            print(f"[fast_ingest] Loaded cached YouTube word captions from {sub_file} ({len(parsed)} words)")
            return parsed

    print(f"[fast_ingest] Querying YouTube word captions for {url} via hardened yt-dlp json3...")
    try:
        run_ytdlp_resilient(
            base_args=[
                "--skip-download",
                "--write-subs",
                "--write-auto-subs",
                "--sub-format",
                "json3",
                "--sub-lang",
                "hi,hi-orig,hi-IN,en,en-orig,en-US",
                "-o",
                out_template,
            ],
            url=url,
            cookies_path=cookies_path,
            cookies_from_browser=cookies_from_browser,
            stall_timeout_sec=min(30.0, stall_timeout_sec),
            max_total_sec=60.0,
        )
    except Exception as e:
        print(f"[fast_ingest:warning] Subtitle fetch timed out or failed ({e}); falling back to Whisper.")
        return None

    matching_files = _prioritize_json3_files(glob.glob(f"{target_prefix}*.json3"))
    if not matching_files:
        print(f"[fast_ingest] No json3 subtitles found for {url}; falling back cleanly to Whisper.")
        return None

    for sub_file in matching_files:
        parsed = _parse_youtube_json3(sub_file)
        if parsed and len(parsed) >= 5:
            print(
                f"[fast_ingest] Parsed {len(parsed)} word captions from YouTube "
                f"({os.path.basename(sub_file)})"
            )
            return parsed

    return None


def _parse_youtube_json3(json3_file_path: str) -> Optional[List[Dict[str, Any]]]:
    """Parse a YouTube json3 file into word timestamps, preserving raw Devanagari for route detection."""
    try:
        with open(json3_file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None

    events = data.get("events", [])
    if not events:
        return None

    words_data: List[Dict[str, Any]] = []

    for ev in events:
        t_start_ms = ev.get("tStartMs", 0)
        d_dur_ms = ev.get("dDurationMs", 0)
        segs = ev.get("segs", [])
        if not segs:
            continue

        for idx, seg in enumerate(segs):
            raw_text = seg.get("utf8", "")
            clean = raw_text.strip()
            if not clean or clean == "\n":
                continue

            tokens = clean.split()
            seg_offset = seg.get("tOffsetMs", 0)
            token_start = (t_start_ms + seg_offset) / 1000.0

            if idx < len(segs) - 1 and "tOffsetMs" in segs[idx + 1]:
                seg_end = (t_start_ms + segs[idx + 1]["tOffsetMs"]) / 1000.0
            else:
                seg_end = (t_start_ms + d_dur_ms) / 1000.0

            if seg_end <= token_start:
                seg_end = token_start + 0.25

            token_duration = max(0.15, (seg_end - token_start) / max(1, len(tokens)))

            for t_idx, token in enumerate(tokens):
                w_s = round(token_start + (t_idx * token_duration), 2)
                w_e = round(min(seg_end, w_s + token_duration), 2)
                sanitized = sanitize_caption_text(token)
                if not sanitized:
                    continue
                clean_tok = mask_profanity(sanitized)
                words_data.append({
                    "word": clean_tok,
                    "start": w_s,
                    "end": max(w_s + 0.10, w_e),
                })

    return words_data if len(words_data) >= 5 else None


def download_youtube_audio_resilient(
    url: str,
    output_dir: Optional[str] = None,
    cookies_path: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
    stall_timeout_sec: float = 60.0,
) -> str:
    """
    Resilient audio-first YouTube download using JS runtime detection,
    403/429/bot client fallback ladder, live-stream rejection, and 60s stall timeout.
    """
    video_id = extract_youtube_id(url) or "audio_stream"
    target_dir = output_dir or os.path.join(_DEFAULT_TMP_DIR, video_id)
    os.makedirs(target_dir, exist_ok=True)

    has_section = start_sec is not None and end_sec is not None
    out_base = os.path.join(
        target_dir,
        f"audio_{video_id}_{int(start_sec)}_{int(end_sec)}" if has_section else f"audio_{video_id}",
    )

    for ext in (".m4a", ".webm", ".opus", ".mp3", ".aac"):
        cand = f"{out_base}{ext}"
        if os.path.isfile(cand) and os.path.getsize(cand) > 32 * 1024:
            return cand

    # Reject active live streams cleanly before downloading
    probe_youtube_metadata(
        url,
        cookies_path=cookies_path,
        cookies_from_browser=cookies_from_browser,
        reject_live=True,
        stall_timeout_sec=stall_timeout_sec,
    )

    base_args = ["-f", "bestaudio/ba/b", "-o", f"{out_base}.%(ext)s"]
    if has_section:
        sec_start = max(0.0, float(start_sec) - 2.5)
        sec_end = float(end_sec) + 2.5
        base_args.extend(["--download-sections", f"*{sec_start:.2f}-{sec_end:.2f}", "--force-keyframes-at-cuts"])

    rc, _, err, strategy = run_ytdlp_resilient(
        base_args=base_args,
        url=url,
        cookies_path=cookies_path,
        cookies_from_browser=cookies_from_browser,
        stall_timeout_sec=stall_timeout_sec,
    )
    if rc != 0:
        raise RuntimeError(f"yt-dlp resilient audio download failed ({strategy}): {err.strip()[:400]}")

    for ext in (".m4a", ".webm", ".opus", ".mp3", ".aac"):
        cand = f"{out_base}{ext}"
        if os.path.isfile(cand):
            return cand

    raise RuntimeError(f"Could not locate downloaded audio for {url} in {target_dir}")


def download_youtube_video_slice_resilient(
    url: str,
    start_sec: float,
    end_sec: float,
    output_path: str,
    cookies_path: Optional[str] = None,
    cookies_from_browser: Optional[str] = None,
    temp_dir: Optional[str] = None,
    stall_timeout_sec: float = 60.0,
) -> str:
    """
    Resilient YouTube video slice download with +/-2.5s padding and FFmpeg exact trim.
    """
    video_id = extract_youtube_id(url) or "slice"
    work_tmp = temp_dir or os.path.join(_DEFAULT_TMP_DIR, video_id)
    os.makedirs(work_tmp, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    dur = float(end_sec) - float(start_sec)
    if dur <= 0:
        raise ValueError(f"Invalid clip boundaries: start={start_sec}, end={end_sec}")

    pad_start = max(0.0, float(start_sec) - 2.5)
    pad_end = float(end_sec) + 2.5
    raw_slice = os.path.join(work_tmp, f"raw_slice_{video_id}_{int(start_sec)}_{int(end_sec)}.mp4")

    rc, _, err, strategy = run_ytdlp_resilient(
        base_args=[
            "--download-sections",
            f"*{pad_start:.2f}-{pad_end:.2f}",
            "--force-keyframes-at-cuts",
            "-f",
            "bestvideo[height<=1080]+bestaudio/best[height<=1080]/b",
            "--merge-output-format",
            "mp4",
            "-o",
            raw_slice,
        ],
        url=url,
        cookies_path=cookies_path,
        cookies_from_browser=cookies_from_browser,
        stall_timeout_sec=stall_timeout_sec,
    )
    if rc != 0 or not os.path.isfile(raw_slice):
        raise RuntimeError(f"yt-dlp resilient video slice failed ({strategy}): {err.strip()[:400]}")

    offset_in_slice = float(start_sec) - pad_start
    trim_cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-ss", f"{offset_in_slice:.3f}",
        "-i", raw_slice,
        "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
        "-c:a", "aac", "-b:a", "192k",
        "-avoid_negative_ts", "make_zero",
        output_path,
    ]
    res = subprocess.run(trim_cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg slice trim failed: {res.stderr.strip()}")

    try:
        if os.path.isfile(raw_slice):
            os.remove(raw_slice)
    except Exception as exc:
        logger.debug("Failed removing raw slice temp file %s: %s", raw_slice, exc)
    return output_path


def detect_audio_energy_windows(
    audio_path: str,
    top_k: int = 12,
    window_sec: float = 35.0,
    hop_sec: float = 5.0,
    words_to_avoid: Optional[List[str]] = None,
    words_data: Optional[List[Dict[str, Any]]] = None,
    words: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Lightweight loudness-spike pre-filter:
    Scans audio PCM using sliding RMS energy windows to identify candidate viral peaks
    before LLM analysis, saving tokens and compute.
    Filters out windows containing prohibited words from words_to_avoid.
    """
    active_words = words_data if words_data is not None else words
    info = probe_media(audio_path)
    total_dur = float(info.get("duration", 0.0) or 0.0)
    if total_dur <= 0:
        return []

    if total_dur <= window_sec:
        return [{
            "start": 0.0,
            "end": round(total_dur, 2),
            "duration": round(total_dur, 2),
            "score": 1.0,
            "peak_dbfs": 0.0,
        }]

    pcm = load_audio_pcm(audio_path, sample_rate=16000)
    if len(pcm) == 0:
        return []

    sr = 16000
    win_samples = int(window_sec * sr)
    hop_samples = int(hop_sec * sr)
    avoid_set = {w.lower().strip() for w in (words_to_avoid or []) if w.strip()}

    candidates: List[Dict[str, Any]] = []
    num_steps = max(1, (len(pcm) - win_samples) // hop_samples + 1)

    for i in range(num_steps):
        s_idx = i * hop_samples
        e_idx = min(len(pcm), s_idx + win_samples)
        chunk = pcm[s_idx:e_idx]
        if len(chunk) == 0:
            continue

        w_start = round(s_idx / sr, 2)
        w_end = round(e_idx / sr, 2)

        if avoid_set and active_words:
            has_avoid = False
            for w in active_words:
                if w_start <= w.get("start", 0) <= w_end:
                    clean_w = re.sub(r"[^\w]", "", str(w.get("word") or w.get("text") or "")).lower()
                    if clean_w in avoid_set or any(a in clean_w for a in avoid_set):
                        has_avoid = True
                        break
            if has_avoid:
                continue

        rms = float(np.sqrt(np.mean(chunk ** 2) + 1e-12))
        dbfs = float(20 * np.log10(max(1e-6, rms)))
        peak_amp = float(np.max(np.abs(chunk)))
        peak_dbfs = float(20 * np.log10(max(1e-6, peak_amp)))

        candidates.append({
            "start": w_start,
            "end": w_end,
            "duration": round(w_end - w_start, 2),
            "rms": rms,
            "dbfs": dbfs,
            "peak_dbfs": peak_dbfs,
        })

    if not candidates:
        return []

    all_rms = [c["rms"] for c in candidates]
    max_rms = max(all_rms) if all_rms else 1.0
    min_rms = min(all_rms) if all_rms else 0.0
    span = max(1e-6, max_rms - min_rms)

    for c in candidates:
        c["score"] = round(float((c["rms"] - min_rms) / span), 3)

    candidates.sort(key=lambda x: x["score"], reverse=True)

    selected: List[Dict[str, Any]] = []
    for cand in candidates:
        overlap = False
        for s in selected:
            inter_start = max(cand["start"], s["start"])
            inter_end = min(cand["end"], s["end"])
            if inter_end > inter_start:
                inter_dur = inter_end - inter_start
                min_dur = min(cand["duration"], s["duration"])
                if (inter_dur / min_dur) > 0.55:
                    overlap = True
                    break
        if not overlap:
            selected.append(cand)
        if len(selected) >= top_k:
            break

    return [
        {
            "start": s["start"],
            "end": s["end"],
            "duration": s["duration"],
            "score": s["score"],
            "peak_dbfs": round(s["peak_dbfs"], 1),
        }
        for s in selected
    ]


def select_safe_whisper_model() -> str:
    """
    Check free GPU VRAM via nvidia-smi (and cached Whisper files when offline)
    before loading faster-whisper. When online, returns the VRAM-appropriate tier
    directly so transcribe_with_cache() never silently downgrades 'large-v3' to an
    older cached 'small' or 'base' model.
    """
    from workflow.core.hinglish_captions import is_cliphavoc_offline, resolve_cached_whisper_model

    preferred = "base"
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 and res.stdout.strip():
            lines = [l.strip() for l in res.stdout.strip().splitlines() if l.strip()]
            free_mb_list = [float(l) for l in lines if l.replace(".", "", 1).isdigit()]
            if free_mb_list:
                max_free_mb = max(free_mb_list)
                if max_free_mb >= 3500:
                    preferred = "large-v3"
                elif max_free_mb >= 1800:
                    preferred = "turbo"
                else:
                    preferred = "base"
    except Exception as exc:
        print(f"[fast_ingest:vram_guard] nvidia-smi probe unavailable ({exc}). Defaulting to 'base'.")

    if not is_cliphavoc_offline():
        return preferred

    try:
        resolved, _ = resolve_cached_whisper_model(preferred)
        return resolved
    except FileNotFoundError:
        return preferred


def apply_glossary(
    words: List[Dict[str, Any]],
    glossary_dict: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Delegate to clean-room Stage (c) apply_glossary preserving exact timestamps."""
    return _apply_glossary_core(words, glossary_dict)
