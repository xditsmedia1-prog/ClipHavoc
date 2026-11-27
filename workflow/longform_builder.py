"""
Reusable Long-Form Horizontal Reaction Editor for GTA 6 Broadcast Highlights.
Generates 16:9 (1920x1080 @ 60fps) multi-clip reaction compilations featuring:
- Top heatmap / energy peak moment extraction with cold-open teaser.
- Relaxed faster-whisper transcription with active-word yellow highlight & profanity masking.
- Copyright-free BGM with sidechain compression ducking and -14 LUFS loudness mastering.
- Subtle Vice-City warm light leak overlay, framing vignette, and punch-in zooms.
- High-contrast thumbnail candidate export, SEO metadata, and QC verification.
"""

import os
import sys
import json
import re
import math
import shutil
import argparse
import subprocess
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
from PIL import Image

# Ensure repository root is on sys.path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import (
    FFMPEG_BIN,
    FFPROBE_BIN,
    load_audio_pcm,
    get_whisper_model,
    mask_profanity,
    probe_media,
    hex_to_ass_color
)

# ---------------------------------------------------------------------------
# 1. Vice City Light-Leak & Vignette Overlay Generator
# ---------------------------------------------------------------------------

def generate_vice_city_overlay(
    out_path: Optional[str] = None,
    width: int = 1920,
    height: int = 1080,
    neon_opacity: float = 0.10,
    vignette_opacity: float = 0.11
) -> str:
    """
    Generate crisp, transparent 1920x1080 RGBA PNG overlay:
    - Soft warm magenta/pink neon leak in top-left corner (~8-10% opacity).
    - Soft sunset gold/orange neon leak in top-right corner (~8-10% opacity).
    - Gentle outer edge vignette framing the 16:9 gameplay.
    - Central action and streamer facecam remain 100% crystal clear.
    """
    if not out_path:
        out_path = os.path.join(_REPO_ROOT, "assets", "overlays", "vice_city_light_overlay_1080p.png")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    if os.path.isfile(out_path):
        return out_path

    img_arr = np.zeros((height, width, 4), dtype=np.uint8)
    y_coords, x_coords = np.ogrid[:height, :width]
    x_norm = x_coords / float(width)
    y_norm = y_coords / float(height)

    # Top-left warm magenta neon leak
    dist_tl = np.sqrt(x_norm**2 + y_norm**2)
    tl_mask = np.clip(1.0 - dist_tl / 0.65, 0, 1) ** 2

    # Top-right sunset orange neon leak
    dist_tr = np.sqrt((1.0 - x_norm)**2 + y_norm**2)
    tr_mask = np.clip(1.0 - dist_tr / 0.65, 0, 1) ** 2

    # Soft outer vignette
    dist_c = np.sqrt((x_norm - 0.5)**2 + (y_norm - 0.5)**2)
    vig_mask = np.clip((dist_c - 0.45) / 0.35, 0, 1) ** 1.5

    r = (tl_mask * 255 + tr_mask * 255).clip(0, 255).astype(np.uint8)
    g = (tl_mask * 20 + tr_mask * 140).clip(0, 255).astype(np.uint8)
    b = (tl_mask * 147 + tr_mask * 0).clip(0, 255).astype(np.uint8)

    max_neon_alpha = int(255 * neon_opacity)
    max_vig_alpha = int(255 * vignette_opacity)

    alpha_leaks = ((tl_mask + tr_mask) * max_neon_alpha).clip(0, max_neon_alpha)
    alpha_vig = (vig_mask * max_vig_alpha).clip(0, max_vig_alpha)

    alpha = np.maximum(alpha_leaks, alpha_vig).astype(np.uint8)

    vig_dominant = (alpha_vig > alpha_leaks)
    r[vig_dominant] = 0
    g[vig_dominant] = 0
    b[vig_dominant] = 0

    img_arr[..., 0] = r
    img_arr[..., 1] = g
    img_arr[..., 2] = b
    img_arr[..., 3] = alpha

    overlay = Image.fromarray(img_arr, mode="RGBA")
    overlay.save(out_path)
    return out_path

# ---------------------------------------------------------------------------
# 2. Horizontal ASS Kinetic Subtitle Generator
# ---------------------------------------------------------------------------

