"""
Production Python -> Remotion Bridge for High-Retention Gaming Shorts.
Generates remotion/public/job/clip_manifest.json and orchestrates Remotion CLI rendering.
"""

import os
import sys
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
from workflow.sfx_scanner import sync_sfx_to_remotion, scan_sfx_catalog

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
    source_clip_path: str
) -> List[Dict[str, Any]]:
    """
    Computes a high-resolution NumPy RMS energy envelope (20ms hop) from the clip's
    audio PCM and snaps each SFX cue to the exact millisecond local transient peak.
    - Impacts/Comedy: Snaps approxTime within a +-0.6s window to local RMS peak.
    - Risers: Aligns file duration so the riser finishes right ON the target peak.
    """
    if not sfx_cues:
        return []

    try:
        pcm = load_audio_pcm(source_clip_path, sample_rate=16000)
    except Exception as e:
        print(f"[transient_snap:warning] Could not load audio PCM ({e}); preserving original timestamps.")
        return [dict(c, time=c.get("approxTime", 1.0)) for c in sfx_cues]

    if len(pcm) == 0:
        return [dict(c, time=c.get("approxTime", 1.0)) for c in sfx_cues]

    sr = 16000
    hop_sec = 0.020  # 20ms
    win_sec = 0.040  # 40ms
    hop_samples = int(hop_sec * sr)
    win_samples = int(win_sec * sr)

    total_samples = len(pcm)
    if total_samples < win_samples:
        return [dict(c, time=c.get("approxTime", 1.0)) for c in sfx_cues]

    num_frames = (total_samples - win_samples) // hop_samples + 1
    times = (np.arange(num_frames) * hop_samples + win_samples / 2.0) / sr

    shape = (num_frames, win_samples)
    strides = (pcm.strides[0] * hop_samples, pcm.strides[0])
    frames = np.lib.stride_tricks.as_strided(pcm, shape=shape, strides=strides)
    rms_envelope = np.sqrt(np.mean(frames ** 2, axis=1))

    snapped_cues = []
    for cue in sfx_cues:
        c = dict(cue)
        approx_t = float(c.get("approxTime") or c.get("time") or 0.0)
        role = c.get("role", "impact")
        sfx_f = c.get("sfxFile", "")

        if role in ("impact", "comedy"):
            mask = (times >= max(0.0, approx_t - 0.6)) & (times <= approx_t + 0.6)
            if np.any(mask):
                sub_rms = rms_envelope[mask]
                sub_times = times[mask]
                max_idx = np.argmax(sub_rms)
                snapped_t = round(float(sub_times[max_idx]), 3)
                print(f"[transient_snap] Snapped {role} '{sfx_f}' ({c.get('reason', '')}): approx={approx_t:.2f}s -> {snapped_t:.3f}s (delta: {(snapped_t - approx_t)*1000:+.0f}ms)")
                c["time"] = snapped_t
            else:
                c["time"] = round(approx_t, 3)

        elif role == "riser":
            riser_dur = 1.5
            abs_riser_path = os.path.join(_REPO_ROOT, "assets", "sfx", sfx_f)
            if os.path.isfile(abs_riser_path):
                r_probe = probe_media(abs_riser_path)
                riser_dur = float(r_probe.get("duration", 1.5) or 1.5)

            mask = (times >= max(0.0, approx_t - 0.5)) & (times <= approx_t + 0.5)
            peak_t = approx_t
            if np.any(mask):
                sub_rms = rms_envelope[mask]
                sub_times = times[mask]
                peak_t = float(sub_times[np.argmax(sub_rms)])

            snapped_start = max(0.0, peak_t - riser_dur)
            snapped_t = round(snapped_start, 3)
            print(f"[transient_snap] Aligned riser '{sfx_f}' (dur: {riser_dur:.2f}s): starts at {snapped_t:.3f}s, peaks at {peak_t:.3f}s")
            c["time"] = snapped_t

        else:
            c["time"] = round(approx_t, 3)

        snapped_cues.append(c)

    snapped_cues.sort(key=lambda x: x["time"])
    return snapped_cues


