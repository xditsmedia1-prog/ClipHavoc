"""
[LEGACY / EXPERIMENTAL] Local Multi-Signal Moment Detection Engine for Long-Form Broadcasts and Gameplay VODs.
NOTE: The canonical production pipeline uses `workflow/run_mode.py` + `workflow/core/audio_dsp.py` + `workflow/modes/`.
This legacy utility remains for experimental multi-signal research and handles audio-only inputs safely.

Detects high-energy, viral-worthy clips using 100% local signals:
1. Audio Energy (1-sec sliding RMS / dBFS peak surges).
2. Live Chat Burst Velocity scoring (--moment-source chat | combined | audio).
3. Speech Pause / Silence Boundaries (FFmpeg silencedetect) for natural sentence snapping.
4. Silent / No-Speech Cutscene Rejection (rejects candidates with < 15% speech density).
5. Spoken language support (--spoken-language auto | en | hi for Hinglish/Hindi/English).
6. 20-45s viral arcs (3-5s setup lead-in + reaction payoff).
7. Scene Cut Dynamics (FFmpeg scene change detection gt(scene, 0.4)).
8. Optional Heatmap Spikes (yt-dlp 'Most Replayed' curve).
9. Visual Contact Sheet Generation (annotated keyframe filmstrip per candidate).
"""

import os
import sys

# Ensure repository root is on sys.path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import json
import re
import math
import argparse
import subprocess
from dataclasses import dataclass, asdict
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
import cv2

from workflow.media_utils import (
    FFMPEG_BIN,
    FFPROBE_BIN,
    load_audio_pcm,
    probe_media,
    capture_youtube_stream,
    download_youtube_audio,
    download_youtube_video_slice,
    is_youtube_url,
    extract_youtube_id
)

# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class SilenceInterval:
    start: float
    end: float
    duration: float

@dataclass
class ViralCandidate:
    candidate_id: int
    start_sec: float
    end_sec: float
    duration: float
    peak_sec: float
    peak_dbfs: float
    mean_dbfs: float
    energy_score: float
    chat_score: float
    speech_ratio: float
    scene_cuts_count: int
    heatmap_score: float
    composite_score: float
    contact_sheet_path: Optional[str] = None
    clip_path: Optional[str] = None
    reason: str = ""

# ---------------------------------------------------------------------------
# Signal 1: Audio Energy Analysis (RMS & Peak dBFS)
# ---------------------------------------------------------------------------

