"""
workflow/core/fast_ingest.py

Fast Ingestion and Pre-Filtering Helpers:
1. fetch_youtube_word_captions: clean-room fast path (~2-4s) using yt-dlp json3 subtitles,
   returning standard { word, start, end } items or None on fallback.
2. detect_audio_energy_windows: lightweight loudness-spike pre-filter that finds top candidate
   energy windows before calling an LLM, with words_to_avoid filtering.
"""

import os
import sys
import json
import glob
import re
import subprocess
from typing import List, Dict, Any, Optional, Tuple
import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import (
    FFMPEG_BIN,
    load_audio_pcm,
    probe_media,
    extract_youtube_id,
    is_youtube_url,
)


def fetch_youtube_word_captions(
    url: str,
    out_dir: str = r"c:\gta clip\output\candidates",
    cookies_path: str = r"c:\gta clip\cookies.txt"
) -> Optional[List[Dict[str, Any]]]:
    """
    Fast-path YouTube word-timed caption fetcher (~2-4 seconds).
    Dumps json3 format without downloading video/audio.
    Returns standard [{'word': str, 'start': float, 'end': float}, ...]
    or None cleanly if captions are missing or fail to download (triggering Whisper fallback).
    """
    if not is_youtube_url(url):
        return None

    os.makedirs(out_dir, exist_ok=True)
    video_id = extract_youtube_id(url) or "video"

    # Pattern for json3 output
    target_prefix = os.path.join(out_dir, f"subs_{video_id}")
    out_template = f"{target_prefix}.%(ext)s"

    # Check for existing cached json3 subs (prefer Hindi for Indian/Hindi broadcasts)
    existing_hi = glob.glob(f"{target_prefix}*.hi.json3")
    existing_en = glob.glob(f"{target_prefix}*.en.json3")
    existing = existing_hi if existing_hi else (existing_en if existing_en else glob.glob(f"{target_prefix}*.json3"))
    if existing:
        parsed = _parse_youtube_json3(existing[0])
        if parsed and len(parsed) >= 5:
            print(f"[fast_ingest] Loaded cached YouTube word captions from {existing[0]} ({len(parsed)} words)")
            return parsed

    print(f"[fast_ingest] Querying YouTube word captions for {url} via yt-dlp json3...")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--skip-download",
        "--write-subs",
        "--write-auto-subs",
        "--sub-format", "json3",
        "--sub-lang", "en,en-orig,en-US,hi",
        "-o", out_template,
        url
    ]
    if os.path.isfile(cookies_path):
        cmd.extend(["--cookies", cookies_path])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except Exception as e:
        print(f"[fast_ingest:warning] Subtitle fetch timed out or failed ({e}); falling back to Whisper.")
        return None

    matching_files = glob.glob(f"{target_prefix}*.json3")
    if not matching_files:
        print(f"[fast_ingest] No json3 subtitles found for {url}; falling back cleanly to Whisper.")
        return None

    # Parse best matching json3 file
    for sub_file in matching_files:
        parsed = _parse_youtube_json3(sub_file)
        if parsed and len(parsed) >= 5:
            print(f"[fast_ingest] Successfully parsed {len(parsed)} word captions from YouTube in ~2-4s ({os.path.basename(sub_file)})")
            return parsed

    return None


def _parse_youtube_json3(json3_file_path: str) -> Optional[List[Dict[str, Any]]]:
    """Parse a YouTube json3 file into standard word timestamps."""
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

            # Split in case multiple words were bundled into one segment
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

            from workflow.media_utils import devanagari_to_hinglish, mask_profanity
            for t_idx, token in enumerate(tokens):
                w_s = round(token_start + (t_idx * token_duration), 2)
                w_e = round(min(seg_end, w_s + token_duration), 2)
                clean_tok = mask_profanity(devanagari_to_hinglish(token)).upper()
                words_data.append({
                    "word": clean_tok,
                    "start": w_s,
                    "end": max(w_s + 0.10, w_e)
                })

    return words_data if len(words_data) >= 5 else None


def detect_audio_energy_windows(
    audio_path: str,
    top_k: int = 12,
    window_sec: float = 35.0,
    hop_sec: float = 5.0,
    words_to_avoid: Optional[List[str]] = None,
    words_data: Optional[List[Dict[str, Any]]] = None
) -> List[Dict[str, Any]]:
    """
    Lightweight loudness-spike pre-filter:
    Scans audio PCM using sliding RMS energy windows to identify candidate viral peaks
    before LLM analysis, saving tokens and compute.
    Filters out windows containing prohibited words from words_to_avoid.
    """
    info = probe_media(audio_path)
    total_dur = float(info.get("duration", 0.0) or 0.0)
    if total_dur <= 0:
        return []

    # If audio is shorter than window, return single window
    if total_dur <= window_sec:
        return [{
            "start": 0.0,
            "end": round(total_dur, 2),
            "duration": round(total_dur, 2),
            "score": 1.0,
            "peak_dbfs": 0.0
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

        # Check words_to_avoid against words_data
        if avoid_set and words_data:
            has_avoid = False
            for w in words_data:
                if w_start <= w.get("start", 0) <= w_end:
                    clean_w = re.sub(r"[^\w]", "", w.get("word", "")).lower()
                    if clean_w in avoid_set or any(a in clean_w for a in avoid_set):
                        has_avoid = True
                        break
            if has_avoid:
                continue

        # Compute RMS energy & peak dBFS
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
            "peak_dbfs": peak_dbfs
        })

    if not candidates:
        return []

    # Normalize scores 0.0 - 1.0
    all_rms = [c["rms"] for c in candidates]
    max_rms = max(all_rms) if all_rms else 1.0
    min_rms = min(all_rms) if all_rms else 0.0
    span = max(1e-6, max_rms - min_rms)

    for c in candidates:
        c["score"] = round(float((c["rms"] - min_rms) / span), 3)

    # Sort descending by score
    candidates.sort(key=lambda x: x["score"], reverse=True)

    # Deduplicate overlapping windows (NMS with max 60% overlap)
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

    # Format return dicts
    return [
        {
            "start": s["start"],
            "end": s["end"],
            "duration": s["duration"],
            "score": s["score"],
            "peak_dbfs": round(s["peak_dbfs"], 1)
        }
        for s in selected
    ]


