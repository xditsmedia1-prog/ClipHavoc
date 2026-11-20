"""
workflow/dead_air_cutter.py

Surgical Dead-Air Jump Cutter:
Scans for stretches > 1.5s of zero spoken words and flat RMS audio energy,
then jump-cuts them with FFmpeg (preserving 0.25s breath buffer on each side)
BEFORE final Whisper/Gemini timing runs so A/V sync stays 0.0ms.
"""

import os
import re
import sys
import shutil
import subprocess
from typing import List, Dict, Any, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN, probe_media


def detect_silence_stretches(
    video_path: str,
    noise_db: str = "-32dB",
    min_duration: float = 1.5
) -> List[Tuple[float, float]]:
    """
    Runs FFmpeg silencedetect to find all silence stretches >= min_duration.
    Returns list of (start_sec, end_sec).
    """
    cmd = [
        FFMPEG_BIN, "-y", "-v", "info",
        "-i", video_path,
        "-af", f"silencedetect=noise={noise_db}:d={min_duration}",
        "-f", "null",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    _, stderr_text = proc.communicate()

    silences: List[Tuple[float, float]] = []
    silence_start = None

    start_pattern = re.compile(r"silence_start:\s*([0-9.]+)")
    end_pattern = re.compile(r"silence_end:\s*([0-9.]+)")

    for line in stderr_text.splitlines():
        m_start = start_pattern.search(line)
        if m_start:
            silence_start = float(m_start.group(1))
            continue

        m_end = end_pattern.search(line)
        if m_end and silence_start is not None:
            silence_end = float(m_end.group(1))
            if silence_end > silence_start:
                silences.append((silence_start, silence_end))
            silence_start = None

    return silences


def trim_dead_air(
    input_video: str,
    output_video: str,
    words_data: Optional[List[Dict[str, Any]]] = None,
    min_silence_sec: float = 1.5,
    breath_buffer: float = 0.25,
    noise_db: str = "-32dB"
) -> Tuple[str, int]:
    """
    Surgically remove dead air stretches > min_silence_sec.
    Preserves breath_buffer seconds on each side of the speech boundary.
    Returns (result_video_path, num_cuts_made).
    """
    probe = probe_media(input_video)
    total_dur = probe.get("duration", 0.0) or 0.0
    if total_dur < (min_silence_sec * 2):
        return input_video, 0

    raw_silences = detect_silence_stretches(input_video, noise_db=noise_db, min_duration=min_silence_sec)
    if not raw_silences:
        print(f"[dead_air_cutter] No dead-air stretches > {min_silence_sec:.1f}s found in {os.path.basename(input_video)}.")
        return input_video, 0

    valid_cuts: List[Tuple[float, float]] = []
    for s_start, s_end in raw_silences:
        dur = s_end - s_start
        if dur < min_silence_sec:
            continue

        # If words_data is available, check whether any word is spoken during this interval
        if words_data:
            has_word = any(
                float(w.get("start", 0.0)) < s_end and float(w.get("end", 0.0)) > s_start
                for w in words_data
            )
            if has_word:
                continue

        cut_start = s_start + breath_buffer
        cut_end = s_end - breath_buffer
        if cut_end - cut_start >= 0.8:
            valid_cuts.append((round(cut_start, 3), round(cut_end, 3)))

    if not valid_cuts:
        print(f"[dead_air_cutter] All pauses are within natural breath margins. 0 cuts made.")
        return input_video, 0

    # Build active speech segments to keep
    active_segments: List[Tuple[float, float]] = []
    curr_pos = 0.0

    for c_start, c_end in valid_cuts:
        if c_start - curr_pos >= 0.4:
            active_segments.append((curr_pos, c_start))
        curr_pos = max(curr_pos, c_end)

    if total_dur - curr_pos >= 0.4:
        active_segments.append((curr_pos, total_dur))

    if len(active_segments) <= 1:
        return input_video, 0

    # Extract segments and concatenate
    os.makedirs(os.path.dirname(os.path.abspath(output_video)), exist_ok=True)
    temp_dir = os.path.join(os.path.dirname(os.path.abspath(output_video)), "_temp_dead_air")
    os.makedirs(temp_dir, exist_ok=True)

    segment_files: List[str] = []
    try:
        for idx, (seg_s, seg_e) in enumerate(active_segments):
            seg_dur = seg_e - seg_s
            seg_path = os.path.join(temp_dir, f"seg_{idx:03d}.mp4")
            cmd_slice = [
                FFMPEG_BIN, "-y",
                "-ss", f"{seg_s:.3f}",
                "-t", f"{seg_dur:.3f}",
                "-i", input_video,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
                "-c:a", "aac", "-b:a", "192k",
                seg_path
            ]
            subprocess.run(cmd_slice, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            segment_files.append(seg_path)

        # Build concat list
        concat_list_file = os.path.join(temp_dir, "concat_list.txt")
        with open(concat_list_file, "w", encoding="utf-8") as f:
            for sf in segment_files:
                f.write(f"file '{sf.replace(os.sep, '/')}'\n")

        cmd_concat = [
            FFMPEG_BIN, "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", concat_list_file,
            "-c", "copy",
            output_video
        ]
        subprocess.run(cmd_concat, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        new_probe = probe_media(output_video)
        saved_sec = total_dur - new_probe.get("duration", total_dur)
        print(f"[dead_air_cutter] Surgically jump-cut {len(valid_cuts)} dead-air stretches ({saved_sec:.2f}s removed). New duration: {new_probe.get('duration'):.2f}s -> {output_video}")
        return output_video, len(valid_cuts)

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