def compute_audio_energy_profile(
    pcm_audio: np.ndarray,
    sample_rate: int = 16000,
    window_sec: float = 1.0,
    hop_sec: float = 0.5
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Compute sliding window RMS and dBFS energy curves from 1D float32 audio.
    Returns:
        times: 1D array of window center timestamps in seconds
        rms_curve: 1D array of RMS energy
        dbfs_curve: 1D array of dBFS energy (clamped to [-80, 0])
    """
    total_samples = len(pcm_audio)
    if total_samples == 0:
        return np.zeros(0), np.zeros(0), np.zeros(0)

    win_samples = int(window_sec * sample_rate)
    hop_samples = int(hop_sec * sample_rate)

    times = []
    rms_list = []
    dbfs_list = []

    for start_idx in range(0, total_samples - win_samples + 1, hop_samples):
        chunk = pcm_audio[start_idx : start_idx + win_samples]
        rms = float(np.sqrt(np.mean(chunk**2)))
        dbfs = 20.0 * math.log10(rms) if rms > 1e-5 else -80.0
        dbfs = max(-80.0, min(0.0, dbfs))

        t_center = (start_idx + win_samples / 2.0) / sample_rate
        times.append(t_center)
        rms_list.append(rms)
        dbfs_list.append(dbfs)

    return np.array(times), np.array(rms_list), np.array(dbfs_list)

# ---------------------------------------------------------------------------
# Signal 2: Live Chat Burst Velocity Scoring
# ---------------------------------------------------------------------------

def fetch_or_parse_live_chat(
    source_url_or_file: str,
    output_dir: Optional[str] = None
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Parse live chat messages and compute chat velocity (messages per second).
    Supports:
    1. Pre-downloaded .live_chat.json files
    2. YouTube URL live chat replay download via yt-dlp
    Returns:
        times: timestamps in seconds
        velocities: messages per second
    """
    output_dir = output_dir or os.path.join(_REPO_ROOT, "output")
    # Check if a live_chat JSON file is directly provided or adjacent
    chat_file = None
    if os.path.isfile(source_url_or_file) and source_url_or_file.endswith(".json"):
        chat_file = source_url_or_file
    elif os.path.isfile(source_url_or_file):
        base = os.path.splitext(source_url_or_file)[0]
        candidates = [f"{base}.live_chat.json", os.path.join(output_dir, "stream.live_chat.json")]
        for c in candidates:
            if os.path.isfile(c):
                chat_file = c
                break

    # If YouTube URL, first try fast live chat via YouTube Data API v3 if API key available
    if not chat_file and is_youtube_url(source_url_or_file):
        from dotenv import load_dotenv
        load_dotenv(os.path.join(_REPO_ROOT, ".env"))
        api_key = os.getenv("YOUTUBE_API_KEY")
        vid_id = extract_youtube_id(source_url_or_file)
        if api_key and vid_id:
            try:
                import urllib.request
                import datetime
                v_url = f"https://www.googleapis.com/youtube/v3/videos?part=liveStreamingDetails&id={vid_id}&key={api_key}"
                with urllib.request.urlopen(v_url, timeout=4) as resp:
                    v_data = json.loads(resp.read().decode())
                details = v_data.get("items", [{}])[0].get("liveStreamingDetails", {})
                chat_id = details.get("activeLiveChatId")
                if chat_id:
                    msg_url = f"https://www.googleapis.com/youtube/v3/liveChat/messages?liveChatId={chat_id}&part=snippet&maxResults=200&key={api_key}"
                    with urllib.request.urlopen(msg_url, timeout=4) as resp2:
                        msg_data = json.loads(resp2.read().decode())
                    items = msg_data.get("items", [])
                    ts_list = []
                    for itm in items:
                        pub = itm.get("snippet", {}).get("publishedAt")
                        if pub:
                            dt = datetime.datetime.fromisoformat(pub.replace("Z", "+00:00"))
                            ts_list.append(dt.timestamp())
                    if len(ts_list) >= 10:
                        ts_list.sort()
                        # Map relative timestamps to stream duration window
                        t_min = ts_list[0]
                        timestamps = [t - t_min for t in ts_list]
                        max_t = max(1.0, max(timestamps))
                        bins = np.arange(0, math.ceil(max_t) + 1, 1.0)
                        counts, bin_edges = np.histogram(timestamps, bins=bins)
                        times = (bin_edges[:-1] + bin_edges[1:]) / 2.0
                        velocities = counts.astype(np.float32)
                        return times, velocities
            except Exception:
                pass

    # If YouTube URL and not fetched via API, attempt to download live chat replay via yt-dlp
    if not chat_file and is_youtube_url(source_url_or_file):
        chat_out = os.path.join(output_dir, "temp_chat")
        cmd = [
            sys.executable, "-m", "yt_dlp",
            "--skip-download",
            "--write-subs",
            "--sub-langs", "live_chat",
            "-o", chat_out,
            source_url_or_file
        ]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
            candidate_chat = f"{chat_out}.live_chat.json"
            if os.path.isfile(candidate_chat):
                chat_file = candidate_chat
        except Exception:
            pass

    if not chat_file or not os.path.isfile(chat_file):
        return np.zeros(0), np.zeros(0)

    # Parse timestamps from chat jsonl lines
    timestamps = []
    try:
        with open(chat_file, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    # Look for replayChatItemAction videoOffsetTimeMsec
                    action = obj.get("replayChatItemAction", {})
                    offset_ms = action.get("videoOffsetTimeMsec")
                    if offset_ms is not None:
                        timestamps.append(float(offset_ms) / 1000.0)
                        continue

                    # Fallback check inside actions
                    actions = action.get("actions", [])
                    if actions:
                        item = actions[0].get("addChatItemAction", {}).get("item", {})
                        renderer = item.get("liveChatTextMessageRenderer", {})
                        ts_usec = renderer.get("timestampUsec")
                        if ts_usec:
                            timestamps.append(float(ts_usec) / 1000000.0)
                except Exception:
                    continue
    except Exception as e:
        print(f"[moment_detector] Error parsing chat file {chat_file}: {e}")
        return np.zeros(0), np.zeros(0)

    if not timestamps:
        return np.zeros(0), np.zeros(0)

    timestamps = np.array(sorted(timestamps))
    max_t = timestamps[-1]
    bucket_sec = 2.0
    num_buckets = int(math.ceil(max_t / bucket_sec)) + 1
    counts = np.zeros(num_buckets)

    for t in timestamps:
        b_idx = int(t / bucket_sec)
        if b_idx < num_buckets:
            counts[b_idx] += 1

    times = np.arange(num_buckets) * bucket_sec
    velocities = counts / bucket_sec  # messages / sec
    return times, velocities

# ---------------------------------------------------------------------------
# Signal 3: FFmpeg Silence & Pause Detection
# ---------------------------------------------------------------------------

def detect_silence_intervals(
    file_path: str,
    start_sec: Optional[float] = None,
    duration_sec: Optional[float] = None,
    noise_db: str = "-30dB",
    min_duration: float = 0.35
) -> List[SilenceInterval]:
    """Parse FFmpeg silencedetect filter output to locate natural pauses in speech."""
    cmd = [FFMPEG_BIN, "-y", "-v", "info"]
    if start_sec is not None and start_sec > 0:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", file_path])
    if duration_sec is not None and duration_sec > 0:
        cmd.extend(["-t", f"{duration_sec:.3f}"])
    cmd.extend([
        "-af", f"silencedetect=noise={noise_db}:d={min_duration}",
        "-f", "null",
        "-"
    ])

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    _, stderr_text = proc.communicate()

    silences: List[SilenceInterval] = []
    silence_start = None

    start_pattern = re.compile(r"silence_start:\s*([0-9.]+)")
    end_pattern = re.compile(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)")

    time_offset = start_sec if start_sec else 0.0

    for line in stderr_text.splitlines():
        m_start = start_pattern.search(line)
        if m_start:
            silence_start = float(m_start.group(1)) + time_offset
            continue

        m_end = end_pattern.search(line)
        if m_end and silence_start is not None:
            silence_end = float(m_end.group(1)) + time_offset
            sil_dur = float(m_end.group(2))
            silences.append(SilenceInterval(start=silence_start, end=silence_end, duration=sil_dur))
            silence_start = None

    return silences

# ---------------------------------------------------------------------------
# Signal 4: Cutscene / Speech Density Gate
# ---------------------------------------------------------------------------

def compute_speech_ratio(
    start_sec: float,
    end_sec: float,
    silences: List[SilenceInterval]
) -> float:
    """
    Calculate the ratio of spoken dialogue within [start_sec, end_sec].
    Rejects long silent cutscenes where speech_ratio < 0.15 (15%).
    """
    total_dur = end_sec - start_sec
    if total_dur <= 0:
        return 0.0

    silence_dur = 0.0
    for s in silences:
        if s.end > start_sec and s.start < end_sec:
            overlap_start = max(start_sec, s.start)
            overlap_end = min(end_sec, s.end)
            silence_dur += max(0.0, overlap_end - overlap_start)

    speech_dur = max(0.0, total_dur - silence_dur)
    return round(speech_dur / total_dur, 2)

def check_vocal_silence_gap(
    start_sec: float,
    end_sec: float,
    silences: List[SilenceInterval],
    max_gap_sec: float = 8.0
) -> Tuple[bool, float]:
    """
    Verify there are no awkward dead silence gaps > max_gap_sec within [start_sec, end_sec].
    Returns (has_long_gap, max_gap_found).
    """
    max_gap = 0.0
    for s in silences:
        if s.end > start_sec and s.start < end_sec:
            overlap_start = max(start_sec, s.start)
            overlap_end = min(end_sec, s.end)
            gap = max(0.0, overlap_end - overlap_start)
            if gap > max_gap:
                max_gap = gap

    has_long_gap = (max_gap > max_gap_sec)
    return has_long_gap, round(max_gap, 2)

def check_face_presence(
    media_path: str,
    start_sec: float,
    end_sec: float,
    facecam_crop: Tuple[int, int, int, int] = (435, 615, 34, 288),
    sample_interval: float = 2.0,
    cascade_path: Optional[str] = None
) -> float:
    """
    Sample streamer face presence every sample_interval seconds in facecam crop region
    using OpenCV Haar Cascade.
    Returns:
        face_ratio (0.0 to 1.0): fraction of sampled frames containing a detected face.
        A ratio < 0.70 indicates streamer AFK, empty chair, or disabled webcam.
    """
    cascade_path = cascade_path or os.path.join(_REPO_ROOT, "assets", "haarcascade_frontalface_default.xml")
    if not os.path.isfile(cascade_path):
        return 1.0  # Cascade unavailable, avoid false negative rejection

    face_cascade = cv2.CascadeClassifier(cascade_path)
    if face_cascade.empty():
        return 1.0

    cy1, cy2, cx1, cx2 = facecam_crop
    cap = cv2.VideoCapture(media_path)
    if not cap.isOpened():
        return 1.0

    total_frames = 0
    face_frames = 0

    try:
        for t in np.arange(start_sec, end_sec, sample_interval):
            cap.set(cv2.CAP_PROP_POS_MSEC, float(t * 1000.0))
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            total_frames += 1
            h, w = frame.shape[:2]
            y1, y2 = min(cy1, h), min(cy2, h)
            x1, x2 = min(cx1, w), min(cx2, w)
            if y2 <= y1 or x2 <= x1:
                continue

            crop = frame[y1:y2, x1:x2]
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=3, minSize=(30, 30))
            if len(faces) > 0:
                face_frames += 1
    finally:
        cap.release()

    if total_frames == 0:
        return 1.0
    return round(face_frames / total_frames, 2)

# ---------------------------------------------------------------------------
# Signal 5: FFmpeg Scene-Cut Detection
# ---------------------------------------------------------------------------

def detect_scene_cuts(
    file_path: str,
    start_sec: float,
    duration_sec: float,
    threshold: float = 0.4
) -> List[float]:
    """Detect major visual scene transitions within a given interval."""
    cmd = [
        FFMPEG_BIN, "-y", "-v", "info",
        "-ss", f"{start_sec:.3f}",
        "-i", file_path,
        "-t", f"{duration_sec:.3f}",
        "-vf", f"select='gt(scene,{threshold})',showinfo",
        "-f", "null",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    _, stderr_text = proc.communicate()

    cut_pts = []
    pts_pattern = re.compile(r"pts_time:\s*([0-9.]+)")

    for line in stderr_text.splitlines():
        if "showinfo" in line:
            m = pts_pattern.search(line)
            if m:
                cut_pts.append(start_sec + float(m.group(1)))

    return cut_pts

# ---------------------------------------------------------------------------
# Signal 6: Optional yt-dlp Heatmap Spikes
# ---------------------------------------------------------------------------

def fetch_ytdlp_heatmap(url_or_video_id: str) -> List[Dict[str, float]]:
    """Fetch YouTube 'Most Replayed' heatmap curve using yt-dlp if URL is provided."""
    if not url_or_video_id.startswith("http://") and not url_or_video_id.startswith("https://"):
        return []

    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--dump-json",
        "--skip-download",
        url_or_video_id
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=25)
        if res.returncode == 0:
            data = json.loads(res.stdout)
            heatmap = data.get("heatmap")
            if heatmap and isinstance(heatmap, list):
                return [
                    {
                        "start_time": float(item.get("start_time", 0.0)),
                        "end_time": float(item.get("end_time", 0.0)),
                        "value": float(item.get("value", 0.0))
                    }
                    for item in heatmap
                ]
    except Exception:
        pass

    return []

# ---------------------------------------------------------------------------
# Signal 3: Streamer Webcam Visual Motion Energy (Cutscene Rejection)
# ---------------------------------------------------------------------------

def compute_webcam_motion_energy(
    media_path: str,
    facecam_crop: Tuple[int, int, int, int] = (435, 615, 34, 288),
    sample_fps: float = 2.0
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Extract temporal motion variance inside the streamer's webcam crop using FFmpeg.
    Returns times (seconds) and motion_energy (mean absolute pixel diff).
    Streamer actively talking/reacting: motion >= 4.0 - 25.0+.
    NPC cutscene/idle phone call: motion < 3.2.
    """
    cy1, cy2, cx1, cx2 = facecam_crop
    cw, ch = abs(cx2 - cx1), abs(cy2 - cy1)
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", media_path,
        "-vf", f"fps={sample_fps},crop={cw}:{ch}:{cx1}:{cy1},format=gray",
        "-f", "rawvideo", "-"
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        raw_bytes, _ = proc.communicate(timeout=35)
        num_frames = len(raw_bytes) // (cw * ch)
        if num_frames < 2:
            return np.zeros(0), np.zeros(0)
        frames = np.frombuffer(raw_bytes[:num_frames * cw * ch], dtype=np.uint8).reshape((num_frames, ch, cw))
        diffs = np.mean(np.abs(np.diff(frames.astype(np.float32), axis=0)), axis=(1, 2))
        times = np.arange(1, num_frames) / sample_fps
        return times, diffs
    except Exception as e:
        print(f"[moment_detector] Notice: Webcam motion extraction skipped ({e})")
        return np.zeros(0), np.zeros(0)

# ---------------------------------------------------------------------------
# Boundary Snapping Engine (Target 35-55s Viral Arcs with +12s Payoff)
# ---------------------------------------------------------------------------

def snap_clip_boundaries(
    peak_sec: float,
    media_duration: float,
    silences: List[SilenceInterval],
    target_duration: float = 45.0,
    min_duration: float = 35.0,
    max_duration: float = 55.0,
    lead_in: float = 24.0,
    reaction_tail: float = 12.0
) -> Tuple[float, float]:
    """
    Snap candidate window to natural speech pauses before and after the peak reaction.
    - Setup lead-in: 18-24 seconds before peak.
    - Reaction tail: +10 to +12 seconds AFTER peak reaction (so a reaction payoff finishes cleanly).
    - Clamped within 35s - 55s (target 45s).
    """
    raw_start = max(0.0, peak_sec - lead_in)
    raw_end = min(media_duration, peak_sec + reaction_tail)

    # Snap start to a natural pause before the peak
    snapped_start = raw_start
    best_start_diff = float("inf")
    for s in silences:
        if s.end < peak_sec and abs(s.end - raw_start) < 6.0:
            diff = abs(s.end - raw_start)
            if diff < best_start_diff:
                best_start_diff = diff
                snapped_start = s.end

    if peak_sec - snapped_start < 6.0:
        snapped_start = max(0.0, peak_sec - 6.0)

    # Snap end to a speech pause at least 8.0s AFTER the peak reaction (prevents mid-sentence cuts)
    desired_min_end = min(media_duration, peak_sec + 8.0)
    snapped_end = min(media_duration, snapped_start + target_duration)
    best_end_diff = float("inf")
    for s in silences:
        if s.start >= desired_min_end and abs(s.start - snapped_end) < 7.0:
            diff = abs(s.start - snapped_end)
            if diff < best_end_diff:
                best_end_diff = diff
                snapped_end = s.start

    if snapped_end < desired_min_end:
        snapped_end = min(media_duration, peak_sec + 9.5)

    dur = snapped_end - snapped_start
    if dur < min_duration:
        needed = min_duration - dur
        snapped_start = max(0.0, snapped_start - needed * 0.5)
        snapped_end = min(media_duration, snapped_end + needed * 0.5)
    elif dur > max_duration:
        snapped_end = snapped_start + max_duration

    snapped_start = round(max(0.0, snapped_start), 2)
    snapped_end = round(min(media_duration, snapped_end), 2)

    return snapped_start, snapped_end

# ---------------------------------------------------------------------------
# Visual Contact Sheet Generator
# ---------------------------------------------------------------------------

def generate_contact_sheet(
    media_path: str,
    start_sec: float,
    end_sec: float,
    output_path: str,
    num_frames: int = 5,
    thumb_w: int = 360,
    thumb_h: int = 202
) -> Optional[str]:
    """Extract evenly spaced keyframes across candidate interval into an annotated filmstrip."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    duration = end_sec - start_sec
    if duration <= 0:
        return None

    timestamps = [start_sec + (duration / (num_frames + 1)) * (i + 1) for i in range(num_frames)]
    frames = []

    for idx, ts in enumerate(timestamps):
        cmd = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-ss", f"{ts:.2f}",
            "-i", media_path,
            "-vframes", "1",
            "-f", "image2pipe",
            "-vcodec", "png",
            "-"
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        raw_img, _ = proc.communicate()
        if len(raw_img) > 0:
            arr = np.frombuffer(raw_img, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is not None:
                resized = cv2.resize(img, (thumb_w, thumb_h))
                label = f"{ts:.1f}s"
                cv2.rectangle(resized, (0, thumb_h - 26), (80, thumb_h), (0, 0, 0), -1)
                cv2.putText(
                    resized, label, (5, thumb_h - 7),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 1, cv2.LINE_AA
                )
                frames.append(resized)

    if not frames:
        return None

    filmstrip = np.hstack(frames)
    bar_h = 36
    title_bar = np.zeros((bar_h, filmstrip.shape[1], 3), dtype=np.uint8)
    title_bar[:] = (20, 20, 25)
    title_text = f"CANDIDATE: {start_sec:.1f}s - {end_sec:.1f}s (Dur: {duration:.1f}s)"
    cv2.putText(
        title_bar, title_text, (15, 24),
        cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA
    )

    contact_sheet = np.vstack([title_bar, filmstrip])
    cv2.imwrite(output_path, contact_sheet)
    return output_path

# ---------------------------------------------------------------------------
# Core Pipeline: find_viral_moments
# ---------------------------------------------------------------------------

def find_viral_moments(
    media_path: str,
    top_n: int = 3,
    output_dir: Optional[str] = None,
    source_url: Optional[str] = None,
    moment_source: str = "combined",
    spoken_language: str = "auto",
    capture_seconds: int = 180,
    min_clip_duration: float = 35.0,
    max_clip_duration: float = 55.0,
    target_clip_duration: float = 45.0,
    min_speech_ratio: float = 0.15,
    window_sec: float = 1.0,
    hop_sec: float = 0.5
) -> List[ViralCandidate]:
    """
    Main entry point for local moment detection across any video or audio stream.
    Supports chat burst velocity scoring, cutscene rejection, and multi-language spoken awareness.
    """
    output_dir = output_dir or os.path.join(_REPO_ROOT, "output")
    os.makedirs(output_dir, exist_ok=True)
    candidates_dir = output_dir if output_dir.endswith("candidates") else os.path.join(output_dir, "candidates")
    os.makedirs(candidates_dir, exist_ok=True)

    # Audio-first stream ingestion for YouTube URLs: download audio-only first
    if is_youtube_url(media_path):
        source_url = media_path
        print(f"\n[moment_detector:audio_first] Audio-first ingest: downloading audio-only via yt-dlp -f bestaudio...")
        captured_path = download_youtube_audio(
            url=media_path,
            output_dir=candidates_dir
        )
        media_path = captured_path

    info = probe_media(media_path)
    total_duration = info["duration"]
    has_video = bool((info.get("width") or 0) > 0 and (info.get("height") or 0) > 0 and info.get("video_codec"))
    print(f"\n[moment_detector] Loaded Media: {os.path.basename(media_path)} ({total_duration:.1f}s, {info['width']}x{info['height']}, has_video={has_video})")
    print(f"[moment_detector] Config -> Moment Source: '{moment_source}', Spoken Language: '{spoken_language}', Min Speech Ratio: {min_speech_ratio*100:.0f}%")

    # 1. Extract 16kHz mono PCM directly via FFmpeg pipe (Zero PyAV)
    print("[moment_detector] Extracting 16kHz mono audio PCM...")
    pcm_audio = load_audio_pcm(media_path, sample_rate=16000)
    if len(pcm_audio) == 0:
        print("[moment_detector] Warning: No audio stream detected.")
        return []

    # 2. Compute audio energy profile
    times, rms_curve, dbfs_curve = compute_audio_energy_profile(
        pcm_audio, sample_rate=16000, window_sec=window_sec, hop_sec=hop_sec
    )
    if len(dbfs_curve) == 0:
        return []

    mean_dbfs = float(np.mean(dbfs_curve))
    std_dbfs = float(np.std(dbfs_curve))
    p85_dbfs = float(np.percentile(dbfs_curve, 85))

    print(f"[moment_detector] Audio Energy -> Mean: {mean_dbfs:.1f} dBFS, 85th %ile: {p85_dbfs:.1f} dBFS")

    # 3. Detect Silence Intervals for phrase snapping & cutscene rejection
    print("[moment_detector] Detecting speech pauses via FFmpeg silencedetect...")
    silences = detect_silence_intervals(media_path, noise_db="-30dB", min_duration=0.35)
    print(f"[moment_detector] Identified {len(silences)} speech pause intervals.")

    # 4. Ingest Live Chat Velocity (if available)
    chat_times, chat_velocities = np.zeros(0), np.zeros(0)
    chat_available = False
    if moment_source in ("chat", "combined"):
        chat_source = source_url if source_url else media_path
        chat_times, chat_velocities = fetch_or_parse_live_chat(chat_source, output_dir=output_dir)
        if len(chat_velocities) > 0 and np.max(chat_velocities) > 0:
            chat_available = True
            mean_chat = float(np.mean(chat_velocities))
            max_chat = float(np.max(chat_velocities))
            print(f"[moment_detector] Live Chat Ingested -> Mean: {mean_chat:.1f} msg/s, Peak: {max_chat:.1f} msg/s")
        else:
            if moment_source == "chat":
                print("[moment_detector] Notice: Live chat unavailable. Falling back cleanly to audio+speech energy.")
                moment_source = "audio"

    # 5. Extract Streamer Webcam Motion Energy (skip cleanly on audio-only inputs)
    if has_video:
        print("[moment_detector] Extracting streamer webcam visual motion energy...")
        motion_times, motion_vals = compute_webcam_motion_energy(media_path)
        if len(motion_vals) > 0:
            mean_m = float(np.mean(motion_vals))
            max_m = float(np.max(motion_vals))
            print(f"[moment_detector] Webcam Motion -> Mean: {mean_m:.1f}, Peak: {max_m:.1f}")
    else:
        print("[moment_detector] Audio-only input detected; skipping webcam motion & visual face checks.")
        motion_times, motion_vals = np.zeros(0), np.zeros(0)

    # 6. Ingest Heatmap Data (if available)
    heatmap_data = fetch_ytdlp_heatmap(source_url) if source_url else []
    if heatmap_data:
        print(f"[moment_detector] Ingested {len(heatmap_data)} yt-dlp heatmap data points.")

    # 7. Peak Finding with Non-Maximum Suppression (min spacing 30s)
    candidate_peaks = []
    min_peak_spacing = 30.0

    # Score calculation per time step
    for i in range(1, len(dbfs_curve) - 1):
        t_curr = times[i]
        # Audio energy component
        a_score = max(0.0, (dbfs_curve[i] - mean_dbfs) / max(1.0, std_dbfs))

        # Chat velocity component
        c_score = 0.0
        if chat_available and len(chat_times) > 0:
            closest_idx = np.argmin(np.abs(chat_times - t_curr))
            c_score = float(chat_velocities[closest_idx])

        # Composite step score
        if moment_source == "chat" and chat_available:
            step_score = c_score * 0.75 + a_score * 0.25
        elif moment_source == "combined" and chat_available:
            step_score = a_score * 0.50 + c_score * 0.35
        else:
            step_score = a_score

        if (dbfs_curve[i] > dbfs_curve[i - 1] and dbfs_curve[i] >= dbfs_curve[i + 1]) or (step_score >= 1.5):
            candidate_peaks.append((t_curr, dbfs_curve[i], rms_curve[i], c_score, step_score))

    candidate_peaks.sort(key=lambda x: x[4], reverse=True)

    # Filter by minimum spacing
    selected_peaks = []
    for t_peak, dbfs_val, rms_val, c_val, s_val in candidate_peaks:
        if not any(abs(t_peak - sp[0]) < min_peak_spacing for sp in selected_peaks):
            selected_peaks.append((t_peak, dbfs_val, rms_val, c_val, s_val))
            if len(selected_peaks) >= top_n * 3:
                break

    # If no candidate peaks, pick evenly spaced peaks
    if not selected_peaks and len(candidate_peaks) > 0:
        selected_peaks = candidate_peaks[:top_n]

    # 8. Build, Validate & Rank Viral Candidates (with Webcam Face Gate, No Dead Gaps & +12s Payoff)
    candidates: List[ViralCandidate] = []
    for idx, (t_peak, dbfs_peak, rms_peak, c_peak, s_peak) in enumerate(selected_peaks):
        start_sec, end_sec = snap_clip_boundaries(
            peak_sec=t_peak,
            media_duration=total_duration,
            silences=silences,
            target_duration=target_clip_duration,
            min_duration=min_clip_duration,
            max_duration=max_clip_duration,
            lead_in=24.0,
            reaction_tail=12.0
        )
        clip_dur = end_sec - start_sec

        # 1. Speech Density Check (Reject Silent Cutscenes)
        speech_ratio = compute_speech_ratio(start_sec, end_sec, silences)
        if speech_ratio < min_speech_ratio:
            print(f"[moment_detector] Skipping candidate at {t_peak:.1f}s: Silent cutscene detected (speech ratio: {speech_ratio*100:.0f}% < {min_speech_ratio*100:.0f}%)")
            continue

        # 2. Vocal Density & Long Silence Gate (Reject dead air gaps > 8.0s)
        has_dead_gap, max_gap = check_vocal_silence_gap(start_sec, end_sec, silences, max_gap_sec=8.0)
        if has_dead_gap:
            print(f"[moment_detector] Skipping candidate at {t_peak:.1f}s: Long silence gap detected ({max_gap:.1f}s > 8.0s dead air - non-vocal filler)")
            continue

        # 3. Streamer Face Presence Check (skip on audio-only inputs)
        if has_video:
            face_ratio = check_face_presence(media_path, start_sec, end_sec, facecam_crop=(435, 615, 34, 288), sample_interval=2.0)
            if face_ratio < 0.70:
                print(f"[moment_detector] Skipping candidate at {t_peak:.1f}s: Streamer face missing ({face_ratio*100:.0f}% < 70% threshold - streamer AFK / empty chair)")
                continue

        # 4. Webcam Motion Check (Reject NPC Cutscenes / Streamer Inactive)
        cand_motion = 5.0
        if has_video and len(motion_times) > 0:
            mask = (motion_times >= start_sec) & (motion_times <= end_sec)
            if np.any(mask):
                cand_motion = float(np.mean(motion_vals[mask]))

        if has_video and cand_motion < 3.2:
            print(f"[moment_detector] Skipping candidate at {t_peak:.1f}s: Streamer inactive / static webcam ({cand_motion:.1f} < 3.2 motion threshold - likely NPC cutscene)")
            continue

        # Scene Cuts within interval
        scene_cuts = detect_scene_cuts(media_path, start_sec=start_sec, duration_sec=clip_dur, threshold=0.45) if has_video else []

        # Heatmap score
        heat_score = 0.0
        if heatmap_data:
            overlapping_points = [
                pt["value"] for pt in heatmap_data
                if (pt["start_time"] <= end_sec and pt["end_time"] >= start_sec)
            ]
            if overlapping_points:
                heat_score = float(np.mean(overlapping_points))

        # Final Composite Score: Audio Peak + Streamer Motion + Chat Velocity + Scene Cuts
        norm_energy = max(0.0, (dbfs_peak - mean_dbfs) / max(1.0, std_dbfs))
        composite_score = (
            norm_energy * 0.40 +
            min(2.0, cand_motion / 6.0) * 0.25 +
            (c_peak / 10.0) * 0.20 +
            min(5, len(scene_cuts)) * 0.10 +
            heat_score * 0.05
        )

        contact_path = os.path.join(output_dir, f"contact_sheet_cand_{idx + 1}.jpg")
        if has_video:
            generate_contact_sheet(
                media_path=media_path,
                start_sec=start_sec,
                end_sec=end_sec,
                output_path=contact_path,
                num_frames=5
            )

        reason_parts = [f"Energy: {dbfs_peak:.1f} dBFS (+{(dbfs_peak - mean_dbfs):.1f}dB)"]
        if c_peak > 0:
            reason_parts.append(f"Chat Burst: {c_peak:.1f} msg/s")
        reason_parts.append(f"Speech Ratio: {speech_ratio*100:.0f}%")

        cand = ViralCandidate(
            candidate_id=idx + 1,
            start_sec=start_sec,
            end_sec=end_sec,
            duration=round(clip_dur, 2),
            peak_sec=round(t_peak, 2),
            peak_dbfs=round(dbfs_peak, 2),
            mean_dbfs=round(mean_dbfs, 2),
            energy_score=round(norm_energy, 2),
            chat_score=round(c_peak, 2),
            speech_ratio=speech_ratio,
            scene_cuts_count=len(scene_cuts),
            heatmap_score=round(heat_score, 2),
            composite_score=round(composite_score, 2),
            contact_sheet_path=contact_path if os.path.exists(contact_path) else None,
            reason=" | ".join(reason_parts)
        )
        candidates.append(cand)
        if len(candidates) >= top_n:
            break

    candidates.sort(key=lambda c: c.composite_score, reverse=True)
    top_candidates = candidates[:top_n]
    for i, c in enumerate(top_candidates):
        c.candidate_id = i + 1
        clip_name = f"clip_{c.candidate_id:02d}.mp4"
        clip_path = os.path.join(candidates_dir, clip_name)
        if source_url and is_youtube_url(source_url):
            print(f"[moment_detector:slice] Audio-first: Downloading ONLY winning video slice #{c.candidate_id} ({c.start_sec:.2f}s - {c.end_sec:.2f}s)...")
            download_youtube_video_slice(
                url=source_url,
                start_sec=c.start_sec,
                end_sec=c.end_sec,
                output_path=clip_path
            )
            c.clip_path = clip_path
        elif has_video:
            print(f"[moment_detector] Extracting candidate #{c.candidate_id} ({c.start_sec:.2f}s - {c.end_sec:.2f}s) -> {clip_path}...")
            slice_cmd = [
                FFMPEG_BIN, "-y", "-v", "error",
                "-ss", f"{c.start_sec:.3f}",
                "-to", f"{c.end_sec:.3f}",
                "-i", media_path,
                "-c:v", "h264_nvenc", "-preset", "p2", "-cq", "20",
                "-c:a", "aac", "-b:a", "192k",
                clip_path
            ]
            res = subprocess.run(slice_cmd, capture_output=True, text=True)
            if res.returncode != 0:
                slice_cmd_fallback = [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-ss", f"{c.start_sec:.3f}",
                    "-to", f"{c.end_sec:.3f}",
                    "-i", media_path,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-c:a", "aac", "-b:a", "192k",
                    clip_path
                ]
                subprocess.run(slice_cmd_fallback, check=True)
            c.clip_path = clip_path
        else:
            c.clip_path = None

    manifest_path = os.path.join(candidates_dir, "candidates_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump([asdict(c) for c in top_candidates], f, indent=2)

    print(f"\n[moment_detector] Identified and extracted {len(top_candidates)} Valid Viral Candidates -> {manifest_path}")
    for c in top_candidates:
        print(f"  #{c.candidate_id}: [{c.start_sec}s - {c.end_sec}s] ({c.duration}s) | Peak: {c.peak_sec}s | Score: {c.composite_score} ({c.reason}) -> {c.clip_path}")

    return top_candidates

def main():
    parser = argparse.ArgumentParser(description="Multi-Signal Local Viral Moment Detector (Chat + Audio + Cutscene Gate)")
    parser.add_argument("--input", "-i", required=True, help="Path to input video/audio file or stream URL")
    parser.add_argument("--top", "-n", type=int, default=3, help="Number of viral clips to extract (default: 3)")
    parser.add_argument("--output-dir", "-o", default=os.path.join(_REPO_ROOT, "output"), help="Directory for output manifest and contact sheets")
    parser.add_argument("--url", help="Optional YouTube URL for live chat and heatmap correlation")
    parser.add_argument(
        "--moment-source",
        choices=["chat", "combined", "audio"],
        default="combined",
        help="Moment discovery source: chat, combined, or audio (default: combined)"
    )
    parser.add_argument(
        "--spoken-language",
        choices=["auto", "en", "hi"],
        default="auto",
        help="Spoken audio language: auto, en, or hi for Hindi/Hinglish (default: auto)"
    )
    parser.add_argument("--capture-seconds", type=int, default=180, help="Seconds of live stream/VOD to capture if input is a URL (default: 180)")
    parser.add_argument("--min-duration", type=float, default=35.0, help="Min clip duration (default: 35s)")
    parser.add_argument("--max-duration", type=float, default=55.0, help="Max clip duration (default: 55s)")
    parser.add_argument("--target-duration", type=float, default=45.0, help="Target clip duration (default: 45s)")
    parser.add_argument("--min-speech", type=float, default=0.15, help="Min speech ratio to filter silent cutscenes (default: 0.15)")

    args = parser.parse_args()

    find_viral_moments(
        media_path=args.input,
        top_n=args.top,
        output_dir=args.output_dir,
        source_url=args.url,
        moment_source=args.moment_source,
        spoken_language=args.spoken_language,
        capture_seconds=args.capture_seconds,
        min_clip_duration=args.min_duration,
        max_clip_duration=args.max_duration,
        target_clip_duration=args.target_duration,
        min_speech_ratio=args.min_speech
    )

if __name__ == "__main__":
    main()
