"""
Quality Control and Automated Verification Gate for Rendered Vertical Shorts.
- Probes media container and stream properties via ffprobe.
- Verifies:
  1. Exact 1080x1920 resolution.
  2. Video codec (H.264).
  3. Single stereo audio stream (48kHz AAC).
  4. Duration constraints.
  5. Lip-sync synchronization (A/V start PTS drift < 15ms).
  6. EBU R128 integrated loudness check (-14 LUFS target).
- Extracts 3 visual QC frames:
  - Frame 1: Hook badge & Header styling (t ≈ 1.2s)
  - Frame 2: Active kinetic subtitle pop (t ≈ 3.5s)
  - Frame 3: Peak reaction dynamic zoom (t = peak_sec)
"""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import json
import argparse
import subprocess
from typing import Dict, Any, Optional, Tuple

from workflow.media_utils import FFMPEG_BIN, FFPROBE_BIN, probe_media

# ---------------------------------------------------------------------------
# QC Checks
# ---------------------------------------------------------------------------

def check_ebu_r128_loudness(video_path: str) -> Optional[float]:
    """Measure integrated loudness in LUFS using FFmpeg ebur128 filter."""
    cmd = [
        FFMPEG_BIN, "-y",
        "-i", video_path,
        "-af", "ebur128=framelog=verbose",
        "-f", "null",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    _, stderr_text = proc.communicate()

    # Look for "Integrated loudness:\n    I:         -14.0 LUFS"
    for line in stderr_text.splitlines():
        if "I:" in line and "LUFS" in line:
            parts = line.strip().split()
            for idx, p in enumerate(parts):
                if p == "I:":
                    try:
                        return float(parts[idx + 1])
                    except (ValueError, IndexError):
                        pass
    return None

def extract_qc_frame(video_path: str, timestamp_sec: float, output_img_path: str) -> bool:
    """Extract a single high-quality frame at timestamp_sec."""
    os.makedirs(os.path.dirname(os.path.abspath(output_img_path)), exist_ok=True)
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-ss", f"{timestamp_sec:.2f}",
        "-i", video_path,
        "-vframes", "1",
        "-q:v", "2",
        output_img_path
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return res.returncode == 0 and os.path.isfile(output_img_path)

def verify_and_inspect_render(
    video_path: str,
    qc_dir: Optional[str] = None,
    hook_time: float = 1.2,
    sub_time: float = 3.5,
    peak_time: Optional[float] = None
) -> Dict[str, Any]:
    """Run full verification checks and extract QC inspection frames."""
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")

    qc_dir = qc_dir or os.path.join(_REPO_ROOT, "output", "qc")
    os.makedirs(qc_dir, exist_ok=True)
    base_name = os.path.splitext(os.path.basename(video_path))[0]

    # Auto-read metadata JSON if available
    meta_path = os.path.splitext(video_path)[0] + "_metadata.json"
    meta_info = {}
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta_info = json.load(f)
        except Exception:
            pass

    print(f"\n==================================================")
    print(f"  QC INSPECTION & VERIFICATION: {os.path.basename(video_path)}")
    print(f"==================================================")

    # 1. Run ffprobe
    probe = probe_media(video_path)
    width = probe["width"]
    height = probe["height"]
    duration = probe["duration"]
    fps = probe["fps"]
    v_codec = probe["video_codec"]
    a_codec = probe["audio_codec"]
    a_channels = probe["audio_channels"]
    sample_rate = probe["audio_sample_rate"]
    av_sync_offset = abs(probe["av_sync_offset_ms"])

    # 2. Loudness measurement
    lufs = check_ebu_r128_loudness(video_path)

    # 3. Validation Checklist
    checks = {
        "Resolution (1080x1920)": (width == 1080 and height == 1920, f"{width}x{height}"),
        "Video Codec (H.264)": (v_codec in ["h264", "avc1"], f"{v_codec}"),
        "FPS (>= 24 fps)": (fps is not None and fps >= 24.0, f"{fps:.2f} fps" if fps is not None else "N/A"),
        "Audio Codec (AAC)": (a_codec == "aac", f"{a_codec}"),
        "Audio Sample Rate (48kHz)": (sample_rate == 48000, f"{sample_rate} Hz"),
        "Audio Channels (Stereo)": (a_channels == 2, f"{a_channels} channels"),
        "A/V Stream Start Offset (< 15ms)": (av_sync_offset < 15.0, f"{av_sync_offset:.2f} ms"),
        "Duration (> 2.0s)": (duration >= 2.0, f"{duration:.2f} s"),
        "Integrated Loudness (-14 ± 2 LUFS)": (
            (lufs is not None and -16.5 <= lufs <= -12.5),
            f"{lufs:.1f} LUFS" if lufs is not None else "N/A"
        )
    }

    all_passed = True
    print("\n[VERIFICATION GATES]")
    for test_name, (passed, val_str) in checks.items():
        status_tag = "[PASS]" if passed else "[FAIL]"
        if not passed:
            all_passed = False
        print(f"  {status_tag:6s} | {test_name:<34s} : {val_str}")

    # 4. Extract QC inspection frames
    # Auto-detect active subtitle timestamp from .ass if available
    ass_candidates = [
        os.path.join(os.path.dirname(os.path.abspath(video_path)), "_temp", f"{base_name}.ass"),
        os.path.join(os.path.dirname(os.path.abspath(video_path)), f"{base_name}.ass")
    ]
    detected_sub_time = None
    for ac in ass_candidates:
        if os.path.isfile(ac):
            try:
                with open(ac, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("Dialogue:") and "Subtitle" in line:
                            parts = line.split(",")
                            if len(parts) >= 3:
                                # format 0:00:05.62
                                t_str = parts[1].strip()
                                t_parts = t_str.split(":")
                                if len(t_parts) == 3:
                                    s_val = float(t_parts[0]) * 3600 + float(t_parts[1]) * 60 + float(t_parts[2])
                                    detected_sub_time = round(s_val + 0.2, 2)
                                    break
            except Exception:
                pass
            if detected_sub_time:
                break

    if sub_time == 3.5 and detected_sub_time:
        active_sub_ts = detected_sub_time
    else:
        active_sub_ts = sub_time

    if peak_time is None:
        peak_time = min(duration * 0.65, duration - 1.0)
    hook_time = min(hook_time, duration - 0.5)
    post_hook_time = 4.5 if duration > 5.0 else duration - 0.2

    f1_path = os.path.join(qc_dir, f"{base_name}_qc_01_hook.jpg")
    f2_path = os.path.join(qc_dir, f"{base_name}_qc_02_post_hook.jpg")
    f3_path = os.path.join(qc_dir, f"{base_name}_qc_03_active_sub.jpg")
    f4_path = os.path.join(qc_dir, f"{base_name}_qc_04_peak_zoom.jpg")

    ext1 = extract_qc_frame(video_path, hook_time, f1_path)
    ext2 = extract_qc_frame(video_path, post_hook_time, f2_path)
    ext3 = extract_qc_frame(video_path, active_sub_ts, f3_path)
    ext4 = extract_qc_frame(video_path, peak_time, f4_path)

    print("\n[EXTRACTED QC FRAMES]")
    print(f"  Frame 1 (3s Hook Card Active)     : {f1_path if ext1 else 'FAILED'} (t={hook_time:.2f}s)")
    print(f"  Frame 2 (Post-Hook Clean Seam)    : {f2_path if ext2 else 'FAILED'} (t={post_hook_time:.2f}s)")
    print(f"  Frame 3 (Kinetic Subtitle Pop)    : {f3_path if ext3 else 'FAILED'} (t={active_sub_ts:.2f}s)")
    print(f"  Frame 4 (Peak Excitement Reaction): {f4_path if ext4 else 'FAILED'} (t={peak_time:.2f}s)")

    summary = {
        "video_path": video_path,
        "all_passed": all_passed,
        "checks": {k: {"passed": v[0], "value": v[1]} for k, v in checks.items()},
        "qc_frames": {
            "hook_frame": f1_path if ext1 else None,
            "post_hook_frame": f2_path if ext2 else None,
            "active_sub_frame": f3_path if ext3 else None,
            "peak_zoom_frame": f4_path if ext4 else None
        },
        "metadata": meta_info
    }

    qc_report_path = os.path.join(qc_dir, f"{base_name}_qc_report.json")
    with open(qc_report_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    status_str = "SUCCESS (All Gates Passed)" if all_passed else "ATTENTION NEEDED (Check Failed Gates)"
    print(f"\nQC Status: {status_str} -> Report: {qc_report_path}\n")

    return summary

# ---------------------------------------------------------------------------
# CLI Interface
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="QC & Visual Verification Gate for Rendered Vertical Shorts")
    parser.add_argument("--input", "-i", required=True, help="Path to rendered MP4 video")
    parser.add_argument("--qc-dir", "-o", default=os.path.join(_REPO_ROOT, "output", "qc"), help="Directory for QC inspection frames")
    parser.add_argument("--hook-time", type=float, default=1.2, help="Timestamp for hook frame (default: 1.2s)")
    parser.add_argument("--sub-time", type=float, default=3.5, help="Timestamp for active subtitle frame (default: 3.5s)")
    parser.add_argument("--peak-time", type=float, help="Timestamp for peak zoom frame (default: auto)")

    args = parser.parse_args()
    summary = verify_and_inspect_render(
        video_path=args.input,
        qc_dir=args.qc_dir,
        hook_time=args.hook_time,
        sub_time=args.sub_time,
        peak_time=args.peak_time
    )

    if not summary["all_passed"]:
        sys.exit(1)

if __name__ == "__main__":
    main()
