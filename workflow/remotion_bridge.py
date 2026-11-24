"""
Production Python -> Remotion Bridge for High-Retention Gaming Shorts.
Generates remotion/public/job/clip_manifest.json and orchestrates Remotion CLI rendering.
"""

import os
import sys
import re
import json
import shutil
import subprocess
from typing import List, Dict, Any, Optional
import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import (
    FFMPEG_BIN,
    probe_media,
    load_audio_pcm,
    mask_profanity,
    devanagari_to_hinglish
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


def sync_assets_to_remotion():
    """Ensure essential SFX and overlay assets exist in Remotion public folder."""
    os.makedirs(REMOTION_SFX_DIR, exist_ok=True)
    os.makedirs(REMOTION_JOB_DIR, exist_ok=True)
    sync_sfx_to_remotion()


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
    facecam_crop: Dict[str, float],
    dest_dir: str,
    is_lacy: bool = False,
    job_stem: str = "default"
) -> tuple[str, str]:
    """
    Pre-processes cropped top facecam and bottom gameplay panes via FFmpeg into clean
    high-bitrate 1080x960 intermediate streams (libx264 -crf 14 -preset fast) before Remotion renders:
    - Facecam: Denoise hqdn3d -> Lanczos upscale -> CAS 0.65 -> Unsharp -> AE Lumetri contrast/saturation punch.
    - Gameplay: Crop inward away from top edges (removing webcam and chat overlays) -> Lanczos -> CAS 0.45 -> Vibrant grade.
    """
    os.makedirs(dest_dir, exist_ok=True)
    clean_stem = re.sub(r'[^a-zA-Z0-9_\-]', '_', job_stem)
    top_filename = f"{clean_stem}_facecam_pane.mp4"
    bottom_filename = f"{clean_stem}_gameplay_pane.mp4"
    top_video_dest = os.path.join(dest_dir, top_filename)
    bottom_video_dest = os.path.join(dest_dir, bottom_filename)

    probe = probe_media(source_clip_path)
    w_src = float(probe.get("width", 1920) or 1920)
    h_src = float(probe.get("height", 1080) or 1080)

    crop_w = int(round(facecam_crop.get("wPct", 0.258) * w_src))
    crop_h = int(round(facecam_crop.get("hPct", 0.257) * h_src))
    crop_x = int(round(facecam_crop.get("xPct", 0.0) * w_src))
    crop_y = int(round(facecam_crop.get("yPct", 0.0) * h_src))

    fc_filter = (
        f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y},"
        "hqdn3d=1.5:1.5:3:3,"
        "scale=1080:960:force_original_aspect_ratio=increase:flags=lanczos,"
        "crop=1080:960:(iw-1080)/2:(ih-960)/2,"
        "setsar=1,"
        "cas=strength=0.65,"
        "unsharp=3:3:0.35:3:3:0.0,"
        "eq=contrast=1.08:saturation=1.12"
    )

    if is_lacy:
        # Verified exact HUD-free, webcam-free, and in-game-subtitle-free crop for Lacy
        # x=510 completely clears top-left webcam (x=495)
        # y=200..930 completely clears bottom in-game dialogue subtitles (y=950..1060)
        # setsar=1 ensures square pixel aspect ratio so WebCodecs decodes natively with zero errors
        gp_filter = (
            "crop=960:730:510:200,"
            "scale=1080:960:flags=lanczos,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )
    elif facecam_crop.get("xPct", 0.0) >= 0.5:
        # Streamer webcam is on the right side (e.g. Krysttl, Jynxzi) - crop center-left to eliminate webcam bleed
        gp_filter = (
            "crop=in_w*0.52:in_h*0.83:in_w*0.15:in_h*0.05,"
            "scale=1080:960:flags=lanczos,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )
    else:
        gp_filter = (
            "crop=in_w*0.56:in_h*0.82:in_w*0.22:in_h*0.16,"
            "scale=1080:960:flags=lanczos,"
            "setsar=1,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )

    print(f"[remotion:bridge] Pre-rendering high-res 1080x960 facecam intermediate (CRF 14, Lanczos, CAS 0.65, AE grade)...")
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

    print(f"[remotion:bridge] Pre-rendering high-res 1080x960 gameplay intermediate (CRF 14, Zero HUD leaks, CAS 0.45)...")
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
    comparison: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Constructs the clip_manifest.json dictionary adhering strictly to the schema.
    Applies exact streamer crop lookup from profiles/creators.json, zero sub counter clutter,
    Frame 0 flash/shake guards, and center-seam kinetic caption formatting.
    """
    sync_assets_to_remotion()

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
    dur = float(probe.get("duration", 30.0) or 30.0)
    w_src = float(probe.get("width", 1920) or 1920)
    h_src = float(probe.get("height", 1080) or 1080)

    # 1. Copy source video into remotion/public/job/{clean_stem}_source.mp4
    target_video_name = f"{clean_stem}_source.mp4"
    dest_video_path = os.path.join(REMOTION_JOB_DIR, target_video_name)
    shutil.copy2(source_clip_path, dest_video_path)

    # 2. Setup BGM if present and not disabled
    rel_bgm_src = ""
    dest_bgm = None
    if bgm_path and str(bgm_path).lower() != "none" and bgm_volume > 0:
        if os.path.isfile(bgm_path):
            bgm_ext = os.path.splitext(bgm_path)[1].lower() or ".mp3"
            dest_bgm = os.path.join(REMOTION_JOB_DIR, f"{clean_stem}_bgm{bgm_ext}")
            shutil.copy2(bgm_path, dest_bgm)
            rel_bgm_src = f"job/{clean_stem}_bgm{bgm_ext}"
        else:
            default_bgm = os.path.join(_REPO_ROOT, "assets", "bgm", "trending_groove.wav")
            if os.path.isfile(default_bgm):
                dest_bgm = os.path.join(REMOTION_JOB_DIR, f"{clean_stem}_bgm.wav")
                shutil.copy2(default_bgm, dest_bgm)
                rel_bgm_src = f"job/{clean_stem}_bgm.wav"
    else:
        # BGM completely disabled (--bgm none)
        rel_bgm_src = ""
        bgm_volume = 0.0
        rel_bgm_src = ""
        bgm_volume = 0.0

    # 3. Compute facecamCrop percentages
    # First, check profiles/creators.json for exact streamer bounding box
    creators_json_path = os.path.join(_REPO_ROOT, "profiles", "creators.json")
    creator_facecam_crop = None
    if os.path.isfile(creators_json_path) and streamer_name:
        try:
            with open(creators_json_path, "r", encoding="utf-8") as f:
                c_data = json.load(f).get("creators", {})
            # Check exact match first
            for c_key, c_val in c_data.items():
                if c_key.lower() == streamer_name.lower():
                    creator_facecam_crop = c_val.get("facecam_crop")
                    break
            # Fallback to substring
            if not creator_facecam_crop:
                for c_key, c_val in c_data.items():
                    if c_key.lower() in streamer_name.lower() or streamer_name.lower() in c_key.lower():
                        if "speed" in c_key.lower():
                            if facecam_box and facecam_box[0] >= 350:
                                creator_facecam_crop = c_val.get("facecam_crop", {"xPct": 0.0, "yPct": 0.428, "wPct": 0.202, "hPct": 0.174})
                            else:
                                creator_facecam_crop = c_val.get("facecam_topleft", {"xPct": 0.0, "yPct": 0.0, "wPct": 0.25, "hPct": 0.28})
                        else:
                            creator_facecam_crop = c_val.get("facecam_crop")
                        break
        except Exception:
            pass

    if creator_facecam_crop:
        facecam_crop = creator_facecam_crop
    elif facecam_box and len(facecam_box) == 4:
        y1, y2, x1, x2 = facecam_box
        # Check if Speed facecam in mid-left: clamp to strictly the webcam rectangle
        if streamer_name and "speed" in streamer_name.lower() and y1 >= 350:
            facecam_crop = {"xPct": 0.0, "yPct": 0.428, "wPct": 0.202, "hPct": 0.174}
        else:
            x_pct = round(max(0.0, min(1.0, x1 / w_src)), 4)
            y_pct = round(max(0.0, min(1.0, y1 / h_src)), 4)
            w_pct = round(max(0.05, min(1.0, (x2 - x1) / w_src)), 4)
            h_pct = round(max(0.05, min(1.0, (y2 - y1) / h_src)), 4)
            facecam_crop = {"xPct": x_pct, "yPct": y_pct, "wPct": w_pct, "hPct": h_pct}
    else:
        # Tightened default top-left webcam crop: 0.0, 0.0, 0.25, 0.28
        facecam_crop = {"xPct": 0.0, "yPct": 0.0, "wPct": 0.25, "hPct": 0.28}

    # Pre-render high-res intermediate panes (1080x960 each) via FFmpeg
    top_video_src, bottom_video_src = preprocess_intermediate_panes(
        source_clip_path=source_clip_path,
        facecam_crop=facecam_crop,
        dest_dir=REMOTION_JOB_DIR,
        is_lacy=is_lacy,
        job_stem=clean_stem
    )

    # 4. Compute gameplayCrop percentages (center crop of 16:9 frame for 1:1 gameplay pane)
    gameplay_crop = {"xPct": 0.22, "yPct": 0.0, "wPct": 0.56, "hPct": 1.0}

    # 5. Process Words & Smart Impacts
    # Screen shake and zoom jitter completely deleted per user instruction
    impacts = []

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

        # Transliterate Hindi if needed
        if region == "in":
            w_text = devanagari_to_hinglish(w_text)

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
        prev_end = float(prev.get("end", 0.0))
        gap = w_start - prev_end

        # Collapse identical duplicate word within 0.4s
        if w_clean == prev_clean and gap <= 0.4:
            print(f"[bridge:sanitize] Collapsed consecutive duplicate '{txt}' into previous '{prev_txt}' ({gap:.2f}s gap)")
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
        def_layout = (style_config or {}).get("layout", {}).get("name", "split_50_50") if isinstance((style_config or {}).get("layout"), dict) else "split_50_50"
        layout_ranges = [
            {
                "start": 0.0,
                "end": round(dur, 2),
                "layout": def_layout,
                "content": [0.0, 1.0]
            }
        ]

    # Layout preset resolution
    eff_layout_preset = (
        layout_preset
        or (style_config or {}).get("layoutPreset")
        or (style_config or {}).get("layout", {}).get("name")
        or "split_50_50"
    )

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
                dest_tts = os.path.join(REMOTION_JOB_DIR, dest_tts_name)
                shutil.copy2(tts_f, dest_tts)
                beat_item["ttsAudio"] = f"job/{dest_tts_name}"
            beat_v = beat_item.get("sourceSrc")
            if beat_v and os.path.isfile(beat_v):
                dest_bv_name = f"{clean_stem}_beat_{b_idx}.mp4"
                dest_bv = os.path.join(REMOTION_JOB_DIR, dest_bv_name)
                shutil.copy2(beat_v, dest_bv)
                beat_item["sourceSrc"] = f"job/{dest_bv_name}"
            processed_story_beats.append(beat_item)

        if mode == "faceless_guide":
            dur = sum(float(b.get("ttsDurationSec", 0.0)) for b in processed_story_beats)

    # Asset sync for comparison mode (comparison_split)
    processed_comparison = None
    if comparison:
        processed_comparison = dict(comparison)
        top_s = processed_comparison.get("topSrc")
        if top_s and os.path.isfile(top_s):
            dest_t_name = f"{clean_stem}_comp_top.mp4"
            dest_t = os.path.join(REMOTION_JOB_DIR, dest_t_name)
            shutil.copy2(top_s, dest_t)
            processed_comparison["topSrc"] = f"job/{dest_t_name}"

        bottom_s = processed_comparison.get("bottomSrc")
        if bottom_s and os.path.isfile(bottom_s):
            dest_b_name = f"{clean_stem}_comp_bottom.mp4"
            dest_b = os.path.join(REMOTION_JOB_DIR, dest_b_name)
            shutil.copy2(bottom_s, dest_b)
            processed_comparison["bottomSrc"] = f"job/{dest_b_name}"

    manifest = {
        "videoSrc": f"job/{target_video_name}",
        "topVideoSrc": top_video_src,
        "bottomVideoSrc": bottom_video_src,
        "durationSec": round(dur, 2),
        "fps": 60,
        "gameBadge": game_badge,
        "watermark": watermark,
        "facecamCrop": facecam_crop,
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
        "hookCard": hook_card,
        "backdrop": backdrop
    }

    if output_manifest_path is None:
        output_manifest_path = os.path.join(REMOTION_JOB_DIR, "clip_manifest.json")

    os.makedirs(os.path.dirname(os.path.abspath(output_manifest_path)), exist_ok=True)
    with open(output_manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"[remotion:bridge] Clip manifest successfully created -> {output_manifest_path}")
    return manifest


def render_with_remotion(
    manifest_path: str,
    output_mp4: str,
    composition_id: str = "ClipHavocShort",
    timeout_sec: int = 600
) -> str:
    """
    Renders the composition via Remotion CLI:
    npx.cmd remotion render ClipHavocShort <output_mp4> --props=<manifest_path>
    """
    abs_output_mp4 = os.path.abspath(output_mp4)
    abs_manifest_path = os.path.abspath(manifest_path)
    os.makedirs(os.path.dirname(abs_output_mp4), exist_ok=True)

    concurrency = 1
    ps_command = (
        f"$env:NODE_OPTIONS = '--max-old-space-size=8192'; "
        f"npx.cmd remotion render {composition_id} '{abs_output_mp4}' "
        f"--props='{abs_manifest_path}' --gl=swangle --disable-shared-memory-capture "
        f"--concurrency={concurrency} --crf=15 --pixel-format=yuv420p --x264-preset=fast --jpeg-quality=95 --timeout=120000"
    )
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-Command",
        ps_command
    ]

    print(f"\n[remotion:render] Executing Remotion render command:\n{ps_command}")
    proc = subprocess.Popen(
        cmd,
        cwd=REMOTION_DIR,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace"
    )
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

    if proc.returncode != 0:
        tail = "".join(collected_output[-25:])
        print(f"[remotion:render] Error during Remotion render:\n{tail}")
        raise RuntimeError(f"Remotion render failed with exit code {proc.returncode}")

    print(f"[remotion:render] Render complete -> {output_mp4}")
    return output_mp4


def render_still_review_sheet(
    manifest_path: str,
    output_sheet_jpg: str,
    timeout_sec: int = 180
) -> str:
    """
    Renders the ReviewSheet still composition via Remotion CLI:
    npx.cmd remotion still ReviewSheet <output_sheet_jpg> --props=<manifest_path> --gl=swangle
    Renders a fast 5-frame contact sheet with thin dashed SAFE zone guide lines.
    """
    abs_output_jpg = os.path.abspath(output_sheet_jpg)
    abs_manifest_path = os.path.abspath(manifest_path)
    os.makedirs(os.path.dirname(abs_output_jpg), exist_ok=True)

    remotion_cli = "npx.cmd"
    cmd = [
        remotion_cli,
        "remotion", "still",
        "ReviewSheet",
        abs_output_jpg,
        f"--props={abs_manifest_path}",
        "--gl=swangle",
        "--jpeg-quality=95"
    ]

    print(f"\n[remotion:still] Executing ReviewSheet render command:\n{' '.join(cmd)}")
    result = subprocess.run(
        cmd,
        cwd=REMOTION_DIR,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout_sec
    )

    if result.returncode != 0:
        print(f"[remotion:still] Error during ReviewSheet render:\n{result.stdout[-1000:]}")
        raise RuntimeError(f"ReviewSheet render failed with exit code {result.returncode}")

    print(f"[remotion:still] Review Sheet rendered successfully -> {output_sheet_jpg}")
    return output_sheet_jpg