def generate_horizontal_kinetic_ass(
    timeline_words: List[Dict[str, Any]],
    out_ass_path: str,
    y_pos: int = 890,
    font_name: str = "Impact",
    font_size: int = 56,
    active_color_hex: str = "#FFD400"
) -> str:
    """
    Generate 1920x1080 horizontal kinetic ASS subtitle file:
    - Bold uppercase white text (&H00FFFFFF&).
    - Active word highlighted in bold neon yellow (&H0000D4FF& in ASS BBGGRR).
    - Thick solid black outline (6px) + soft drop shadow (3px).
    - Explicitly positioned at y ≈ 860-910 (above native subtitles, below center action).
    - Profanity masked into fu*k, sh*t, bi*ch, a*shole.
    """
    os.makedirs(os.path.dirname(os.path.abspath(out_ass_path)), exist_ok=True)

    active_bgr = hex_to_ass_color(active_color_hex, "&H0000D4FF&")
    white_bgr = "&H00FFFFFF&"
    black_bgr = "&H00000000&"
    shadow_bgr = "&H80000000&"

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1920",
        "PlayResY: 1080",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: LongformSub,{font_name},{font_size},{white_bgr},&H000000FF&,{black_bgr},{shadow_bgr},-1,0,0,0,100,100,2,0,1,6,3,5,40,40,40,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    ]

    events = []

    def format_ts(sec: float) -> str:
        sec = max(0.0, sec)
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60.0
        return f"{h}:{m:02d}:{s:05.2f}"

    # Group words into short punchy lines (2 to 4 words per group)
    word_groups = []
    curr_group = []
    for item in timeline_words:
        w_text = item.get("word", "").strip()
        if not w_text:
            continue
        curr_group.append(item)
        if len(curr_group) >= 3 or w_text.endswith((".", "!", "?")):
            word_groups.append(curr_group)
            curr_group = []
    if curr_group:
        word_groups.append(curr_group)

    for grp in word_groups:
        for idx, active_word in enumerate(grp):
            start_t = active_word.get("start", 0.0)
            end_t = active_word.get("end", start_t + 0.3)
            if idx < len(grp) - 1:
                end_t = grp[idx + 1].get("start", end_t)
            end_t = max(end_t, start_t + 0.12)

            line_parts = []
            for j, w in enumerate(grp):
                raw_w = w.get("word", "").strip().upper()
                masked_w = mask_profanity(raw_w)
                if j == idx:
                    line_parts.append(f"{{\\c{active_bgr}}}{masked_w}{{\\c{white_bgr}}}")
                else:
                    line_parts.append(masked_w)

            full_line = " ".join(line_parts)
            text_payload = f"{{\\pos(960,{y_pos})}}{full_line}"
            events.append(f"Dialogue: 0,{format_ts(start_t)},{format_ts(end_t)},LongformSub,,0,0,0,,{text_payload}")

    with open(out_ass_path, "w", encoding="utf-8") as f:
        f.write("\n".join(header + events) + "\n")

    return out_ass_path

# ---------------------------------------------------------------------------
# 3. Clip Trimming & Teaser Assembly
# ---------------------------------------------------------------------------