DEFAULT_GTA_GLOSSARY: Dict[str, str] = {
    "vice city": "Vice City",
    "white city": "Vice City",
    "vercetti": "Vercetti",
    "leonida": "Leonida",
    "leonardo": "Leonida",
    "lucia": "Lucia",
    "jason": "Jason",
    "los santos": "Los Santos",
    "san andreas": "San Andreas",
    "gta": "GTA",
    "gta 6": "GTA 6",
    "gta vi": "GTA VI",
}


def select_safe_whisper_model() -> str:
    """
    Check free GPU VRAM via nvidia-smi before loading local faster-whisper.
    Loads 'large-v3' only when >= 3.5 GB (3500 MB) VRAM is free.
    Otherwise steps down cleanly to 'turbo' (if >= 1800 MB free) or 'base'
    so an 8 GB GPU never runs out of memory (OOM).
    """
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
                    print(f"[fast_ingest:vram_guard] Free VRAM {max_free_mb:.0f} MB >= 3.5 GB -> Loading Whisper 'large-v3'.")
                    return "large-v3"
                elif max_free_mb >= 1800:
                    print(f"[fast_ingest:vram_guard] Free VRAM {max_free_mb:.0f} MB >= 1.8 GB -> Stepping down to Whisper 'turbo'.")
                    return "turbo"
                else:
                    print(f"[fast_ingest:vram_guard] Free VRAM {max_free_mb:.0f} MB < 1.8 GB -> Stepping down to Whisper 'base'.")
                    return "base"
    except Exception as exc:
        print(f"[fast_ingest:vram_guard] nvidia-smi probe unavailable ({exc}). Defaulting to 'base'.")

    return "base"


def apply_glossary(
    words: List[Dict[str, Any]],
    glossary_dict: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """
    Replace misheard game/character names (e.g. 'Vice City', 'Vercetti', 'Leonida')
    while preserving exact start/end word timestamps.

    Supports both single-word terms and multi-word phrases.
    Works with both 'word' and 'text' keys.
    """
    if not words:
        return words

    effective_glossary = dict(DEFAULT_GTA_GLOSSARY)
    if glossary_dict:
        effective_glossary.update(glossary_dict)

    clean_glossary = {
        k.strip().lower(): v.strip()
        for k, v in effective_glossary.items()
        if k.strip() and v.strip()
    }
    if not clean_glossary:
        return words

    phrase_entries = {k: v for k, v in clean_glossary.items() if " " in k}
    single_entries = {k: v for k, v in clean_glossary.items() if " " not in k}

    # 1. Multi-word phrase replacements
    sorted_phrases = sorted(phrase_entries.items(), key=lambda x: len(x[0].split()), reverse=True)

    i = 0
    while i < len(words):
        matched = False
        for phrase, replacement in sorted_phrases:
            phrase_tokens = phrase.split()
            k = len(phrase_tokens)
            if i + k <= len(words):
                window_tokens = [
                    re.sub(r"[^\w]", "", (words[i + j].get("word") or words[i + j].get("text") or "").strip().lower())
                    for j in range(k)
                ]
                if window_tokens == phrase_tokens:
                    span_start = words[i].get("start", 0.0)
                    span_end = words[i + k - 1].get("end", span_start + 0.5)
                    style = words[i].get("style", "normal")

                    repl_tokens = replacement.split()
                    n_repl = len(repl_tokens)
                    dur = max(0.1, span_end - span_start)
                    token_dur = dur / float(n_repl)

                    new_items = []
                    for idx, t in enumerate(repl_tokens):
                        new_items.append({
                            "word": t,
                            "text": t,
                            "start": round(span_start + (idx * token_dur), 3),
                            "end": round(span_start + ((idx + 1) * token_dur), 3),
                            "style": style,
                        })

                    words[i : i + k] = new_items
                    i += n_repl
                    matched = True
                    break
        if not matched:
            i += 1

    # 2. Single-word replacements
    for w in words:
        raw_val = w.get("word") or w.get("text") or ""
        clean_key = re.sub(r"[^\w]", "", raw_val.strip().lower())
        if clean_key in single_entries:
            replacement = single_entries[clean_key]
            leading_punc = re.match(r"^[^\w]+", raw_val)
            trailing_punc = re.search(r"[^\w]+$", raw_val)
            prefix = leading_punc.group(0) if leading_punc else ""
            suffix = trailing_punc.group(0) if trailing_punc else ""
            final_val = f"{prefix}{replacement}{suffix}"
            if "word" in w:
                w["word"] = final_val
            if "text" in w:
                w["text"] = final_val

    return words