def preprocess_intermediate_panes(
    source_clip_path: str,
    facecam_crop: Dict[str, float],
    dest_dir: str,
    is_lacy: bool = False
) -> tuple[str, str]:
    """
    Pre-processes cropped top facecam and bottom gameplay panes via FFmpeg into clean
    high-bitrate 1080x960 intermediate streams (libx264 -crf 14 -preset fast) before Remotion renders:
    - Facecam: Denoise hqdn3d -> Lanczos upscale -> CAS 0.65 -> Unsharp -> AE Lumetri contrast/saturation punch.
    - Gameplay: Crop inward away from top edges (removing webcam and chat overlays) -> Lanczos -> CAS 0.45 -> Vibrant grade.
    """
    os.makedirs(dest_dir, exist_ok=True)
    top_video_dest = os.path.join(dest_dir, "facecam_pane.mp4")
    bottom_video_dest = os.path.join(dest_dir, "gameplay_pane.mp4")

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
        "scale=1080:960:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:960,"
        "cas=strength=0.65,"
        "unsharp=3:3:0.35:3:3:0.0,"
        "eq=contrast=1.08:saturation=1.12:gamma=1.02"
    )

    if is_lacy:
        # Verified exact HUD-free and webcam-free crop for Lacy (x=510 completely clears top-left webcam at x=495)
        gp_filter = (
            "crop=960:853:510:220,"
            "scale=1080:960:flags=lanczos,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )
    else:
        gp_filter = (
            "crop=in_w*0.56:in_h*0.82:in_w*0.22:in_h*0.16,"
            "scale=1080:960:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:960,"
            "cas=strength=0.45,"
            "eq=contrast=1.10:saturation=1.18"
        )

    print(f"[remotion:bridge] Pre-rendering high-res 1080x960 facecam intermediate (CRF 14, Lanczos, CAS 0.65, AE grade)...")
    cmd_fc = [
        FFMPEG_BIN, "-y",
        "-i", source_clip_path,
        "-vf", fc_filter,
        "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-pix_fmt", "yuv420p",
        "-an",
        top_video_dest
    ]
    subprocess.run(cmd_fc, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print(f"[remotion:bridge] Pre-rendering high-res 1080x960 gameplay intermediate (CRF 14, Zero HUD leaks, CAS 0.45)...")
    cmd_gp = [
        FFMPEG_BIN, "-y",
        "-i", source_clip_path,
        "-vf", gp_filter,
        "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        bottom_video_dest
    ]
    subprocess.run(cmd_gp, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return "job/facecam_pane.mp4", "job/gameplay_pane.mp4"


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
    style_config: Optional[Dict[str, Any]] = None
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

    # Probe clip details
    probe = probe_media(source_clip_path)
    dur = float(probe.get("duration", 30.0) or 30.0)
    w_src = float(probe.get("width", 1920) or 1920)
    h_src = float(probe.get("height", 1080) or 1080)

    # 1. Copy source video into remotion/public/job/source_clip.mp4
    target_video_name = "source_clip.mp4"
    dest_video_path = os.path.join(REMOTION_JOB_DIR, target_video_name)
    shutil.copy2(source_clip_path, dest_video_path)

    # 2. Setup BGM if present and not disabled
    rel_bgm_src = ""
    if bgm_path and str(bgm_path).lower() != "none" and bgm_volume > 0:
        if os.path.isfile(bgm_path):
            bgm_ext = os.path.splitext(bgm_path)[1].lower() or ".mp3"
            dest_bgm = os.path.join(REMOTION_JOB_DIR, f"bgm{bgm_ext}")
            shutil.copy2(bgm_path, dest_bgm)
            rel_bgm_src = f"job/bgm{bgm_ext}"
        else:
            default_bgm = os.path.join(_REPO_ROOT, "assets", "bgm", "trending_groove.wav")
            if os.path.isfile(default_bgm):
                dest_bgm = os.path.join(REMOTION_JOB_DIR, "bgm.wav")
                shutil.copy2(default_bgm, dest_bgm)
                rel_bgm_src = "job/bgm.wav"
    else:
        # BGM completely disabled (--bgm none)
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
            for c_key, c_val in c_data.items():
                if c_key.lower() in streamer_name.lower() or streamer_name.lower() in c_key.lower():
                    # For IShowSpeed, determine whether mid-left (y >= 350) or top-left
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
        is_lacy=is_lacy
    )

    # 4. Compute gameplayCrop percentages (center crop of 16:9 frame for 1:1 gameplay pane)
    gameplay_crop = {"xPct": 0.22, "yPct": 0.0, "wPct": 0.56, "hPct": 1.0}

    # 5. Process Words & Smart Impacts (GUARD: NO impact before t = 1.0s)
    formatted_words = []
    impacts = []

    # Teaser flash after Frame 0 (at t = 1.25s) only in non-Reach mode
    if dur >= 3.0 and not is_lacy:
        impacts.append({"time": 1.25, "type": "flash_cut"})

    for w_entry in raw_words:
        w_text = w_entry.get("word") or w_entry.get("text") or ""
        w_start = float(w_entry.get("start", 0.0))
        w_end = float(w_entry.get("end", w_start + 0.3))

        if not w_text.strip():
            continue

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

    # 6. Narrator tags: Use Gemini AI director tags if available, else explicit hook_text
    narrator_tags = []
    if ai_director_data and ai_director_data.get("narratorTags"):
        narrator_tags = ai_director_data["narratorTags"]
    elif hook_text and hook_text.strip():
        clean_hook = hook_text.strip().replace("*", "")
        narrator_tags.append({
            "text": clean_hook.upper(),
            "start": 0.5 if is_lacy else 0.0,
            "end": min(3.5 if is_lacy else 3.0, dur)
        })

    # Mandatory on-screen name in electric cyan for Lacy Reach campaign
    if is_lacy:
        context_lower = (source_clip_path + " " + (hook_text or "")).lower()
        if any(k in context_lower for k in ("tiger", "van")):
            clean_tag = "*LACY OPENS THE WRONG VAN*"
        else:
            clean_tag = "*LACY VS GTA 6 ALLIGATOR*"

        has_lacy_opening = any("LACY" in t["text"].upper() and t["start"] <= 1.0 for t in narrator_tags)
        if not has_lacy_opening:
            narrator_tags.insert(0, {
                "text": clean_tag,
                "start": 0.5,
                "end": min(3.5, dur)
            })
        else:
            for t in narrator_tags:
                if "LACY" in t["text"].upper():
                    t["text"] = clean_tag
                    t["start"] = 0.5
                    t["end"] = min(3.5, dur)
                    break

    # 7. Climax Freeze: Use Gemini AI director if available, else heuristic
    if ai_director_data and ai_director_data.get("climaxFreeze"):
        climax_freeze = ai_director_data["climaxFreeze"]
    else:
        climax_freeze = {
            "enabled": dur > 6.0,
            "startTime": round(max(0.0, dur - 1.4), 2),
            "emoji": "💀"
        }

    freeze_start = float(climax_freeze.get("startTime", max(0.0, dur - 1.4)))

    # Stop Sub-Boom Spam: Max 2–3 sub_boom hits across entire Short with min 6.0s cooldown
    scream_peaks = []
    candidates = []
    if peak_sec is not None and peak_sec >= 1.0:
        candidates.append(peak_sec)
    for w in formatted_words:
        if w["style"] == "scream" and w["start"] >= 1.0:
            candidates.append(w["start"])

    for cand in candidates:
        if cand < 1.0 or cand >= (freeze_start - 2.5):
            continue
        if all(abs(cand - sp) >= 6.0 for sp in scream_peaks):
            scream_peaks.append(cand)
            if len(scream_peaks) >= 2:
                break

    for sp in scream_peaks:
        impacts.append({"time": round(sp, 2), "type": "scream_zoom"})

    # Climax freeze sub_boom hit (exactly 1 hit at freeze_start)
    if climax_freeze.get("enabled", False) and freeze_start >= 1.0:
        impacts.append({"time": round(freeze_start, 2), "type": "scream_zoom"})

    # Micro shakes (max 2, >= 5.0s cooldown, clear of sub_booms)
    shake_times = []
    for w in formatted_words:
        if w["style"] == "profanity" and w["start"] >= 1.0:
            if all(abs(w["start"] - st) >= 5.0 for st in shake_times) and all(abs(w["start"] - imp["time"]) >= 1.5 for imp in impacts):
                shake_times.append(w["start"])
                impacts.append({"time": round(w["start"], 2), "type": "micro_shake"})
                if len(shake_times) >= 2:
                    break

    # 8. Dynamic SFX Cues & Millisecond Transient Snapping
    active_sfx_cues = sfx_cues or (ai_director_data.get("sfxCues", []) if ai_director_data else [])
    snapped_cues = snap_sfx_cues_to_transients(active_sfx_cues, source_clip_path)

    # Sync camera shake/zoom impacts from snapped SFX cues
    for cue in snapped_cues:
        ct = cue.get("time", 0.0)
        crole = cue.get("role", "impact")
        if ct >= 1.0:
            if crole in ("impact", "comedy"):
                if not any(abs(imp["time"] - ct) < 1.0 for imp in impacts):
                    impacts.append({"time": round(ct, 2), "type": "scream_zoom"})
            elif crole == "whoosh":
                if not any(abs(imp["time"] - ct) < 1.0 for imp in impacts):
                    impacts.append({"time": round(ct, 2), "type": "flash_cut"})

    # Guard: Filter out any impacts before t = 1.0s
    impacts = [imp for imp in impacts if imp["time"] >= 1.0]
    impacts.sort(key=lambda x: x["time"])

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
        "styleConfig": style_config or {},
        "climaxFreeze": climax_freeze,
        "bgmSrc": rel_bgm_src,
        "bgmVolume": bgm_volume,
        "campaign": campaign,
        "hideLogos": hide_logos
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

    remotion_cli = "npx.cmd"
    concurrency = min(8, os.cpu_count() or 4)
    cmd = [
        remotion_cli,
        "remotion", "render",
        composition_id,
        abs_output_mp4,
        f"--props={abs_manifest_path}",
        "--gl=angle",
        f"--concurrency={concurrency}",
        "--crf=15",
        "--pixel-format=yuv420p",
        "--x264-preset=fast",
        "--jpeg-quality=95"
    ]

    print(f"\n[remotion:render] Executing Remotion render command:\n{' '.join(cmd)}")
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
        print(f"[remotion:render] Error during Remotion render:\n{result.stdout[-1000:]}")
        raise RuntimeError(f"Remotion render failed with exit code {result.returncode}")

    print(f"[remotion:render] Render complete -> {output_mp4}")
    return output_mp4
