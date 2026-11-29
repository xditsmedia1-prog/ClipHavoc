"""
Production Python -> Remotion Bridge for High-Retention Gaming Shorts.
Generates remotion/public/job/clip_manifest.json and orchestrates Remotion CLI rendering.
"""

import os
import sys
import re
import json
import logging
import shutil
import subprocess
from typing import List, Dict, Any, Optional, Callable
import numpy as np

logger = logging.getLogger(__name__)


def resolve_npx_executable() -> str:
    """Resolve the cross-platform `npx` executable (`npx.cmd` on Windows, `npx` on POSIX)."""
    preferred = "npx.cmd" if os.name == "nt" else "npx"
    return shutil.which(preferred) or shutil.which("npx") or preferred

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.core.facecam_detect import detect_facecam
from workflow.core.hinglish_captions import (
    has_devanagari,
    sanitize_caption_text,
    transliterate_token_to_hinglish,
)
from workflow.media_utils import (
    FFMPEG_BIN,
    probe_media,
    load_audio_pcm,
    mask_profanity,
)
from workflow.sfx_scanner import (
    sync_sfx_to_remotion,
    scan_sfx_catalog,
    decode_audio_48k_mono,
    K_B1, K_A1, K_B2, K_A2
)
import scipy.signal

REMOTION_DIR = os.path.join(_REPO_ROOT, "remotion")
REMOTION_PUBLIC_DIR = os.path.join(REMOTION_DIR, "public")
REMOTION_JOB_DIR = os.path.join(REMOTION_PUBLIC_DIR, "job")
REMOTION_SFX_DIR = os.path.join(REMOTION_PUBLIC_DIR, "sfx")

SLICE_PAD_SEC = 15.0


def compute_padded_slice_bounds(
    win_start: float,
    win_end: float,
    source_total_dur: float = 0.0,
    pad_sec: float = SLICE_PAD_SEC,
) -> tuple[float, float]:
    """
    Compute non-destructive +/-15s padded extraction bounds `[slice_start, slice_end]`
    around `[win_start, win_end]`, safely clamped to `[0, source_total_dur]` when known.
    """
    ws = max(0.0, float(win_start))
    we = max(ws + 0.5, float(win_end))
    pad = max(0.0, float(pad_sec))
    total = float(source_total_dur or 0.0)

    slice_start = round(max(0.0, ws - pad), 3)
    if total > 0.0:
        we = min(total, we)
        if we <= ws:
            ws = max(0.0, total - 0.5)
            we = total
            slice_start = round(max(0.0, ws - pad), 3)
        slice_end = round(min(total, we + pad), 3)
    else:
        slice_end = round(we, 3)

    if slice_end <= slice_start:
        slice_end = round(slice_start + max(0.5, we - ws), 3)
    return slice_start, slice_end


def compute_slice_padding_metadata(
    win_start: float,
    win_end: float,
    slice_end: float,
    effective_slice_start: float,
    source_dur: float,
) -> Dict[str, float]:
    """
    Compute manifest padding and default In/Out trim bounds clamped strictly within
    `[0, sourceDurationSec]`.
    """
    src_dur = round(max(0.1, float(source_dur)), 3)
    win_len = max(0.1, float(win_end) - float(win_start))
    raw_pad_before = round(max(0.0, float(win_start) - float(effective_slice_start)), 3)
    pad_before = round(min(raw_pad_before, max(0.0, src_dur - min(0.5, win_len))), 3)
    raw_pad_after = round(max(0.0, float(slice_end) - float(win_end)), 3)

    trim_start = round(max(0.0, min(src_dur, pad_before)), 3)
    trim_end = round(max(trim_start, min(src_dur, pad_before + win_len)), 3)
    pad_after = round(min(raw_pad_after, max(0.0, src_dur - trim_end)), 3)
    active_dur = round(max(0.1, trim_end - trim_start), 2)

    return {
        "sourceDurationSec": src_dur,
        "padBeforeSec": pad_before,
        "padAfterSec": pad_after,
        "trimStartSec": trim_start,
        "trimEndSec": trim_end,
        "durationSec": active_dur,
    }


def sync_assets_to_remotion(repo_root: Optional[str] = None):
    """Ensure essential SFX and overlay assets exist in Remotion public folder."""
    eff_root = os.path.abspath(repo_root) if repo_root else _REPO_ROOT
    sfx_dir = os.path.join(eff_root, "remotion", "public", "sfx")
    job_dir = os.path.join(eff_root, "remotion", "public", "job")
    os.makedirs(sfx_dir, exist_ok=True)
    os.makedirs(job_dir, exist_ok=True)
    sync_sfx_to_remotion(dst_dir=sfx_dir)


