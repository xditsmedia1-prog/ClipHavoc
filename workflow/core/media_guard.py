"""
Hardware Encoder Probing and Frozen-Frame Detection Guard.

Features:
  1. probe_best_h264_encoder(): Probes h264_nvenc first with 0.2s synthetic encode,
     caches working encoder, and falls back to libx264.
  2. is_frozen_clip(video_path): Samples luma frame differences via FFmpeg
     tblend=all_mode=difference,signalstats,metadata=print.
     Returns True when luma difference < 0.4 across > 60% of sampled frames
     (rejects GTA pause menus, loading screens, and ad slates).
"""

import os
import re
import subprocess
from typing import List, Optional

from workflow.media_utils import FFMPEG_BIN

_CACHED_ENCODER: Optional[str] = None


def probe_best_h264_encoder(force_reprobe: bool = False) -> str:
    """
    Probe for available hardware accelerated H.264 encoder.
    Tests h264_nvenc with a 0.2s synthetic lavfi video stream.
    Falls back gracefully to libx264 if hardware encoding fails or is unavailable.
    Result is cached in-memory for zero overhead on subsequent calls.
    """
    global _CACHED_ENCODER

    if _CACHED_ENCODER is not None and not force_reprobe:
        return _CACHED_ENCODER

    # Test h264_nvenc via synthetic lavfi color generator
    test_cmd = [
        FFMPEG_BIN,
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=640x360:d=0.2",
        "-c:v",
        "h264_nvenc",
        "-f",
        "null",
        "-",
    ]

    try:
        proc = subprocess.run(
            test_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
        )
        if proc.returncode == 0:
            print("[media_guard] NVIDIA hardware encoder (h264_nvenc) verified and active.")
            _CACHED_ENCODER = "h264_nvenc"
            return _CACHED_ENCODER
    except Exception as exc:
        print(f"[media_guard] h264_nvenc probe check error ({exc}).")

    print("[media_guard] Falling back to CPU software encoder (libx264).")
    _CACHED_ENCODER = "libx264"
    return _CACHED_ENCODER


def get_encoder_video_args(encoder: Optional[str] = None) -> List[str]:
    """Return standard FFmpeg CLI arguments for the active encoder."""
    enc = encoder or probe_best_h264_encoder()
    if enc == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p"]


def is_frozen_clip(
    video_path: str,
    max_sample_sec: float = 20.0,
    sample_fps: float = 3.0,
    luma_diff_threshold: float = 0.40,
    frozen_ratio_threshold: float = 0.60,
) -> bool:
    """
    Sample inter-frame luma differences using FFmpeg tblend and signalstats.

    Returns True if mean luma diff < luma_diff_threshold across > frozen_ratio_threshold
    of sampled frames (indicating a paused game, loading screen, or frozen ad slate).
    """
    if not os.path.exists(video_path):
        return False

    cmd = [
        FFMPEG_BIN,
        "-v",
        "info",
        "-y",
        "-ss",
        "0.0",
        "-t",
        str(float(max_sample_sec)),
        "-i",
        video_path,
        "-vf",
        f"fps={sample_fps},tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YDIF",
        "-f",
        "null",
        "-",
    ]

    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )

        stderr_text = proc.stderr or ""
        # Match lavfi.signalstats.YDIF=<float>
        ydifs = [
            float(m.group(1))
            for m in re.finditer(r"lavfi\.signalstats\.YDIF=([\d\.]+)", stderr_text)
        ]

        if len(ydifs) <= 1:
            # Not enough frames to measure
            return False

        # First frame difference with itself is 0, so evaluate from frame 1 onward
        test_frames = ydifs[1:]
        frozen_frames = sum(1 for val in test_frames if val < luma_diff_threshold)
        total_tested = len(test_frames)
        ratio = frozen_frames / float(total_tested)

        is_frozen = ratio > frozen_ratio_threshold
        if is_frozen:
            print(
                f"[media_guard:frozen_check] Detected frozen clip ({video_path}): "
                f"{frozen_frames}/{total_tested} frames ({ratio:.1%}) below {luma_diff_threshold} YDIF."
            )
        return is_frozen

    except Exception as exc:
        print(f"[media_guard:frozen_check] Warning: probe failed ({exc}). Assuming clip is valid.")
        return False