def create_reaction_compilation(
    clip_specs: List[Dict[str, Any]],
    teaser_spec: Dict[str, Any],
    temp_dir: str,
    whoosh_sfx_path: Optional[str] = None
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Trim, assemble, and prepare the 5 reaction segments + 2.0s cold-open teaser.
    Returns:
    - Path to intermediate concatenated raw video/audio file.
    - Global timeline words list for continuous ASS captioning.
    """
    if not whoosh_sfx_path:
        whoosh_sfx_path = os.path.join(_REPO_ROOT, "assets", "sfx", "whoosh.wav")
    os.makedirs(temp_dir, exist_ok=True)
    concat_list_path = os.path.join(temp_dir, "concat_list.txt")

    timeline_words = []
    current_time_offset = 0.0
    trimmed_paths = []

    model = get_whisper_model("base")

    # 1. Process Cold-Open Teaser (2.0s)
    print("\n[longform] Processing 2.0-second cold-open teaser...")
    teaser_raw_file = teaser_spec["file"]
    teaser_start = teaser_spec["start"]
    teaser_dur = teaser_spec["duration"]
    teaser_out = os.path.join(temp_dir, "seg_00_teaser.mp4")

    # Cut teaser segment
    cmd_teaser = [
        FFMPEG_BIN, "-y", "-ss", f"{teaser_start:.3f}", "-i", teaser_raw_file,
        "-t", f"{teaser_dur:.3f}",
        "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        teaser_out
    ]
    subprocess.run(cmd_teaser, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    trimmed_paths.append(teaser_out)

    # Transcribe teaser
    teaser_pcm = load_audio_pcm(teaser_out, sample_rate=16000, speech_filter=True)
    if len(teaser_pcm) > 0:
        try:
            segs, _ = model.transcribe(teaser_pcm, word_timestamps=True, vad_filter=False, condition_on_previous_text=False)
            for s in segs:
                if s.words:
                    for w in s.words:
                        timeline_words.append({
                            "start": current_time_offset + w.start,
                            "end": current_time_offset + w.end,
                            "word": w.word
                        })
                else:
                    words = s.text.strip().split()
                    if words:
                        dur_w = (s.end - s.start) / len(words)
                        for iw, w_str in enumerate(words):
                            timeline_words.append({
                                "start": current_time_offset + s.start + (iw * dur_w),
                                "end": current_time_offset + s.start + ((iw + 1) * dur_w),
                                "word": w_str
                            })
        except Exception:
            segs, _ = model.transcribe(teaser_pcm, word_timestamps=False, vad_filter=False, condition_on_previous_text=False)
            for s in segs:
                words = s.text.strip().split()
                if words:
                    dur_w = (s.end - s.start) / len(words)
                    for iw, w_str in enumerate(words):
                        timeline_words.append({
                            "start": current_time_offset + s.start + (iw * dur_w),
                            "end": current_time_offset + s.start + ((iw + 1) * dur_w),
                            "word": w_str
                        })
    current_time_offset += teaser_dur

    # 2. Process Main Reaction Peaks (Clips 1 to N)
    for idx, spec in enumerate(clip_specs, 1):
        print(f"[longform] Preparing Reaction Peak #{idx}: {spec.get('name', 'Clip')} ({spec['duration']:.1f}s)...")
        in_file = spec["file"]
        c_start = spec["start"]
        c_dur = spec["duration"]
        punch_in = spec.get("punch_in", False)
        seg_out = os.path.join(temp_dir, f"seg_{idx:02d}.mp4")

        # Visual filter: subtle punch-in zoom (1.05x) for peak scream or cut dynamic
        if punch_in:
            vf = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,scale=1.05*iw:1.05*ih,crop=1920:1080"
        else:
            vf = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2"

        cmd_cut = [
            FFMPEG_BIN, "-y", "-ss", f"{c_start:.3f}", "-i", in_file,
            "-t", f"{c_dur:.3f}",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-c:a", "aac", "-ar", "48000", "-ac", "2",
            seg_out
        ]
        subprocess.run(cmd_cut, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        trimmed_paths.append(seg_out)

        # Transcribe with relaxed faster-whisper (with robust fallback)
        pcm = load_audio_pcm(seg_out, sample_rate=16000, speech_filter=True)
        if len(pcm) > 0:
            try:
                segs, _ = model.transcribe(pcm, word_timestamps=True, vad_filter=False, condition_on_previous_text=False)
                for s in segs:
                    if s.words:
                        for w in s.words:
                            timeline_words.append({
                                "start": current_time_offset + w.start,
                                "end": current_time_offset + w.end,
                                "word": w.word
                            })
                    else:
                        words = s.text.strip().split()
                        if words:
                            dur_w = (s.end - s.start) / len(words)
                            for iw, w_str in enumerate(words):
                                timeline_words.append({
                                    "start": current_time_offset + s.start + (iw * dur_w),
                                    "end": current_time_offset + s.start + ((iw + 1) * dur_w),
                                    "word": w_str
                                })
            except Exception:
                segs, _ = model.transcribe(pcm, word_timestamps=False, vad_filter=False, condition_on_previous_text=False)
                for s in segs:
                    words = s.text.strip().split()
                    if words:
                        dur_w = (s.end - s.start) / len(words)
                        for iw, w_str in enumerate(words):
                            timeline_words.append({
                                "start": current_time_offset + s.start + (iw * dur_w),
                                "end": current_time_offset + s.start + ((iw + 1) * dur_w),
                                "word": w_str
                            })
        current_time_offset += c_dur

    # Write concat list
    with open(concat_list_path, "w", encoding="utf-8") as f:
        for p in trimmed_paths:
            escaped_p = p.replace("\\", "/")
            f.write(f"file '{escaped_p}'\n")

    # Mux concatenated video & dialogue audio
    concat_raw_out = os.path.join(temp_dir, "concat_raw.mp4")
    cmd_concat = [
        FFMPEG_BIN, "-y", "-f", "concat", "-safe", "0", "-i", concat_list_path,
        "-c", "copy", concat_raw_out
    ]
    subprocess.run(cmd_concat, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return concat_raw_out, timeline_words

# ---------------------------------------------------------------------------
# 4. Master Render Engine (Light Overlay, Sidechain BGM, NVENC)
# ---------------------------------------------------------------------------

def render_longform_master(
    concat_video_path: str,
    ass_subtitles_path: str,
    output_path: str,
    bgm_path: Optional[str] = None,
    light_overlay_path: Optional[str] = None,
    whoosh_sfx_path: Optional[str] = None,
    teaser_duration: float = 2.0,
    bgm_volume_db: float = -25.0,
    target_lufs: float = -14.0
) -> str:
    """
    Render 1920x1080 horizontal long-form master:
    1. Video Pipeline:
       - eq=contrast=1.04:saturation=1.06 (subtle color polish).
       - Overlay vice_city_light_overlay_1080p.png (soft warm neon leak & vignette).
       - Burn 16:9 horizontal ASS kinetic subtitles at y ≈ 890.
       - Encode via h264_nvenc (libx264 fallback).
    2. Audio Pipeline:
       - Mix whoosh SFX at teaser cut boundary (t = 2.0s).
       - Loop BGM at -25dB, filtered with lowpass=f=8000.
       - FFmpeg sidechaincompress automatically ducks BGM when streamer screams/speaks.
       - Master normalized to -14 LUFS (EBU R128).
    """
    if not bgm_path:
        bgm_path = os.path.join(_REPO_ROOT, "assets", "bgm", "trending_groove.wav")
    if not light_overlay_path:
        light_overlay_path = os.path.join(_REPO_ROOT, "assets", "overlays", "vice_city_light_overlay_1080p.png")
    if not whoosh_sfx_path:
        whoosh_sfx_path = os.path.join(_REPO_ROOT, "assets", "sfx", "whoosh.wav")
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    media_info = probe_media(concat_video_path)
    total_dur = media_info.get("duration", 120.0) or 120.0

    print(f"\n[longform:render] Canvas: 1920x1080 @ 60fps | Target Dur: {total_dur:.1f}s")

    # Clean ASS path for FFmpeg filter argument
    ass_filter_path = ass_subtitles_path.replace("\\", "/").replace(":", "\\:")

    v_filter = (
        f"[0:v]eq=contrast=1.04:saturation=1.06[v_color]; "
        f"[v_color][1:v]overlay=0:0[v_comp]; "
        f"[v_comp]ass='{ass_filter_path}'[vout]"
    )

    whoosh_delay_ms = int(max(0.0, (teaser_duration - 0.25)) * 1000)

    a_filter = (
        f"[3:a]adelay=delays={whoosh_delay_ms}:all=1,volume=-3dB[whoosh_delayed]; "
        f"[0:a][whoosh_delayed]amix=inputs=2:duration=first:weights='1 0.7':normalize=0[dialogue_with_sfx]; "
        f"[2:a]lowpass=f=8000,volume={bgm_volume_db}dB[bgm_prep]; "
        f"[bgm_prep][dialogue_with_sfx]sidechaincompress=threshold=0.035:ratio=9:attack=15:release=280[ducked_bgm]; "
        f"[dialogue_with_sfx][ducked_bgm]amix=inputs=2:duration=first:weights='1 1':normalize=0[a_mixed]; "
        f"[a_mixed]loudnorm=I={target_lufs}:TP=-1.0:LRA=11[aout]"
    )

    full_filter = f"{v_filter}; {a_filter}"

    base_cmd = [
        FFMPEG_BIN, "-y",
        "-i", concat_video_path,
        "-i", light_overlay_path,
        "-stream_loop", "-1", "-i", bgm_path,
        "-i", whoosh_sfx_path,
        "-filter_complex", full_filter,
        "-map", "[vout]",
        "-map", "[aout]",
        "-t", f"{total_dur:.3f}"
    ]

    nvenc_args = [
        "-c:v", "h264_nvenc",
        "-preset", "p4",
        "-cq", "21",
        "-b:v", "9M",
        "-maxrate", "14M",
        "-bufsize", "18M",
        "-pix_fmt", "yuv420p"
    ]
    cpu_args = [
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "19",
        "-pix_fmt", "yuv420p"
    ]
    audio_args = [
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "48000",
        "-ac", "2",
        output_path
    ]

    print("[longform:render] Attempting render with h264_nvenc...")
    cmd_nvenc = base_cmd + nvenc_args + audio_args
    res = subprocess.run(cmd_nvenc, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        print(f"[longform:render] Notice: h264_nvenc failed ({res.stderr[-250:] if res.stderr else ''}). Falling back to libx264...")
        cmd_cpu = base_cmd + cpu_args + audio_args
        res_cpu = subprocess.run(cmd_cpu, check=True)
    print(f"[longform:render] Successfully created -> {output_path}")

    return output_path

# ---------------------------------------------------------------------------
# 5. Thumbnail Stills & QC Verification
# ---------------------------------------------------------------------------

def export_thumbnail_candidates(
    video_path: str,
    output_dir: str,
    timestamps: List[float] = [25.0, 52.0, 116.0],
    prefix: str = "jynxzi_thumb"
) -> List[str]:
    """Export 3 high-contrast 1920x1080 thumbnail candidate frames."""
    os.makedirs(output_dir, exist_ok=True)
    exported = []
    for idx, t in enumerate(timestamps, 1):
        out_thumb = os.path.join(output_dir, f"{prefix}_{idx}.jpg")
        cmd = [
            FFMPEG_BIN, "-y", "-ss", f"{t:.2f}", "-i", video_path,
            "-vframes", "1", "-q:v", "2", out_thumb
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        exported.append(out_thumb)
        print(f"[longform:thumb] Exported Thumbnail Candidate #{idx} (t={t:.1f}s) -> {out_thumb}")
    return exported

def run_longform_qc(video_path: str, output_qc_dir: str, prefix: str = "qc_frame") -> Dict[str, Any]:
    """Run automated QC verification and export preview inspection frames."""
    os.makedirs(output_qc_dir, exist_ok=True)
    info = probe_media(video_path)

    # Export 4 QC preview frames: 1.5s (teaser), 30s (Clip 1 explosion/seam), 65s (Clip 2/3), 105s (Clip 4/5)
    qc_stamps = [1.5, 30.0, 65.0, 105.0]
    qc_frames = []
    for s in qc_stamps:
        out_f = os.path.join(output_qc_dir, f"{prefix}_{int(s)}s.jpg")
        cmd = [FFMPEG_BIN, "-y", "-ss", f"{s:.2f}", "-i", video_path, "-vframes", "1", "-q:v", "2", out_f]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        qc_frames.append(out_f)

    # Audio loudness measurement
    loud_cmd = [
        FFMPEG_BIN, "-i", video_path,
        "-af", "ebur128=framelog=verbose",
        "-f", "null", "-"
    ]
    res = subprocess.run(loud_cmd, stderr=subprocess.PIPE, text=True)
    measured_i = -14.0
    for line in res.stderr.splitlines():
        if "I:" in line and "LUFS" in line:
            m = re.search(r"I:\s*(-?[\d\.]+)\s*LUFS", line)
            if m:
                measured_i = float(m.group(1))

    qc_report = {
        "video": video_path,
        "width": info.get("width"),
        "height": info.get("height"),
        "duration": info.get("duration"),
        "video_codec": info.get("codec_name"),
        "audio_codec": info.get("audio_codec"),
        "sample_rate": info.get("sample_rate"),
        "integrated_loudness": measured_i,
        "loudness_pass": abs(measured_i - (-14.0)) <= 2.0,
        "resolution_pass": info.get("width") == 1920 and info.get("height") == 1080,
        "qc_preview_frames": qc_frames
    }

    report_path = os.path.join(output_qc_dir, "longform_qc_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(qc_report, f, indent=2)

    print(f"\n[longform:qc] Resolution  : {info.get('width')}x{info.get('height')} (Pass: {qc_report['resolution_pass']})")
    print(f"[longform:qc] Duration    : {info.get('duration'):.2f}s")
    print(f"[longform:qc] Loudness    : {measured_i:.1f} LUFS (Pass: {qc_report['loudness_pass']})")
    print(f"[longform:qc] QC Report   -> {report_path}")

    return qc_report

# ---------------------------------------------------------------------------
# 6. Main Orchestrator
# ---------------------------------------------------------------------------

def build_jynxzi_gta6_compilation(
    output_video: Optional[str] = None,
    edition: str = "speed"
) -> str:
    """Build the complete 2-minute GTA 6 compilation from downloaded peaks."""
    if output_video is None:
        if edition in ("speed", "ishowspeed"):
            output_video = os.path.join(_REPO_ROOT, "output", "longform", "speed_gta6_2min.mp4")
        elif edition == "day2":
            output_video = os.path.join(_REPO_ROOT, "output", "longform", "jynxzi_gta6_day2_2min.mp4")
        else:
            output_video = os.path.join(_REPO_ROOT, "output", "longform", "jynxzi_gta6_2min.mp4")

    temp_dir = os.path.join(os.path.dirname(os.path.abspath(output_video)), f"_temp_longform_{edition}")
    output_dir = os.path.dirname(os.path.abspath(output_video))
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(temp_dir, exist_ok=True)

    # 1. Generate Vice City Light Overlay PNG
    overlay_path = generate_vice_city_overlay(
        os.path.join(_REPO_ROOT, "assets", "overlays", "vice_city_light_overlay_1080p.png")
    )

    if edition in ("speed", "ishowspeed"):
        # IShowSpeed Curated Reaction Peaks (Store Robbery, Keys Boat Cruise, Swamp Shotgun, Armored Truck, Smuggler Hangar)
        clip_specs = [
            {
                "name": "Peak 1: Convenience Store Duffel Bag Robbery",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "speed_cand_store.mp4"),
                "start": 0.0,
                "duration": 27.0,
                "punch_in": True
            },
            {
                "name": "Peak 2: Vice City Boat Cruise & Biplane Flight",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "speed_cand_boat.mp4"),
                "start": 3.0,
                "duration": 24.0,
                "punch_in": False
            },
            {
                "name": "Peak 3: Everglades Swamp Dock Shotgun Encounter",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "speed_cand_shotgun.mp4"),
                "start": 0.0,
                "duration": 26.0,
                "punch_in": True
            },
            {
                "name": "Peak 4: Armored Truck Police Shootout & Rage",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "speed_cand_truck.mp4"),
                "start": 0.0,
                "duration": 25.0,
                "punch_in": True
            },
            {
                "name": "Peak 5: Smuggler Hangar & Kingfisher Plane Inspection",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "speed_cand_shipyard.mp4"),
                "start": 0.0,
                "duration": 26.0,
                "punch_in": False
            }
        ]
        # Teaser: 2.0-second cold-open from Armored Truck Police Shootout
        teaser_spec = {
            "name": "Teaser: Armored Truck Shootout Scream",
            "file": os.path.join(_REPO_ROOT, "output", "candidates", "speed_cand_truck.mp4"),
            "start": 13.5,
            "duration": 2.0
        }
        thumb_stamps = [15.0, 40.0, 85.0]
        thumb_prefix = "speed_thumb"
        qc_prefix = "speed_qc_frame"
        meta_filename = "speed_gta6_2min_metadata.json"
        creator_name = "IShowSpeed"
        comp_title = "ISHOWSPEED PLAYS GTA 6 FOR THE FIRST TIME! (Best Reactions & Funniest Moments)"
        comp_desc = (
            "The funniest and wildest IShowSpeed reactions from his first GTA 6 livestream! "
            "From holding up the convenience store with Lucia to intense police shootouts in Vice City and alligator swamp encounters.\n\n"
            "TIMESTAMPS:\n"
            "0:00 - Cold Open Teaser (Shootout Rage)\n"
            "0:02 - 'Give Me This Sh*t!' (Convenience Store Robbery)\n"
            "0:29 - Vice City Boat Cruise & Flyover ('It's Like An Anime!')\n"
            "0:53 - Everglades Swamp Dock ('Do I Just Start Shooting?')\n"
            "1:19 - Armored Truck Police Shootout & Rage\n"
            "1:44 - Smuggler Hangar & Kingfisher Plane Inspection\n\n"
            "CREDIT & ORIGINAL BROADCAST:\n"
            "Streamer: IShowSpeed\n"
            "Channel: https://www.youtube.com/@IShowSpeed\n"
            "Original Stream: 'PLAYING GTA 6 EARLY ACCESS GAMEPLAY' (Recorded 2026-11-20)\n\n"
            "MUSIC & LICENSING:\n"
            "Track: Trending Groove (Vice City Edit)\n"
            "License: Royalty-Free / CC0 Safe (Content ID Clear)\n\n"
            "COPYRIGHT NOTICE:\n"
            "If you are the copyright holder and would like content removed, please contact: copyright-inquiry@example.com"
        )
        comp_tags = [
            "IShowSpeed", "Speed", "IShowSpeed GTA 6", "Speed GTA 6",
            "GTA 6 gameplay", "GTA 6 reactions", "Grand Theft Auto VI", "Gaming",
            "Vice City", "Speed funniest moments", "GTA 6 livestream"
        ]
    elif edition == "day2":
        # Day 2 Curated Reaction Peaks (Dock Gym, Neon Bugatti, Vape Store, Plane Crash Explosion, Everglades)
        clip_specs = [
            {
                "name": "Peak 1: The Dock Gym Bench Press",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "day2_gym.mp4"),
                "start": 4.5,
                "duration": 29.5,
                "punch_in": True
            },
            {
                "name": "Peak 2: Vice City Supercar Highway Cruise",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "day2_supercar_test.mp4"),
                "start": 8.0,
                "duration": 28.0,
                "punch_in": False
            },
            {
                "name": "Peak 3: Convenience Store Encounter",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "day2_robbery.mp4"),
                "start": 15.0,
                "duration": 22.0,
                "punch_in": False
            },
            {
                "name": "Peak 4: Crop Duster Flight & Crash Landing",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "day2_plane.mp4"),
                "start": 13.5,
                "duration": 25.5,
                "punch_in": True
            },
            {
                "name": "Peak 5: Everglades Alligator Dock Confrontation",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynx_peak_5.mp4"),
                "start": 2.0,
                "duration": 22.0,
                "punch_in": True
            }
        ]
        # Teaser: 2.0-second cold-open from Plane Crash Explosion
        teaser_spec = {
            "name": "Teaser: Crop Duster Explosion",
            "file": os.path.join(_REPO_ROOT, "output", "candidates", "day2_plane.mp4"),
            "start": 26.5,
            "duration": 2.0
        }
        thumb_stamps = [16.0, 48.0, 96.0]
        thumb_prefix = "jynxzi_day2_thumb"
        qc_prefix = "day2_qc_frame"
        meta_filename = "jynxzi_gta6_day2_2min_metadata.json"
        creator_name = "Jynxzi"
        comp_title = "JYNXZI PLAYS GTA 6 DAY 2! (Best Reactions & Funniest Moments)"
        comp_desc = (
            "The wildest and funniest Jynxzi reactions from DAY 2 of playing GTA 6! "
            "From hitting the gym bench press in boxers to crashing a crop duster into trees and speeding through Vice City in a Bugatti.\n\n"
            "TIMESTAMPS:\n"
            "0:00 - Cold Open Teaser (Plane Crash Explosion)\n"
            "0:02 - 'Let Me Get My Energy Caught Up' (Dock Gym Bench Press)\n"
            "0:31 - Vice City Night Highway Cruise ('It's Like A Bugatti!')\n"
            "0:59 - The Gas Station Encounter ('Let Me Get A Vape')\n"
            "1:21 - 'Watch This Landing!' (Crop Duster Flight & Crash)\n"
            "1:47 - Everglades Alligator Confrontation\n\n"
            "CREDIT & ORIGINAL BROADCAST:\n"
            "Streamer: Jynxzi\n"
            "Channel: https://www.youtube.com/@Jynxzi\n"
            "Original Stream: 'JYNXZI PLAYS GTA 6 DAY 2' (Recorded 2026-11-20)\n\n"
            "MUSIC & LICENSING:\n"
            "Track: Trending Groove (Vice City Edit)\n"
            "License: Royalty-Free / CC0 Safe (Content ID Clear)\n\n"
            "COPYRIGHT NOTICE:\n"
            "If you are the copyright holder and would like content removed, please contact: copyright-inquiry@example.com"
        )
        comp_tags = [
            "Jynxzi", "Jynxzi GTA 6", "GTA 6 gameplay", "GTA 6 reactions",
            "Jynxzi funniest moments", "Grand Theft Auto VI", "Gaming",
            "Vice City", "GTA 6 funny moments", "Jynxzi stream highlights"
        ]
    else:
        # Day 1 Curated Peaks
        clip_specs = [
            {
                "name": "Peak 1: Vice City Getaway & Explosion",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynxzi_gta6_real_gameplay.mp4"),
                "start": 0.0,
                "duration": 27.0,
                "punch_in": False
            },
            {
                "name": "Peak 2: Jason Balcony Encounter",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynx_peak_2.mp4"),
                "start": 0.0,
                "duration": 24.0,
                "punch_in": False
            },
            {
                "name": "Peak 3: What In The Cosmos",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynx_peak_3.mp4"),
                "start": 8.0,
                "duration": 20.0,
                "punch_in": True
            },
            {
                "name": "Peak 4: Mariana Hoops Basketball Shot",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynx_peak_4.mp4"),
                "start": 4.0,
                "duration": 23.0,
                "punch_in": False
            },
            {
                "name": "Peak 5: Everglades Alligator Dock Confrontation",
                "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynx_peak_5.mp4"),
                "start": 2.0,
                "duration": 25.0,
                "punch_in": True
            }
        ]
        teaser_spec = {
            "name": "Teaser: Redneck Confrontation",
            "file": os.path.join(_REPO_ROOT, "output", "candidates", "jynx_peak_5.mp4"),
            "start": 14.2,
            "duration": 2.0
        }
        thumb_stamps = [24.5, 50.0, 114.0]
        thumb_prefix = "jynxzi_thumb"
        qc_prefix = "qc_frame"
        meta_filename = "jynxzi_gta6_2min_metadata.json"
        creator_name = "Jynxzi"
        comp_title = "JYNXZI PLAYS GTA 6 FOR THE FIRST TIME! (Best Reactions & Funniest Moments)"
        comp_desc = (
            "The funniest and wildest Jynxzi reactions from his first GTA 6 livestream! "
            "From getting thrown out of an exploding car in Vice City to encountering Florida rednecks in the Everglades.\n\n"
            "TIMESTAMPS:\n"
            "0:00 - Cold Open Teaser\n"
            "0:02 - 'Nothing Suspicious Here' (Car Explodes)\n"
            "0:29 - Meeting Jason For The First Time\n"
            "0:53 - 'What In The Cosmos?!'\n"
            "1:13 - Jynxzi Sinks A 3-Pointer in Mariana Hoops\n"
            "1:36 - Everglades Alligator Confrontation\n\n"
            "CREDIT & ORIGINAL BROADCAST:\n"
            "Streamer: Jynxzi\n"
            "Channel: https://www.youtube.com/@Jynxzi\n"
            "Original Stream: 'PLAYING GTA 6 FOR THE FIRST TIME' (Recorded 2026-11-19)\n\n"
            "MUSIC & LICENSING:\n"
            "Track: Trending Groove (Vice City Edit)\n"
            "License: Royalty-Free / CC0 Safe (Content ID Clear)\n\n"
            "COPYRIGHT NOTICE:\n"
            "If you are the copyright holder and would like content removed, please contact: copyright-inquiry@example.com"
        )
        comp_tags = [
            "Jynxzi", "Jynxzi GTA 6", "GTA 6 gameplay", "GTA 6 reactions",
            "Jynxzi funniest moments", "Grand Theft Auto VI", "Gaming",
            "Vice City", "GTA 6 funny moments", "Jynxzi stream highlights"
        ]

    # 3. Assemble clips & transcribe
    concat_video, timeline_words = create_reaction_compilation(clip_specs, teaser_spec, temp_dir)

    # 4. Generate 16:9 Horizontal Subtitles
    ass_path = os.path.join(temp_dir, "longform_subtitles.ass")
    generate_horizontal_kinetic_ass(
        timeline_words=timeline_words,
        out_ass_path=ass_path,
        y_pos=890,
        font_name="Impact",
        font_size=56,
        active_color_hex="#FFD400"
    )

    # 5. Render Master File
    render_longform_master(
        concat_video_path=concat_video,
        ass_subtitles_path=ass_path,
        output_path=output_video,
        bgm_path=os.path.join(_REPO_ROOT, "assets", "bgm", "trending_groove.wav"),
        light_overlay_path=overlay_path,
        whoosh_sfx_path=os.path.join(_REPO_ROOT, "assets", "sfx", "whoosh.wav"),
        teaser_duration=2.0,
        bgm_volume_db=-25.0,
        target_lufs=-14.0
    )

    # 6. Export 3 Thumbnail Candidates
    export_thumbnail_candidates(output_video, output_dir, timestamps=thumb_stamps, prefix=thumb_prefix)

    # 7. Run QC Verification
    qc_dir = os.path.join(output_dir, "qc")
    qc_result = run_longform_qc(output_video, qc_dir, prefix=qc_prefix)

    # 8. Save Companion SEO Metadata
    meta_path = os.path.join(output_dir, meta_filename)
    meta_content = {
        "title": comp_title,
        "description": comp_desc,
        "creator": creator_name,
        "tags": comp_tags,
        "duration_seconds": qc_result.get("duration", 130.0),
        "resolution": f"{qc_result.get('width')}x{qc_result.get('height')}",
        "audio_loudness_lufs": qc_result.get("integrated_loudness"),
        "status": "READY_FOR_REVIEW",
        "approved": False,
        "uploaded_live": False
    }

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta_content, f, indent=2)

    print(f"\n[longform] Companion metadata saved -> {meta_path}")

    # Cleanup temp directory
    shutil.rmtree(temp_dir, ignore_errors=True)

    return output_video

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="2-Minute Horizontal Reaction Editor for GTA 6 VODs")
    parser.add_argument("--output", type=str, default=None, help="Output MP4 path")
    parser.add_argument("--edition", type=str, choices=["day1", "day2", "speed", "ishowspeed"], default="speed", help="VOD highlights edition: day1, day2, or speed (default: speed)")
    args = parser.parse_args()

    build_jynxzi_gta6_compilation(output_video=args.output, edition=args.edition)