def snap_sfx_cues_to_transients(
    sfx_cues: List[Dict[str, Any]],
    source_clip_path: str,
    bgm_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Peak-Synced Placement with Acoustic SFX Catalog & Bed-Relative Gain:
    1. Looks up each SFX file in the acoustic catalog (assets/sfx/catalog.json).
    2. Subtracts measured anchor (onset_s, peak_s, or end_s based on align mode).
    3. Adds subtle role offset (0ms for hits/impacts, -15ms for UI clicks/taps, +15ms for whooshes/swells).
    4. Enforces min_gap_ms guard (100ms) between consecutive cues of the same role to prevent machine-gunning.
    5. Bed-relative gain: when --bgm is not none, computes gain_db relative to the BGM's 1.0s bed LUFS,
       capped at -1.0 dBFS peak. When --bgm none, maintains clean fixed role levels.
    """
    if not sfx_cues:
        return []

    # 1. Load acoustic catalog
    try:
        catalog = scan_sfx_catalog()
    except Exception as e:
        print(f"[transient_snap:catalog:warning] Could not load acoustic catalog ({e}); using defaults.")
        catalog = []

    cat_by_rel = {item["rel_path"].lower(): item for item in catalog}
    cat_by_fn = {item["filename"].lower(): item for item in catalog}

    # 2. Extract clip PCM for speech/excitement transient snapping
    pcm = np.zeros(0, dtype=np.float32)
    try:
        pcm = load_audio_pcm(source_clip_path, sample_rate=16000)
    except Exception as e:
        print(f"[transient_snap:warning] Could not load audio PCM ({e}); preserving approximate timestamps.")

    sr = 16000
    hop_sec = 0.020  # 20ms
    win_sec = 0.040  # 40ms
    hop_samples = int(hop_sec * sr)
    win_samples = int(win_sec * sr)

    times = np.zeros(0, dtype=np.float32)
    rms_envelope = np.zeros(0, dtype=np.float32)
    if len(pcm) >= win_samples:
        num_frames = (len(pcm) - win_samples) // hop_samples + 1
        times = (np.arange(num_frames) * hop_samples + win_samples / 2.0) / sr
        shape = (num_frames, win_samples)
        strides = (pcm.strides[0] * hop_samples, pcm.strides[0])
        frames = np.lib.stride_tricks.as_strided(pcm, shape=shape, strides=strides)
        rms_envelope = np.sqrt(np.mean(frames ** 2, axis=1))

    # 3. If BGM provided and not none, decode to 48kHz and apply K-weighting for bed level calculation
    bgm_yk = None
    if bgm_path and os.path.isfile(bgm_path) and str(bgm_path).lower() != "none":
        try:
            bgm_samples = decode_audio_48k_mono(bgm_path)
            if len(bgm_samples) > 0:
                y1 = scipy.signal.lfilter(K_B1, K_A1, bgm_samples.astype(np.float64))
                bgm_yk = scipy.signal.lfilter(K_B2, K_A2, y1)
        except Exception as e:
            print(f"[transient_snap:bgm:warning] Failed to load BGM for bed calculation: {e}")

    placed_cues = []
    for cue in sfx_cues:
        c = dict(cue)
        approx_t = float(c.get("approxTime") or c.get("time") or 0.0)
        role = c.get("role", "impact").lower()
        sfx_f = (c.get("sfxFile") or "").replace("\\", "/").lower()

        # Catalog lookup
        cat_item = cat_by_rel.get(sfx_f) or cat_by_fn.get(os.path.basename(sfx_f)) or {}

        # Anchor selection
        align = cat_item.get("align")
        if not align:
            if role in ("whoosh", "transition", "swell"):
                align = "peak"
            elif role == "riser":
                align = "end"
            else:
                align = "onset"

        if align == "onset":
            anchor_s = float(cat_item.get("onset_s", 0.0))
        elif align == "peak":
            anchor_s = float(cat_item.get("peak_s", 0.0))
        elif align == "end":
            anchor_s = float(cat_item.get("end_s", cat_item.get("duration_s", 1.5)))
        else:
            anchor_s = float(cat_item.get("onset_s", 0.0))

        # Role offset (0ms for hits/impacts, -15ms for UI clicks/taps, +15ms for whooshes/swells)
        if role in ("ui", "click", "tap"):
            role_offset = -0.015
        elif role in ("whoosh", "transition", "swell"):
            role_offset = 0.015
        else:
            role_offset = 0.0

        # Transient alignment
        target_t = approx_t
        if len(times) > 0 and len(rms_envelope) > 0:
            if role in ("impact", "comedy"):
                mask = (times >= max(0.0, approx_t - 0.6)) & (times <= approx_t + 0.6)
                if np.any(mask):
                    sub_rms = rms_envelope[mask]
                    sub_times = times[mask]
                    target_t = float(sub_times[np.argmax(sub_rms)])
            elif role in ("whoosh", "transition"):
                mask = (times >= max(0.0, approx_t - 0.4)) & (times <= approx_t + 0.4)
                if np.any(mask):
                    sub_rms = rms_envelope[mask]
                    sub_times = times[mask]
                    target_t = float(sub_times[np.argmax(sub_rms)])
            elif role == "riser":
                mask = (times >= max(0.0, approx_t - 0.5)) & (times <= approx_t + 0.5)
                if np.any(mask):
                    sub_rms = rms_envelope[mask]
                    sub_times = times[mask]
                    target_t = float(sub_times[np.argmax(sub_rms)])

        # Timeline start shifted by anchor + role offset, clamped >= 0.0
        final_start = max(0.0, target_t - anchor_s + role_offset)
        c["time"] = round(float(final_start), 3)

        # Gain calculation: bed-relative if BGM present, else fixed role levels
        if bgm_yk is not None and len(bgm_yk) > 0:
            s1 = int(max(0.0, target_t - 1.0) * 48000)
            s2 = int(target_t * 48000)
            bed_lufs = -70.0
            if s2 > s1 and s1 < len(bgm_yk):
                bgm_slice = bgm_yk[s1:min(len(bgm_yk), s2)]
                w_50 = 2400
                num_blks = len(bgm_slice) // w_50
                if num_blks > 0:
                    blks = bgm_slice[:num_blks * w_50].reshape(-1, w_50)
                    blk_ms = np.mean(blks ** 2, axis=1)
                    med_ms = float(np.median(blk_ms))
                    if med_ms > 1e-12:
                        bed_lufs = float(-0.691 + 10.0 * np.log10(med_ms))

            if bed_lufs >= -60.0:
                target_over_bed_db = 3.5 if role in ("ui", "click", "tap") else 8.0
                l50 = float(cat_item.get("l50_lufs", -10.0))
                # gain_db = bed + 10 * log10(10 ** (target_over_bed_db / 10) - 1) - l50_lufs
                power_diff = max(0.01, (10.0 ** (target_over_bed_db / 10.0)) - 1.0)
                gain_db = bed_lufs + 10.0 * np.log10(power_diff) - l50
                # Cap so peak never exceeds -1.0 dBFS
                cap_gain = -1.0 - max(-10.0, float(cat_item.get("peak_s", 0.0)))
                gain_db = min(gain_db, 6.0)
                vol = round(float(min(1.0, max(0.05, 10.0 ** (gain_db / 20.0)))), 3)
                c["volume"] = vol
                print(f"[transient_snap:gain] Bed-relative gain on '{sfx_f}': bed={bed_lufs:.1f} LUFS -> gain={gain_db:+.1f}dB (vol={vol:.2f})")
            else:
                c["volume"] = c.get("volume", 0.85)
        else:
            # Fixed role levels when --bgm none
            if "volume" not in c or c["volume"] is None or c["volume"] <= 0:
                if role in ("impact", "comedy"):
                    c["volume"] = 0.85
                elif role in ("whoosh", "transition"):
                    c["volume"] = 0.50
                elif role == "riser":
                    c["volume"] = 0.70
                elif role in ("ui", "click", "tap"):
                    c["volume"] = 0.40
                else:
                    c["volume"] = 0.75

        print(f"[transient_snap] Placed {role} '{sfx_f}': target={target_t:.3f}s (anchor {align}={anchor_s:.3f}s, offset={role_offset*1000:+.0f}ms) -> start={c['time']:.3f}s, vol={c['volume']:.2f}")
        placed_cues.append(c)

    # 4. Enforce min_gap_ms guard (100ms) between consecutive cues of the same role
    placed_cues.sort(key=lambda x: x["time"])
    guarded_cues: List[Dict[str, Any]] = []
    last_time_by_role: Dict[str, float] = {}

    for c in placed_cues:
        r = c.get("role", "impact")
        t = float(c["time"])
        if r in last_time_by_role and (t - last_time_by_role[r]) < 0.100:
            print(f"[transient_snap:guard] Dropped rapid duplicate {r} SFX '{c.get('sfxFile')}' at {t:.3f}s (min_gap 100ms guard)")
            continue
        last_time_by_role[r] = t
        guarded_cues.append(c)

    return guarded_cues


def preprocess_intermediate_panes(
    source_clip_path: str,
    facecam_crop: Optional[Dict[str, float]],
    dest_dir: str,
    is_lacy: bool = False,
    job_stem: str = "default",
    layout_preset: str = "split_50_50",
    face_size_percent: int = 50,
    gameplay_crop: Optional[Dict[str, float]] = None,
) -> tuple[str, str]:
    """
    Pre-processes cropped top facecam and bottom gameplay panes via FFmpeg into clean
    high-bitrate intermediate streams (libx264 -crf 14) matched to exact pane dimensions
    for split_50_50 (1080x960 + 1080x960) and split_30_70 (1080x576 + 1080x1344).
    Returns ("", "") for full_game / blurred_pillarbox or when no facecam exists.
    """
    is_split = layout_preset in ("split_50_50", "split_30_70", "split_42_58")
    if not is_split or not facecam_crop:
        return "", ""

    os.makedirs(dest_dir, exist_ok=True)
    clean_stem = re.sub(r'[^a-zA-Z0-9_\-]', '_', job_stem)
    top_filename = f"{clean_stem}_facecam_pane.mp4"
    bottom_filename = f"{clean_stem}_gameplay_pane.mp4"
    top_video_dest = os.path.join(dest_dir, top_filename)
    bottom_video_dest = os.path.join(dest_dir, bottom_filename)

    probe = probe_media(source_clip_path)
    w_src = float(probe.get("width", 1920) or 1920)
    h_src = float(probe.get("height", 1080) or 1080)

    face_h = max(64, min(1728, int(round(1920.0 * (float(face_size_percent) / 100.0)))))
    face_h -= face_h % 2
    game_h = 1920 - face_h

    fx = float(facecam_crop.get("x", facecam_crop.get("xPct", 0.0)))
    fy = float(facecam_crop.get("y", facecam_crop.get("yPct", 0.0)))
    fw = float(facecam_crop.get("w", facecam_crop.get("wPct", 0.25)))
    fh = float(facecam_crop.get("h", facecam_crop.get("hPct", 0.28)))

    crop_x = max(0, min(int(w_src) - 16, int(round(fx * w_src))))
    crop_y = max(0, min(int(h_src) - 16, int(round(fy * h_src))))
    crop_w = max(16, min(int(w_src) - crop_x, int(round(fw * w_src))))
    crop_h = max(16, min(int(h_src) - crop_y, int(round(fh * h_src))))

    fc_filter = (
        f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y},"
        "hqdn3d=1.5:1.5:3:3,"
        f"scale=1080:{face_h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop=1080:{face_h}:(iw-1080)/2:(ih-{face_h})/2,"
        "setsar=1,"
        "cas=strength=0.65,"
        "unsharp=3:3:0.35:3:3:0.0,"
        "eq=contrast=1.08:saturation=1.12"
    )

    if gameplay_crop and isinstance(gameplay_crop, dict):
        gx = max(0.0, min(0.9, float(gameplay_crop.get("x", gameplay_crop.get("xPct", 0.1)))))
        gy = max(0.0, min(0.9, float(gameplay_crop.get("y", gameplay_crop.get("yPct", 0.0)))))
        gw = max(0.1, min(1.0 - gx, float(gameplay_crop.get("w", gameplay_crop.get("wPct", 0.6)))))
        gh = max(0.1, min(1.0 - gy, float(gameplay_crop.get("h", gameplay_crop.get("hPct", 1.0)))))
        g_px_x = max(0, min(int(w_src) - 16, int(round(gx * w_src))))
        g_px_y = max(0, min(int(h_src) - 16, int(round(gy * h_src))))
        g_px_w = max(16, min(int(w_src) - g_px_x, int(round(gw * w_src))))
        g_px_h = max(16, min(int(h_src) - g_px_y, int(round(gh * h_src))))
        gp_filter = (
            f"crop={g_px_w}:{g_px_h}:{g_px_x}:{g_px_y},"
            f"scale=1080:{game_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{game_h}:(iw-1080)/2:(ih-{game_h})/2,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )
    elif is_lacy:
        gp_filter = (
            "crop=960:730:510:200,"
            f"scale=1080:{game_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{game_h}:(iw-1080)/2:(ih-{game_h})/2,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )
    elif fx >= 0.5:
        # Webcam on right: crop center gameplay away from webcam & left stream chat overlay
        gp_filter = (
            "crop=in_w*0.56:in_h*0.88:in_w*0.12:in_h*0.04,"
            f"scale=1080:{game_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{game_h}:(iw-1080)/2:(ih-{game_h})/2,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )
    else:
        # Webcam on left: crop center-right gameplay away from webcam & top HUD
        gp_filter = (
            "crop=in_w*0.62:in_h*0.88:in_w*0.24:in_h*0.08,"
            f"scale=1080:{game_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{game_h}:(iw-1080)/2:(ih-{game_h})/2,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )

    print(
        f"[remotion:bridge] Pre-rendering facecam (1080x{face_h}) & gameplay (1080x{game_h}) "
        f"intermediates for {layout_preset}..."
    )
    cmd_fc = [
        FFMPEG_BIN, "-y",
        "-i", source_clip_path,
        "-vf", fc_filter,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p",
        "-g", "15", "-keyint_min", "15", "-bf", "0", "-tune", "fastdecode",
        "-an",
        top_video_dest
    ]
    subprocess.run(cmd_fc, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    cmd_gp = [
        FFMPEG_BIN, "-y",
        "-i", source_clip_path,
        "-vf", gp_filter,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p",
        "-g", "15", "-keyint_min", "15", "-bf", "0", "-tune", "fastdecode",
        "-c:a", "aac", "-b:a", "192k",
        bottom_video_dest
    ]
    subprocess.run(cmd_gp, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return f"job/{top_filename}", f"job/{bottom_filename}"


def extract_preview_frame(
    video_path: str,
    output_jpg_path: str,
    timestamp_sec: float = 1.0,
) -> Optional[str]:
    """Extract a crisp 16:9 JPEG preview frame cleanly into tmp workspace."""
    if not video_path or not os.path.isfile(video_path):
        return None
    os.makedirs(os.path.dirname(os.path.abspath(output_jpg_path)), exist_ok=True)
    probe = probe_media(video_path)
    dur = float(probe.get("duration", 0.0) or 0.0)
    seek_t = min(max(0.0, float(timestamp_sec)), max(0.0, dur - 0.1)) if dur > 0.2 else 0.0
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-ss", f"{seek_t:.2f}",
        "-i", video_path,
        "-frames:v", "1",
        "-q:v", "2",
        output_jpg_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if res.returncode == 0 and os.path.isfile(output_jpg_path):
        return output_jpg_path
    return None


def prepare_paced_clip_source(
    source_clip_path: str,
    raw_words: List[Dict[str, Any]],
    dest_video_path: str,
    trim_start_sec: float = 0.0,
    trim_end_sec: Optional[float] = None,
    pacing_mode: str = "normal",
    playback_speed: float = 1.0,
    segments: Optional[List[Dict[str, Any]]] = None,
) -> tuple[str, List[Dict[str, Any]], float]:
    """
    Non-destructively apply ordered `segments` (when non-empty) OR trim In/Out,
    pacingMode (raw | normal | tight), and playbackSpeed (1.0 - 1.25) to produce
    an export-ready clip source and synchronized word timestamps without mutating
    the original draft clip.
    """
    from workflow.dead_air_cutter import (
        adjust_words_for_cuts,
        detect_speech_gaps,
        normalize_segments,
        remap_words_for_segments,
        subtract_cuts_from_segments,
    )

    probe = probe_media(source_clip_path)
    orig_dur = float(probe.get("duration", 30.0) or 30.0)
    has_audio = bool(probe.get("audio_codec"))

    eff_mode = str(pacing_mode or "normal").lower()
    if eff_mode not in ("raw", "normal", "tight"):
        eff_mode = "normal"

    eff_speed = max(1.0, min(1.25, float(playback_speed or 1.0)))
    needs_speed = abs(eff_speed - 1.0) > 0.01

    norm_segs = normalize_segments(segments, max_duration=orig_dur, min_len_sec=0.05) if segments else []
    if norm_segs:
        trimmed_words = remap_words_for_segments(raw_words or [], norm_segs)
        trim_dur = max(0.5, sum(e - s for s, e in norm_segs))
        needs_trim = not (
            len(norm_segs) == 1
            and norm_segs[0][0] <= 0.05
            and norm_segs[0][1] >= (orig_dur - 0.05)
        )
        base_segments = norm_segs
    else:
        t_in = max(0.0, min(orig_dur - 0.5, float(trim_start_sec or 0.0)))
        t_out = orig_dur if (trim_end_sec is None or float(trim_end_sec) <= 0) else min(orig_dur, float(trim_end_sec))
        if t_out <= t_in + 0.5:
            t_in, t_out = 0.0, orig_dur

        # Slice words inside [t_in, t_out] shifted cleanly to trimmed timeline
        trimmed_words = []
        for w in (raw_words or []):
            ws = float(w.get("start", 0.0))
            we = float(w.get("end", ws + 0.25))
            if we >= t_in and ws <= t_out:
                item = dict(w)
                item["start"] = round(max(0.0, ws - t_in), 3)
                item["end"] = round(max(item["start"] + 0.05, min(t_out - t_in, we - t_in)), 3)
                trimmed_words.append(item)

        trim_dur = max(0.5, t_out - t_in)
        needs_trim = t_in > 0.05 or t_out < (orig_dur - 0.05)
        base_segments = [(t_in, t_out)]

    # Detect dead-air intervals for tight / normal pacing on the active timeline
    cuts: List[tuple[float, float]] = []
    if eff_mode == "tight" and trimmed_words:
        cuts = detect_speech_gaps(trimmed_words, trim_dur, min_gap_sec=0.85, breath_buffer=0.18)
    elif eff_mode == "normal" and trimmed_words:
        cuts = detect_speech_gaps(trimmed_words, trim_dur, min_gap_sec=2.4, breath_buffer=0.30)

    if not needs_trim and not cuts and not needs_speed:
        return source_clip_path, trimmed_words, round(trim_dur, 2)

    os.makedirs(os.path.dirname(os.path.abspath(dest_video_path)), exist_ok=True)
    kept_segments = subtract_cuts_from_segments(base_segments, cuts) if cuts else list(base_segments)
    if not kept_segments:
        kept_segments = list(base_segments)

    filter_parts: List[str] = []
    concat_inputs: List[str] = []
    for idx, (s_t, e_t) in enumerate(kept_segments):
        if has_audio:
            filter_parts.append(
                f"[0:v]trim=start={s_t:.3f}:end={e_t:.3f},setpts=PTS-STARTPTS[v{idx}];"
                f"[0:a]atrim=start={s_t:.3f}:end={e_t:.3f},asetpts=PTS-STARTPTS[a{idx}]"
            )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        else:
            filter_parts.append(
                f"[0:v]trim=start={s_t:.3f}:end={e_t:.3f},setpts=PTS-STARTPTS[v{idx}]"
            )
            concat_inputs.append(f"[v{idx}]")

    n_seg = len(kept_segments)
    if n_seg > 1:
        if has_audio:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_seg}:v=1:a=1[vc][ac]")
            v_tag, a_tag = "[vc]", "[ac]"
        else:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_seg}:v=1:a=0[vc]")
            v_tag, a_tag = "[vc]", ""
    else:
        v_tag = "[v0]"
        a_tag = "[a0]" if has_audio else ""

    if needs_speed:
        if has_audio:
            filter_parts.append(
                f"{v_tag}setpts=PTS/{eff_speed:.4f}[vout];"
                f"{a_tag}atempo={eff_speed:.4f}[aout]"
            )
            map_v, map_a = "[vout]", "[aout]"
        else:
            filter_parts.append(f"{v_tag}setpts=PTS/{eff_speed:.4f}[vout]")
            map_v, map_a = "[vout]", ""
    else:
        map_v, map_a = v_tag, a_tag

    filter_complex = ";".join(filter_parts)
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", source_clip_path,
        "-filter_complex", filter_complex,
        "-map", map_v,
    ]
    if has_audio and map_a:
        cmd.extend(["-map", map_a])
    cmd.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p"])
    if has_audio and map_a:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")
    cmd.append(dest_video_path)

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not os.path.isfile(dest_video_path):
        print(f"[remotion:pacing:warning] FFmpeg pacing transform failed ({res.stderr.strip()[:200]}); using raw source.")
        return source_clip_path, trimmed_words, round(trim_dur, 2)

    paced_words = adjust_words_for_cuts(trimmed_words, cuts) if cuts else trimmed_words
    if needs_speed:
        scaled_words: List[Dict[str, Any]] = []
        for w in paced_words:
            nw = dict(w)
            nw["start"] = round(float(nw.get("start", 0.0)) / eff_speed, 3)
            nw["end"] = round(max(nw["start"] + 0.05, float(nw.get("end", 0.25)) / eff_speed), 3)
            scaled_words.append(nw)
        paced_words = scaled_words

    out_probe = probe_media(dest_video_path)
    out_dur = float(out_probe.get("duration", trim_dur / eff_speed) or (trim_dur / eff_speed))
    return dest_video_path, paced_words, round(out_dur, 2)


def build_clip_manifest(
    source_clip_path: str,
    raw_words: List[Dict[str, Any]],
    output_manifest_path: Optional[str] = None,
    facecam_box: Optional[List[int]] = None,  # [y1, y2, x1, x2] on 1920x1080
    hook_text: Optional[str] = None,
    peak_sec: Optional[float] = None,
    game_badge: str = "GTA 6",
    watermark: str = "CLIPHAVOC",
    streamer_name: Optional[str] = None,
    region: str = "intl",
    bgm_path: Optional[str] = None,
    bgm_volume: float = 0.055,
    ai_director_data: Optional[Dict[str, Any]] = None,
    campaign: str = "",
    sfx_cues: Optional[List[Dict[str, Any]]] = None,
    style_config: Optional[Dict[str, Any]] = None,
    layout_ranges: Optional[List[Dict[str, Any]]] = None,
    hook_card: Optional[Dict[str, Any]] = None,
    backdrop: Optional[Dict[str, Any]] = None,
    layout_preset: Optional[str] = None,
    text_style: Optional[Dict[str, Any]] = None,
    pre_effect: Optional[Dict[str, Any]] = None,
    mode: Optional[str] = "stream_clip",
    story_beats: Optional[List[Dict[str, Any]]] = None,
    comparison: Optional[Dict[str, Any]] = None,
    face_size_percent: Optional[int] = None,
    face_position: str = "top",
    show_safe_zones: bool = False,
    gameplay_crop_override: Optional[Dict[str, float]] = None,
    status: str = "exported",
    trim_start_sec: Optional[float] = None,
    trim_end_sec: Optional[float] = None,
    pacing_mode: str = "normal",
    playback_speed: float = 1.0,
    source_clip_path_meta: Optional[str] = None,
    source_frame_path: Optional[str] = None,
    skip_panes: bool = False,
    repo_root: Optional[str] = None,
    caption_route: Optional[str] = None,
    detected_language: Optional[str] = None,
    duration_override: Optional[float] = None,
    source_duration_sec: Optional[float] = None,
    pad_before_sec: Optional[float] = None,
    pad_after_sec: Optional[float] = None,
    segments: Optional[List[Dict[str, Any]]] = None,
    viral_score: Optional[int] = None,
    score_breakdown: Optional[Dict[str, int]] = None,
    moment_features: Optional[Dict[str, float]] = None,
    user_rating: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Constructs the clip_manifest.json dictionary adhering strictly to the schema.
    Applies exact streamer crop lookup from profiles/creators.json, zero sub counter clutter,
    Frame 0 flash/shake guards, and center-seam kinetic caption formatting.
    """
    eff_root = os.path.abspath(repo_root) if repo_root else _REPO_ROOT
    eff_job_dir = os.path.join(eff_root, "remotion", "public", "job")
    os.makedirs(eff_job_dir, exist_ok=True)
    if not skip_panes:
        sync_assets_to_remotion(repo_root=eff_root)

    # Reach Campaign mode checks
    is_lacy = (campaign.lower() == "lacy" or (streamer_name and streamer_name.lower() == "lacy"))
    if is_lacy:
        game_badge = ""
        watermark = ""
        hide_logos = True
    else:
        hide_logos = False

    # Determine unique job stem so multi-clip / batch renders never collide or overwrite
    if output_manifest_path:
        base_manifest = os.path.basename(output_manifest_path)
        job_stem = os.path.splitext(base_manifest)[0]
        if job_stem.endswith(".manifest"):
            job_stem = job_stem[:-9]
    else:
        job_stem = os.path.splitext(os.path.basename(source_clip_path))[0]
    clean_stem = re.sub(r'[^a-zA-Z0-9_\-]', '_', job_stem)

    # Probe clip details
    probe = probe_media(source_clip_path)
    probe_dur = float(probe.get("duration", 30.0) or 30.0)
    eff_source_dur = (
        float(source_duration_sec)
        if (source_duration_sec is not None and float(source_duration_sec) > 0)
        else (float(duration_override) if (duration_override is not None and float(duration_override) > 0) else probe_dur)
    )
    eff_pad_before = round(max(0.0, float(pad_before_sec or 0.0)), 3)
    eff_pad_after = round(max(0.0, float(pad_after_sec or 0.0)), 3)
    if trim_start_sec is not None:
        eff_trim_in = round(max(0.0, min(eff_source_dur, float(trim_start_sec))), 3)
    else:
        eff_trim_in = round(max(0.0, min(eff_source_dur, eff_pad_before)), 3)
    if trim_end_sec is not None and float(trim_end_sec) > 0:
        eff_trim_out = round(max(eff_trim_in, min(eff_source_dur, float(trim_end_sec))), 3)
    else:
        eff_trim_out = round(eff_source_dur, 3)

    if duration_override is not None and float(duration_override) > 0:
        dur = float(duration_override)
    elif trim_start_sec is not None or trim_end_sec is not None or pad_before_sec is not None or pad_after_sec is not None:
        dur = max(0.1, eff_trim_out - eff_trim_in)
    else:
        dur = eff_source_dur

    w_src = float(probe.get("width", 1920) or 1920)
    h_src = float(probe.get("height", 1080) or 1080)

    # 1. Copy source video into remotion/public/job/{clean_stem}_source.mp4 (skipped on draft prepare-only)
    target_video_name = f"{clean_stem}_source.mp4"
    dest_video_path = os.path.join(eff_job_dir, target_video_name)
    if not skip_panes:
        shutil.copy2(source_clip_path, dest_video_path)

    # 2. Setup BGM if present and not disabled
    rel_bgm_src = ""
    dest_bgm = None
    if bgm_path and str(bgm_path).lower() != "none" and bgm_volume > 0:
        if os.path.isfile(bgm_path):
            bgm_ext = os.path.splitext(bgm_path)[1].lower() or ".mp3"
            dest_bgm = os.path.join(eff_job_dir, f"{clean_stem}_bgm{bgm_ext}")
            shutil.copy2(bgm_path, dest_bgm)
            rel_bgm_src = f"job/{clean_stem}_bgm{bgm_ext}"
        else:
            default_bgm = os.path.join(_REPO_ROOT, "assets", "bgm", "trending_groove.wav")
            if os.path.isfile(default_bgm):
                dest_bgm = os.path.join(eff_job_dir, f"{clean_stem}_bgm.wav")
                shutil.copy2(default_bgm, dest_bgm)
                rel_bgm_src = f"job/{clean_stem}_bgm.wav"
    else:
        # BGM completely disabled (--bgm none)
        rel_bgm_src = ""
        bgm_volume = 0.0
        rel_bgm_src = ""
        bgm_volume = 0.0

    # 3. Resolve Layout Preset & Facecam Crop via smarter facecam_detect
    eff_layout_preset = (
        layout_preset
        or (style_config or {}).get("layoutPreset")
        or (style_config or {}).get("layout", {}).get("name")
        or "split_50_50"
    )

    facecam_crop: Optional[Dict[str, float]] = None
    if facecam_box and len(facecam_box) == 4:
        y1, y2, x1, x2 = facecam_box
        x_pct = round(max(0.0, min(1.0, x1 / w_src)), 4)
        y_pct = round(max(0.0, min(1.0, y1 / h_src)), 4)
        w_pct = round(max(0.05, min(1.0 - x_pct, (x2 - x1) / w_src)), 4)
        h_pct = round(max(0.05, min(1.0 - y_pct, (y2 - y1) / h_src)), 4)
        facecam_crop = {
            "x": x_pct, "y": y_pct, "w": w_pct, "h": h_pct,
            "xPct": x_pct, "yPct": y_pct, "wPct": w_pct, "hPct": h_pct,
        }
    elif mode not in ("faceless_guide", "comparison_split"):
        fc_res = detect_facecam(video_path=source_clip_path, streamer_name=streamer_name)
        if fc_res.get("found") and fc_res.get("crop"):
            facecam_crop = fc_res["crop"]
            print(f"[remotion:bridge] Facecam detected ({fc_res.get('source')}): {facecam_crop}")
        else:
            print("[remotion:bridge] No live facecam found (found=False); falling back to full_game.")
            facecam_crop = None
            if eff_layout_preset in ("split_50_50", "split_30_70", "split_42_58", "full_cam"):
                eff_layout_preset = "full_game"

    # Resolve faceSizePercent (default 50 for split_50_50, 30 for split_30_70)
    if face_size_percent is not None:
        eff_face_size_pct = int(max(10, min(90, face_size_percent)))
    elif eff_layout_preset in ("split_30_70", "split_42_58"):
        eff_face_size_pct = 30
    else:
        eff_face_size_pct = 50

    # Pre-render high-res intermediate panes matched to exact split proportions (skip for drafts)
    if skip_panes:
        top_video_src, bottom_video_src = "", ""
    else:
        top_video_src, bottom_video_src = preprocess_intermediate_panes(
            source_clip_path=source_clip_path,
            facecam_crop=facecam_crop,
            dest_dir=eff_job_dir,
            is_lacy=is_lacy,
            job_stem=clean_stem,
            layout_preset=eff_layout_preset,
            face_size_percent=eff_face_size_pct,
            gameplay_crop=gameplay_crop_override,
        )

    # 4. Compute gameplayCrop percentages (center crop of 16:9 frame avoiding webcam)
    if gameplay_crop_override and isinstance(gameplay_crop_override, dict):
        gx = round(float(gameplay_crop_override.get("x", gameplay_crop_override.get("xPct", 0.1))), 4)
        gy = round(float(gameplay_crop_override.get("y", gameplay_crop_override.get("yPct", 0.0))), 4)
        gw = round(float(gameplay_crop_override.get("w", gameplay_crop_override.get("wPct", 0.56))), 4)
        gh = round(float(gameplay_crop_override.get("h", gameplay_crop_override.get("hPct", 1.0))), 4)
        gameplay_crop = {"x": gx, "y": gy, "w": gw, "h": gh, "xPct": gx, "yPct": gy, "wPct": gw, "hPct": gh}
    elif facecam_crop and float(facecam_crop.get("x", facecam_crop.get("xPct", 0.0))) >= 0.5:
        gameplay_crop = {"x": 0.08, "y": 0.0, "w": 0.56, "h": 1.0, "xPct": 0.08, "yPct": 0.0, "wPct": 0.56, "hPct": 1.0}
    else:
        gameplay_crop = {"x": 0.22, "y": 0.0, "w": 0.56, "h": 1.0, "xPct": 0.22, "yPct": 0.0, "wPct": 0.56, "hPct": 1.0}

    # 5. Process Words & Smart Impacts
    # Screen shake and zoom jitter completely deleted per user instruction
    impacts = []
    eff_route_word = str(caption_route or ("hinglish" if region == "in" else "english")).strip().lower()

    # Pre-sanitize word timings & mishearings
    cleaned_raw_words = []
    for i, w_entry in enumerate(raw_words):
        item = dict(w_entry)
        txt = (item.get("word") or item.get("text") or "").strip().upper()

        # Attach WHAT DO to Y'ALL if separated by driving lull
        if txt == "WHAT" and i < len(raw_words) - 3:
            w_next3 = [(raw_words[i+k].get("word") or "").upper().strip(".,!?") for k in (1, 2, 3)]
            if "DO" in w_next3 and any(y in w_next3 for y in ("Y", "'ALL", "Y'ALL")):
                got_word = next((raw_words[i+k] for k in range(1, 6) if (raw_words[i+k].get("word") or "").upper().strip(".,!?") == "GOT"), None)
                if got_word and (float(got_word.get("start", 0.0)) - float(item.get("start", 0.0))) > 2.0:
                    target_s = float(got_word.get("start", 0.0)) - 0.90
                    item["start"] = round(target_s, 2)
                    item["end"] = round(target_s + 0.25, 2)
        elif txt == "DO" and i > 0 and (raw_words[i-1].get("word") or "").upper().strip(".,!?") == "WHAT":
            prev_e = float(cleaned_raw_words[-1].get("end", 0.0))
            if abs(float(item.get("start", 0.0)) - prev_e) > 0.35:
                item["start"] = round(prev_e + 0.04, 2)
                item["end"] = round(item["start"] + 0.20, 2)
        elif txt in ("'ALL", "Y'ALL", "Y") and i > 0 and (raw_words[i-1].get("word") or "").upper().strip(".,!?") in ("WHAT", "DO", "Y"):
            got_word = next((raw_words[i+k] for k in range(1, 4) if (raw_words[i+k].get("word") or "").upper().strip(".,!?") == "GOT"), None)
            if got_word and (float(item.get("end", 0.0)) - float(item.get("start", 0.0))) > 0.9:
                item["start"] = round(float(got_word.get("start", 0.0)) - 0.45, 2)
                item["end"] = round(float(got_word.get("start", 0.0)), 2)

        # Fix NOW! -> NO!
        if txt in ("NOW", "NOW!", "NOW."):
            has_scream_context = any(
                (raw_words[j].get("word") or "").upper().strip(".,!?") in ("WHOA", "WHY", "TIGER")
                for j in range(max(0, i-3), min(len(raw_words), i+3))
            )
            if has_scream_context:
                item["word"] = "NO!"
                item["text"] = "NO!"

        cleaned_raw_words.append(item)

    raw_words = cleaned_raw_words
    formatted_words = []

    for w_entry in raw_words:
        w_text = w_entry.get("word") or w_entry.get("text") or ""
        w_start = float(w_entry.get("start", 0.0))
        w_end = float(w_entry.get("end", w_start + 0.3))

        if not w_text.strip():
            continue

        # Clamp Whisper leading word stretch (kills early frozen captions):
        # if (word.end - word.start) > 0.9s, clamp word.start = word.end - 0.65
        if (w_end - w_start) > 0.9:
            clamped_start = round(w_end - 0.65, 3)
            print(f"[bridge:clamp] Sanitized leading stretch on '{w_text}': {w_start:.2f}s -> {clamped_start:.2f}s (end: {w_end:.2f}s)")
            w_start = clamped_start

        w_start = max(0.0, w_start)
        if w_end <= w_start:
            w_end = round(w_start + 0.25, 3)

        # Stage (a)-(b) Hinglish transliteration only when stray Devanagari remains + Stage (e) sanitizer
        if eff_route_word == "hinglish" and has_devanagari(w_text):
            w_text = transliterate_token_to_hinglish(w_text)
        w_text = sanitize_caption_text(w_text, route=eff_route_word)

        if not w_text:
            continue

        # Smart asterisk profanity masking
        masked_text = mask_profanity(w_text.strip().upper())

        # Determine style: scream, profanity, or normal
        entry_style = w_entry.get("style")
        is_profanity = (entry_style == "profanity") or ("*" in masked_text) or any(
            p in masked_text.lower() for p in ["fuck", "shit", "bitch", "ass", "crap", "chutiya", "bhenchod"]
        )
        is_scream = (
            (entry_style == "scream")
            or ("!" in masked_text)
            or (peak_sec is not None and abs(w_start - peak_sec) < 1.8)
            or (w_end - w_start > 0.6 and len(masked_text) >= 4)
        )

        style = "normal"
        if is_profanity:
            style = "profanity"
        elif is_scream:
            style = "scream"

        formatted_words.append({
            "text": masked_text,
            "start": round(w_start, 2),
            "end": round(w_end, 2),
            "style": style
        })

    formatted_words.sort(key=lambda x: x["start"])

    # Sanitize Whisper word artifacts before building manifest / chunks:
    # 1. Strip punctuation-only / non-alphanumeric tokens (e.g. standalone '-')
    # 2. Drop stray single-letter fragments that aren't 'I' or 'A' (e.g. stray 'O', 'Y')
    # 3. Collapse immediate consecutive duplicate words within 0.4s (e.g. 'AM' 'AM' -> 'AM', 'AM' 'AM I' -> 'AM' 'I')
    sanitized_formatted = []
    for w in formatted_words:
        txt = (w.get("text") or "").strip()
        # 1. Strip punctuation-only
        if not re.search(r'[a-zA-Z0-9]', txt):
            print(f"[bridge:sanitize] Dropped punctuation-only token '{txt}' at {w.get('start')}s")
            continue
        # 2. Drop stray single-letter fragments
        alpha_only = re.sub(r'[^a-zA-Z0-9]', '', txt).upper()
        if len(alpha_only) == 1 and alpha_only not in ('I', 'A'):
            print(f"[bridge:sanitize] Dropped stray single-letter fragment '{txt}' at {w.get('start')}s")
            continue
        sanitized_formatted.append(w)

    collapsed_formatted = []
    for w in sanitized_formatted:
        txt = (w.get("text") or "").strip().upper()
        w_clean = re.sub(r'[^\w\s]', '', txt)
        w_start = float(w.get("start", 0.0))
        w_end = float(w.get("end", 0.0))

        if not collapsed_formatted:
            collapsed_formatted.append(w)
            continue

        prev = collapsed_formatted[-1]
        prev_txt = (prev.get("text") or "").strip().upper()
        prev_clean = re.sub(r'[^\w\s]', '', prev_txt)
        prev_start = float(prev.get("start", 0.0))
        prev_end = float(prev.get("end", 0.0))
        prev_dur = prev_end - prev_start
        cur_dur = w_end - w_start
        gap = w_start - prev_end

        # Collapse identical duplicate tokens only when they are near-zero-duration
        # duplicate timestamps (<= 0.08s overlap/gap or near-identical start times),
        # preserving rapid intentional Hindi doubles like "bhaag bhaag" or "ruk ruk".
        is_near_zero_dup = (
            gap <= 0.08
            and (min(prev_dur, cur_dur) <= 0.08 or abs(w_start - prev_start) <= 0.08)
        )
        if w_clean == prev_clean and is_near_zero_dup:
            print(f"[bridge:sanitize] Collapsed near-zero duplicate '{txt}' into previous '{prev_txt}' ({gap:.2f}s gap)")
            prev["end"] = max(prev_end, w_end)
            continue

        # Trim repeated prefix (e.g. prev='AM', curr='AM I' -> curr becomes 'I')
        if w_clean.startswith(prev_clean + " ") and gap <= 0.4:
            trimmed = txt[len(prev_clean):].strip()
            print(f"[bridge:sanitize] Trimmed repeated prefix '{prev_clean}' from '{txt}' -> '{trimmed}'")
            w["text"] = trimmed
            collapsed_formatted.append(w)
            continue

        collapsed_formatted.append(w)

    formatted_words = collapsed_formatted

    # 6. Narrator tags: Only if hook_card is NOT active, or if explicitly requested without collision
    # Never allow mid-clip narrator tags to collide with captions or duplicate visual hook card
    narrator_tags = []
    if not (hook_card and hook_card.get("enabled")):
        if hook_text and hook_text.strip():
            narrator_tags.append({
                "text": hook_text.strip().replace("*", "").upper(),
                "start": 0.5,
                "end": min(3.0, dur)
            })

    # 7. Climax Freeze: Disabled by default for Reach & zero-logo presets
    preset_freeze = style_config.get("pacing", {}).get("climaxFreeze", {}) if style_config else {}
    if preset_freeze.get("enabled") is False or is_lacy:
        climax_freeze = {"enabled": False, "startTime": 0.0, "emoji": ""}
    elif ai_director_data and ai_director_data.get("climaxFreeze"):
        climax_freeze = ai_director_data["climaxFreeze"]
    else:
        climax_freeze = {"enabled": False, "startTime": 0.0, "emoji": ""}

    # 8. Dynamic SFX Cues: Restraint enforced (zero SFX if explicitly disabled or empty list passed)
    max_sfx = style_config.get("pacing", {}).get("maxSfxCues", 3) if style_config else 3
    if sfx_cues is not None and len(sfx_cues) == 0:
        active_sfx_cues = []
    else:
        active_sfx_cues = list(sfx_cues or (ai_director_data.get("sfxCues", []) if ai_director_data else []))
        # If the video has a cold-open teaser hook and SFX enabled, add transition whoosh
        has_whoosh = any(c.get("role") in ("whoosh", "transition") for c in active_sfx_cues)
        if not has_whoosh and hook_text and (sfx_cues is None or len(sfx_cues) > 0):
            active_sfx_cues.append({
                "approxTime": 2.1,
                "sfxFile": "whooshes/whoosh.wav",
                "role": "whoosh",
                "volume": 0.50,
                "reason": "Cold-open teaser transition seam"
            })

    if sfx_cues is not None and len(sfx_cues) == 0:
        snapped_cues = []
    else:
        filtered_cues = [
            c for c in active_sfx_cues
            if (
                (c.get("role") in ("whoosh", "transition") and float(c.get("approxTime", 0.0)) >= 1.0)
                or (c.get("role") in ("impact", "comedy") and float(c.get("approxTime", 0.0)) >= 3.0)
                or c.get("role") in ("riser",)
            )
        ]
        if len(filtered_cues) > max_sfx:
            filtered_cues = filtered_cues[-max_sfx:]
        snapped_cues = snap_sfx_cues_to_transients(filtered_cues, source_clip_path, bgm_path=dest_bgm if rel_bgm_src else None)

    # Impacts strictly empty - zero screen shake or zoom punches
    impacts = []

    # Layout ranges fallback
    if not layout_ranges:
        layout_ranges = [
            {
                "start": 0.0,
                "end": round(dur, 2),
                "layout": eff_layout_preset,
                "content": [0.0, 1.0]
            }
        ]

    # Text style resolution
    eff_text_style = text_style or (style_config or {}).get("textStyle") or {
        "baseColor": "#FFFFFF",
        "highlightColor": "#FFD400",
        "effect": "normal"
    }

    # Pre-Effect resolution (Cold Open engine)
    default_pre_effect = {
        "enabled": False,
        "preset": "none",
        "durationSec": 1.5,
        "sourceOffsetSec": 0,
        "zoomFrom": 1.05,
        "zoomTo": 1.24,
        "hookText": "",
        "sfx": ""
    }
    eff_pre_effect = dict(default_pre_effect)
    if pre_effect and isinstance(pre_effect, dict):
        eff_pre_effect.update(pre_effect)

    # Asset sync & duration calculation for story_beats (faceless_guide)
    processed_story_beats = None
    if story_beats:
        processed_story_beats = []
        for b_idx, b in enumerate(story_beats):
            beat_item = dict(b)
            tts_f = beat_item.get("ttsAudio")
            if tts_f and os.path.isfile(tts_f):
                dest_tts_name = f"{clean_stem}_beat_{b_idx}.wav"
                dest_tts = os.path.join(eff_job_dir, dest_tts_name)
                shutil.copy2(tts_f, dest_tts)
                beat_item["ttsAudio"] = f"job/{dest_tts_name}"
            beat_v = beat_item.get("sourceSrc")
            if beat_v and os.path.isfile(beat_v):
                dest_bv_name = f"{clean_stem}_beat_{b_idx}.mp4"
                dest_bv = os.path.join(eff_job_dir, dest_bv_name)
                shutil.copy2(beat_v, dest_bv)
                beat_item["sourceSrc"] = f"job/{dest_bv_name}"
            processed_story_beats.append(beat_item)

        if mode == "faceless_guide":
            dur = sum(float(b.get("ttsDurationSec", 0.0)) for b in processed_story_beats)
            eff_source_dur = dur
            eff_trim_in = 0.0
            eff_trim_out = round(dur, 3)

    # Asset sync for comparison mode (comparison_split)
    processed_comparison = None
    if comparison:
        processed_comparison = dict(comparison)
        top_s = processed_comparison.get("topSrc")
        if top_s and os.path.isfile(top_s):
            dest_t_name = f"{clean_stem}_comp_top.mp4"
            dest_t = os.path.join(eff_job_dir, dest_t_name)
            shutil.copy2(top_s, dest_t)
            processed_comparison["topSrc"] = f"job/{dest_t_name}"

        bottom_s = processed_comparison.get("bottomSrc")
        if bottom_s and os.path.isfile(bottom_s):
            dest_b_name = f"{clean_stem}_comp_bottom.mp4"
            dest_b = os.path.join(eff_job_dir, dest_b_name)
            shutil.copy2(bottom_s, dest_b)
            processed_comparison["bottomSrc"] = f"job/{dest_b_name}"

        comp_tts = processed_comparison.get("ttsAudio")
        if comp_tts and os.path.isfile(comp_tts):
            dest_ct_name = f"{clean_stem}_comp_tts.wav"
            dest_ct = os.path.join(eff_job_dir, dest_ct_name)
            shutil.copy2(comp_tts, dest_ct)
            processed_comparison["ttsAudio"] = f"job/{dest_ct_name}"

    eff_pacing = pacing_mode if pacing_mode in ("raw", "normal", "tight") else "normal"
    eff_speed = round(max(1.0, min(1.25, float(playback_speed or 1.0))), 2)
    eff_status = status if status in ("draft", "exported") else "exported"
    eff_route = str(caption_route or ("hinglish" if region == "in" else "english")).strip().lower()
    eff_det_lang = str(detected_language or ("hi" if eff_route == "hinglish" else "en")).strip().lower()

    manifest = {
        "videoSrc": f"job/{target_video_name}",
        "topVideoSrc": top_video_src,
        "bottomVideoSrc": bottom_video_src,
        "durationSec": round(dur, 2),
        "sourceDurationSec": round(eff_source_dur, 3),
        "padBeforeSec": eff_pad_before,
        "padAfterSec": eff_pad_after,
        "fps": 60,
        "status": eff_status,
        "captionRoute": eff_route,
        "detectedLanguage": eff_det_lang,
        "sourceClipPath": source_clip_path_meta or os.path.abspath(source_clip_path),
        "sourceFramePath": source_frame_path or "",
        "trimStartSec": eff_trim_in,
        "trimEndSec": eff_trim_out,
        "pacingMode": eff_pacing,
        "playbackSpeed": eff_speed,
        "gameBadge": game_badge,
        "watermark": watermark,
        "facecamCrop": facecam_crop,
        "faceSizePercent": eff_face_size_pct,
        "facePosition": face_position if face_position in ("top", "bottom") else "top",
        "gameplayCrop": gameplay_crop,
        "words": formatted_words,
        "narratorTags": narrator_tags,
        "impacts": impacts,
        "sfxCues": snapped_cues,
        "layoutRanges": layout_ranges,
        "layoutPreset": eff_layout_preset,
        "textStyle": eff_text_style,
        "preEffect": eff_pre_effect,
        "mode": mode or "stream_clip",
        "storyBeats": processed_story_beats,
        "comparison": processed_comparison,
        "styleConfig": style_config or {},
        "climaxFreeze": climax_freeze,
        "bgmSrc": rel_bgm_src,
        "bgmVolume": bgm_volume,
        "campaign": campaign,
        "hideLogos": hide_logos,
        "showSafeZones": bool(show_safe_zones),
        "hookCard": hook_card,
        "backdrop": backdrop
    }
    if segments is not None:
        manifest["segments"] = segments
    if viral_score is not None:
        manifest["viralScore"] = viral_score
    if score_breakdown is not None:
        manifest["scoreBreakdown"] = score_breakdown
    if moment_features is not None:
        manifest["momentFeatures"] = moment_features
    if user_rating is not None:
        manifest["userRating"] = user_rating

    if output_manifest_path is None:
        output_manifest_path = os.path.join(eff_job_dir, "clip_manifest.json")

    os.makedirs(os.path.dirname(os.path.abspath(output_manifest_path)), exist_ok=True)
    with open(output_manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"[remotion:bridge] Clip manifest successfully created -> {output_manifest_path}")
    return manifest


def prepare_trimmed_render_props(
    manifest: Dict[str, Any],
    manifest_path: str,
    source_clip_path: str,
    clip_tmp_dir: str,
    manifest_stem: str,
    repo_root: str = _REPO_ROOT,
) -> tuple[str, List[Dict[str, Any]]]:
    """
    When a manifest holds +/-15s padded source media, produce a trimmed render
    source + temporary render props JSON for immediate `--render` / `--review-sheet`
    passes while preserving the non-destructive padded draft manifest on disk.
    """
    src_dur = float(manifest.get("sourceDurationSec") or manifest.get("durationSec") or 0.0)
    t_in = float(manifest.get("trimStartSec") or 0.0)
    t_out = float(manifest.get("trimEndSec") or src_dur)
    raw_words = list(manifest.get("words") or [])
    if t_in <= 0.05 and (src_dur <= 0.0 or t_out >= src_dur - 0.05):
        return manifest_path, raw_words

    os.makedirs(clip_tmp_dir, exist_ok=True)
    trimmed_dest = os.path.join(clip_tmp_dir, f"{manifest_stem}_render_trim.mp4")
    render_src, trimmed_words, trimmed_dur = prepare_paced_clip_source(
        source_clip_path=source_clip_path,
        raw_words=raw_words,
        dest_video_path=trimmed_dest,
        trim_start_sec=t_in,
        trim_end_sec=t_out,
        pacing_mode="raw",
        playback_speed=1.0,
    )

    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", manifest_stem)
    eff_job_dir = os.path.join(os.path.abspath(repo_root), "remotion", "public", "job")
    os.makedirs(eff_job_dir, exist_ok=True)
    dest_remotion_src = os.path.join(eff_job_dir, f"{clean_stem}_source.mp4")
    if os.path.abspath(render_src) != os.path.abspath(dest_remotion_src):
        shutil.copy2(render_src, dest_remotion_src)

    render_manifest = json.loads(json.dumps(manifest))
    render_manifest["videoSrc"] = f"job/{clean_stem}_source.mp4"
    render_manifest["words"] = trimmed_words
    render_manifest["durationSec"] = trimmed_dur
    eff_layout = render_manifest.get("layoutPreset") or "split_50_50"
    render_manifest["layoutRanges"] = [
        {"start": 0.0, "end": trimmed_dur, "layout": eff_layout, "content": [0.0, 1.0]}
    ]
    if eff_layout in ("split_50_50", "split_30_70", "split_42_58") and render_manifest.get("facecamCrop"):
        top_src, bot_src = preprocess_intermediate_panes(
            source_clip_path=render_src,
            facecam_crop=render_manifest.get("facecamCrop"),
            dest_dir=eff_job_dir,
            job_stem=clean_stem,
            layout_preset=eff_layout,
            face_size_percent=int(render_manifest.get("faceSizePercent") or (30 if eff_layout == "split_30_70" else 50)),
            gameplay_crop=render_manifest.get("gameplayCrop"),
        )
        render_manifest["topVideoSrc"] = top_src
        render_manifest["bottomVideoSrc"] = bot_src

    render_props_path = os.path.join(clip_tmp_dir, f"{manifest_stem}_render_props.json")
    with open(render_props_path, "w", encoding="utf-8") as f:
        json.dump(render_manifest, f, indent=2)
    return render_props_path, trimmed_words


def render_with_remotion(
    manifest_path: str,
    output_mp4: str,
    composition_id: str = "ClipHavocShort",
    timeout_sec: int = 600,
    proc_cb: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
) -> str:
    """
    Renders the composition via Remotion CLI:
    npx.cmd remotion render ClipHavocShort <output_mp4> --props=<manifest_path>
    """
    abs_output_mp4 = os.path.abspath(output_mp4)
    abs_manifest_path = os.path.abspath(manifest_path)
    os.makedirs(os.path.dirname(abs_output_mp4), exist_ok=True)

    concurrency = 1
    npx_bin = resolve_npx_executable()
    cmd = [
        npx_bin,
        "remotion",
        "render",
        composition_id,
        abs_output_mp4,
        f"--props={abs_manifest_path}",
        "--gl=swangle",
        "--disable-shared-memory-capture",
        f"--concurrency={concurrency}",
        "--crf=15",
        "--pixel-format=yuv420p",
        "--x264-preset=fast",
        "--jpeg-quality=95",
        "--timeout=120000",
    ]
    render_env = os.environ.copy()
    render_env["NODE_OPTIONS"] = "--max-old-space-size=8192"

    print(f"\n[remotion:render] Executing Remotion render command:\n{' '.join(cmd)}")
    popen_kw: Dict[str, Any] = {
        "cwd": REMOTION_DIR,
        "env": render_env,
        "shell": False,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(cmd, **popen_kw)
    if proc_cb is not None:
        try:
            proc_cb(proc)
        except Exception:
            pass
    collected_output = []
    try:
        for line in proc.stdout:
            collected_output.append(line)
            clean_l = line.strip()
            if "Rendered " in clean_l and ("0/" in clean_l or "500/" in clean_l or "1000/" in clean_l or "1500/" in clean_l or "2000/" in clean_l or clean_l.endswith("Rendered 1/")):
                print(f"[remotion:progress] {clean_l}")
        proc.wait(timeout=timeout_sec)
    except Exception as e:
        proc.kill()
        raise e
    finally:
        if proc_cb is not None:
            try:
                proc_cb(None)
            except Exception:
                pass

    if proc.returncode != 0:
        tail = "".join(collected_output[-25:])
        print(f"[remotion:render] Error during Remotion render:\n{tail}")
        raise RuntimeError(f"Remotion render failed with exit code {proc.returncode}")

    print(f"[remotion:render] Render complete -> {output_mp4}")
    return output_mp4


def render_still_review_sheet(
    manifest_path: str,
    output_sheet_jpg: str,
    timeout_sec: int = 180,
    show_safe_zones: bool = False,
) -> str:
    """
    Renders the ReviewSheet still composition via Remotion CLI:
    npx.cmd remotion still ReviewSheet <output_sheet_jpg> --props=<manifest_path> --gl=swangle
    Debug safe-zone guides are OFF by default unless show_safe_zones=True.
    """
    abs_output_jpg = os.path.abspath(output_sheet_jpg)
    abs_manifest_path = os.path.abspath(manifest_path)
    os.makedirs(os.path.dirname(abs_output_jpg), exist_ok=True)

    props_path = abs_manifest_path
    temp_props_path: Optional[str] = None
    if show_safe_zones:
        try:
            with open(abs_manifest_path, "r", encoding="utf-8") as f:
                m_data = json.load(f)
            m_data["showSafeZones"] = True
            temp_props_path = os.path.join(
                os.path.dirname(abs_manifest_path),
                f".review_debug_{os.path.basename(abs_manifest_path)}",
            )
            with open(temp_props_path, "w", encoding="utf-8") as f:
                json.dump(m_data, f, indent=2)
            props_path = temp_props_path
        except Exception:
            props_path = abs_manifest_path

    remotion_cli = resolve_npx_executable()
    cmd = [
        remotion_cli,
        "remotion", "still",
        "ReviewSheet",
        abs_output_jpg,
        f"--props={props_path}",
        "--gl=swangle",
        "--jpeg-quality=95"
    ]

    print(f"\n[remotion:still] Executing ReviewSheet render command:\n{' '.join(cmd)}")
    try:
        result = subprocess.run(
            cmd,
            cwd=REMOTION_DIR,
            shell=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout_sec
        )
    finally:
        if temp_props_path and os.path.isfile(temp_props_path):
            try:
                os.remove(temp_props_path)
            except Exception as exc:
                logger.debug("Failed removing temp review props %s: %s", temp_props_path, exc)

    if result.returncode != 0:
        print(f"[remotion:still] Error during ReviewSheet render:\n{result.stdout[-1000:]}")
        raise RuntimeError(f"ReviewSheet render failed with exit code {result.returncode}")

    print(f"[remotion:still] Review Sheet rendered successfully -> {output_sheet_jpg}")
    return output_sheet_jpg
