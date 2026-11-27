"""
Production Viral Short Creation Pipeline (Anti-Blur Layouts & Decoupled Credits).
Converts long-form gaming broadcasts and VODs into 1080x1920 vertical shorts.

Visual Styles (profiles/styles/):
1. 'viral_split_topcam': 36/64 Top Facecam (1080x680, unsharp filtered) + Bottom Gameplay (1080x1240),
   zero neon divider bar, white rounded hook pill (0.0s-3.5s) at y=810, ASS captions at y=615.
2. 'viral_box_hook': Pure #000000 canvas, centered 1080x1040 gameplay box (y=440-1480)
   preserving native corner facecam, persistent 2-line top headline (white + red #FF3B30) at y=320,
   minimal ASS captions at y=1370.
3. 'viral_gameplay_fill': Full-screen 1080x1920 center gameplay crop (zero facecam blur)
   with safe-zone ASS captions at y=1420.

Creator Credits (profiles/credits/):
- 'none': Default clean export (zero headers, zero CTAs, zero watermarks).
- 'kai_cenat': End-only CTA in final 6-8s inside cross-platform safe zones (y=1450).
- Inline overrides: --credit-handle and --credit-cta.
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
import shutil
import argparse
import subprocess
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from workflow.media_utils import (
    FFMPEG_BIN,
    FFPROBE_BIN,
    get_whisper_model,
    load_audio_pcm,
    probe_media,
    load_style,
    load_credit,
    load_profile,
    hex_to_ass_color,
    format_ass_time,
    mask_profanity,
    devanagari_to_hinglish,
    register_nvidia_dlls,
    capture_youtube_stream,
    download_youtube_audio,
    download_youtube_video_slice,
    is_youtube_url
)
from workflow.gemini_director import (
    direct_short_ai,
    apply_ai_director_to_words,
    is_ai_enabled
)
from workflow.style_registry import (
    load_preset,
    validate_overrides,
    apply_overrides_to_preset,
    apply_style_prompt_ai
)
from workflow.layout_ranges import (
    build_default_layout_ranges,
    remap,
    source_already_fits
)
from workflow.sfx_scanner import scan_sfx_catalog, sync_sfx_to_remotion
from workflow.dead_air_cutter import trim_dead_air
from workflow.remotion_bridge import (
    build_clip_manifest,
    render_with_remotion,
    render_still_review_sheet
)

# ---------------------------------------------------------------------------
# Dynamic Streamer Facecam Detector (Cross-Streamer Auto Crop)
# ---------------------------------------------------------------------------

def _resolve_default_haarcascade() -> str:
    """Resolve Haar cascade path from OpenCV package data with repo-relative fallback."""
    try:
        if hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
            pkg_cand = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            if os.path.isfile(pkg_cand):
                return pkg_cand
    except Exception:
        pass
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(repo_root, "assets", "haarcascade_frontalface_default.xml")


def detect_streamer_facecam_crop(
    video_path: str,
    target_aspect: float = 1.40625,
    cascade_path: Optional[str] = None,
) -> Optional[List[int]]:
    """
    Dynamically scan video keyframes using Haar Cascade to detect the streamer's
    facecam location on any source frame (1080p, 1440p, 4K) and compute an optimal headroom-safe 1.406 crop [y1, y2, x1, x2].
    Uses FFmpeg frame extraction for 100% universal codec compatibility (AV1, VP9, HEVC, H.264).
    """
    eff_cascade = cascade_path or _resolve_default_haarcascade()
    if not os.path.isfile(eff_cascade) or not os.path.isfile(video_path):
        return None

    face_cascade = cv2.CascadeClassifier(eff_cascade)
    if face_cascade.empty():
        return None

    media_info = probe_media(video_path)
    total_dur = media_info.get("duration", 30.0) or 30.0
    w_frame = media_info.get("width", 1920) or 1920
    h_frame = media_info.get("height", 1080) or 1080
    sample_times = np.linspace(min(1.0, total_dur * 0.05), max(2.0, total_dur * 0.95), num=8)

    temp_dir = os.path.join(os.path.dirname(os.path.abspath(video_path)), "_temp_face")
    os.makedirs(temp_dir, exist_ok=True)
    detected_boxes = []

    try:
        for idx, t in enumerate(sample_times):
            frame_p = os.path.join(temp_dir, f"sample_{idx:02d}.jpg")
            ff_c = [
                FFMPEG_BIN, "-y", "-ss", f"{t:.2f}", "-i", video_path,
                "-vframes", "1", "-update", "1", frame_p
            ]
            subprocess.run(ff_c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
            if os.path.isfile(frame_p):
                img = cv2.imread(frame_p)
                if img is not None:
                    h_frame, w_frame = img.shape[:2]
                    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(50, 50))
                    for (x, y, fw, fh) in faces:
                        detected_boxes.append((x, y, fw, fh))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    if not detected_boxes:
        return None

    quads = {'BL': [], 'BR': [], 'TL': [], 'TR': [], 'C': []}
    for b in detected_boxes:
        x, y, fw, fh = b
        cx, cy = x + fw / 2.0, y + fh / 2.0
        if cx < w_frame * 0.5 and cy >= h_frame * 0.45:
            quads['BL'].append(b)
        elif cx >= w_frame * 0.5 and cy >= h_frame * 0.45:
            quads['BR'].append(b)
        elif cx < w_frame * 0.5 and cy < h_frame * 0.45:
            quads['TL'].append(b)
        elif cx >= w_frame * 0.5 and cy < h_frame * 0.45:
            quads['TR'].append(b)
        else:
            quads['C'].append(b)

    best_quad = max(quads.keys(), key=lambda k: len(quads[k]))
    cluster = quads[best_quad]
    if len(cluster) < 2:
        cluster = detected_boxes

    avg_x = float(np.mean([b[0] for b in cluster]))
    avg_y = float(np.mean([b[1] for b in cluster]))
    avg_w = float(np.mean([b[2] for b in cluster]))
    avg_h = float(np.mean([b[3] for b in cluster]))
    center_x = avg_x + avg_w / 2.0

    target_ch = int(avg_h * 2.2)
    target_ch = max(380, min(520, target_ch))
    target_cw = int(target_ch * target_aspect)

    # For bottom-quadrant streamer facecams (BL, BR), the face is near the top of their camera box
    # with chest/shoulders below. Use tighter headroom (0.45 * avg_h) to avoid capturing in-game banners/notifications above.
    headroom_mult = 0.45 if best_quad in ['BL', 'BR'] else 0.75
    top_y = max(0, int(avg_y - (avg_h * headroom_mult)))
    bottom_y = min(h_frame, top_y + target_ch)
    if bottom_y == h_frame:
        top_y = max(0, bottom_y - target_ch)

    left_x = max(0, int(center_x - (target_cw / 2.0)))
    right_x = min(w_frame, left_x + target_cw)
    if right_x == w_frame:
        left_x = max(0, right_x - target_cw)
    if right_x > w_frame:
        right_x = w_frame
        left_x = max(0, right_x - target_cw)

    crop = [top_y, bottom_y, left_x, right_x]
    print(f"[pipeline:facecam] Dynamically detected streamer facecam in quadrant {best_quad}: face=({int(avg_x)},{int(avg_y)},{int(avg_w)}x{int(avg_h)}) -> crop={crop} ({crop[3]-crop[2]}x{crop[1]-crop[0]})")
    return crop

# ---------------------------------------------------------------------------
# Auto-Style Decision Heuristic (Anti-Blur Resolution Gate)
# ---------------------------------------------------------------------------

def resolve_auto_style(
    input_media: str,
    requested_style: str,
    facecam_crop: Optional[List[int]] = None
) -> Tuple[str, str]:
    """
    Select optimal visual style when --style auto is requested:
    - 'viral_split_topcam': Primary layout whenever a streamer facecam is detected (width >= 180px).
    - 'viral_box_hook' / 'viral_gameplay_fill': Only if NO facecam exists on the stream.
    """
    if requested_style and requested_style != "auto":
        return requested_style, f"Explicitly chosen by user: {requested_style}"

    # 1. Evaluate explicitly provided facecam crop
    if facecam_crop and len(facecam_crop) == 4:
        y1, y2, x1, x2 = facecam_crop
        cw = abs(x2 - x1)
        if cw >= 180:
            reason = f"Streamer facecam detected ({cw}px >= 180px); using 40/60 viral_split_topcam layout."
            return "viral_split_topcam", reason

    # 2. Check default viral_split_topcam profile for configured facecam crop
    try:
        split_cfg = load_style("viral_split_topcam")
        def_crop = split_cfg.get("facecam_crop")
        if def_crop and len(def_crop) == 4:
            y1, y2, x1, x2 = def_crop
            cw = abs(x2 - x1)
            if cw >= 180:
                reason = f"Streamer facecam detected ({cw}px >= 180px); using 40/60 viral_split_topcam layout."
                return "viral_split_topcam", reason
    except Exception:
        pass

    reason = "No streamer facecam detected; maximizing full 1080x1920 vertical gameplay."
    return "viral_gameplay_fill", reason

# ---------------------------------------------------------------------------
# Hook Card PNG & Viral Metadata Generators
# ---------------------------------------------------------------------------

def make_hook_card_png(
    text: str,
    out_path: str,
    width: int = 920,
    radius: int = 28,
    font_size: int = 48
) -> str:
    """
    Generate crisp PIL-rendered white rounded hook card (0.0s-3.0s):
    - True anti-aliased 28px rounded corners.
    - Soft, natural drop shadow (Gaussian blur radius=10, 45% alpha).
    - Bold lowercase black sans-serif typography (Arial Bold / Inter).
    - Multi-line word wrapping with comfortable padding (max 2 lines).
    """
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    # 1. Resolve Bold Sans-Serif Font
    font = None
    candidate_fonts = [
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\impact.ttf"
    ]
    for fp in candidate_fonts:
        if os.path.isfile(fp):
            try:
                font = ImageFont.truetype(fp, font_size)
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default()

    # 2. Format lowercase text, strip emojis (to prevent missing-glyph boxes), and wrap words
    clean_text = re.sub(r"[^\x00-\x7F]+", "", text).strip().lower()
    words = clean_text.split()
    lines = []
    curr = []
    max_text_w = width - 100

    for w in words:
        test_line = " ".join(curr + [w])
        try:
            bbox = font.getbbox(test_line)
            w_px = bbox[2] - bbox[0]
        except Exception:
            w_px = len(test_line) * (font_size * 0.55)

        if w_px > max_text_w and curr:
            lines.append(" ".join(curr))
            curr = [w]
        else:
            curr.append(w)
    if curr:
        lines.append(" ".join(curr))

    if len(lines) > 2:
        lines = [lines[0], " ".join(lines[1:])]

    line_height = font_size + 14
    content_h = len(lines) * line_height
    padding_y = 32
    card_h = content_h + (padding_y * 2)

    # 3. Canvas with drop shadow padding
    shadow_margin = 24
    img_w = width + shadow_margin * 2
    img_h = card_h + shadow_margin * 2

    canvas = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))

    # Realistic drop shadow
    shadow_box = [shadow_margin, shadow_margin + 6, shadow_margin + width, shadow_margin + 6 + card_h]
    shadow_img = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow_img)
    s_draw.rounded_rectangle(shadow_box, radius=radius, fill=(0, 0, 0, 110))
    shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(10))
    canvas.paste(shadow_img, (0, 0), shadow_img)

    # White rounded rectangle card
    card_box = [shadow_margin, shadow_margin, shadow_margin + width, shadow_margin + card_h]
    c_draw = ImageDraw.Draw(canvas)
    c_draw.rounded_rectangle(card_box, radius=radius, fill=(255, 255, 255, 255))

    # Render bold lowercase text
    y_text = shadow_margin + padding_y
    for line in lines:
        try:
            l_bbox = font.getbbox(line)
            l_w = l_bbox[2] - l_bbox[0]
        except Exception:
            l_w = len(line) * (font_size * 0.55)
        x_text = shadow_margin + (width - l_w) / 2
        c_draw.text((x_text, y_text), line, fill=(0, 0, 0, 255), font=font)
        y_text += line_height

    canvas.save(out_path, "PNG")
    return out_path

def generate_curiosity_hook(
    words_data: List[Dict[str, Any]],
    custom_hook: Optional[str] = None,
    streamer_name: Optional[str] = None
) -> str:
    """
    Generate short lowercase curiosity/POV hook (6-9 words max).
    NEVER dump raw first-3-words Whisper transcripts directly.
    """
    if custom_hook and custom_hook.strip():
        return custom_hook.strip().lower()

    name = streamer_name.strip() if streamer_name and streamer_name.strip() else "bro"

    # Pre-crafted viral curiosity hooks for high-energy gameplay
    curated_hooks = [
        f"pov: {name} realizes what he just did 💀",
        "wait till he actually sees this happen 😭",
        "bro really thought he could get away with this 💀",
        "he had no idea what was waiting for him 😭",
        "bro was not ready for this at all 💀",
        "pov: trying to survive in gta 6 💀",
        "he immediately regretted doing this 😭",
        "bro thought he had it all planned out 💀"
    ]

    transcript_text = " ".join(w.get("word", "") for w in words_data).lower()
    if any(k in transcript_text for k in ("car", "drive", "run", "police", "cops", "fast")):
        return "bro really thought he could get away with this 💀"
    elif any(k in transcript_text for k in ("look", "see", "watch", "omg", "who")):
        return "wait till he actually sees this happen 😭"
    elif any(k in transcript_text for k in ("no", "wait", "stop", "please")):
        return "he immediately regretted doing this 😭"
    elif any(k in transcript_text for k in ("dead", "die", "kill", "busted", "wasted")):
        return "bro was not ready for this at all 💀"
    else:
        return f"pov: {name} realizes what he just did 💀"

def generate_viral_title_and_desc(
    hook_text: str,
    streamer_name: str = "Kai Cenat"
) -> Tuple[str, str]:
    """Generate high-CTR title and rich description for companion metadata."""
    clean_core = re.sub(r"[^\w\s]", "", hook_text).strip()
    if clean_core.lower().startswith("pov "):
        clean_core = clean_core[4:].strip()

    if clean_core.lower().startswith(streamer_name.lower()):
        title = f"{clean_core.title()}! 💀 #Shorts"
    else:
        title = f"{streamer_name} {clean_core.title()}! 💀 #Shorts"

    if len(title) > 65:
        title = f"{streamer_name} Insane GTA 6 Moment! 💀 #Shorts"

    handle = streamer_name.replace(" ", "")
    desc = (
        f"{streamer_name} loses his mind during an intense GTA 6 moment! What would you do in this situation? Drop a comment below!\n\n"
        f"Subscribe for daily high-energy GTA 6 clips and live stream highlights.\n\n"
        f"#{handle} #GTA6 #Gaming #Shorts #Viral #GamingClips"
    )
    return title, desc

# ---------------------------------------------------------------------------
# Subtitle & ASS Generator
# ---------------------------------------------------------------------------

def generate_kinetic_ass(
    words_data: List[Dict[str, Any]],
    output_ass_path: str,
    style_cfg: Dict[str, Any],
    credit_cfg: Dict[str, Any],
    clip_duration: float,
    hook_title: str = "",
    peak_rel_sec: float = 0.0,
    credit_handle_override: Optional[str] = None,
    credit_cta_override: Optional[str] = None
) -> str:
    """
    Generate Advanced SubStation Alpha (.ass) subtitles enforcing:
    - Bold yellow active-word pop (2-3 words max).
    - Profanity masking.
    - Decoupled visual styles (split_topcam at y=615, box_hook at y=1370, gameplay_fill at y=1420).
    - Optional end-only creator credit / CTA in final 6-8s inside safe zones.
    """
    os.makedirs(os.path.dirname(os.path.abspath(output_ass_path)), exist_ok=True)

    style_name = style_cfg.get("style_name", "viral_split_topcam")
    typo = style_cfg.get("typography", {})

    font_name = typo.get("font_family", "Impact")
    sub_size = typo.get("font_size_subtitles", 54)
    active_col = hex_to_ass_color(typo.get("active_word_color", "#FFE600"), "&H00E6FF&")
    inactive_col = hex_to_ass_color(typo.get("inactive_word_color", "#FFFFFF"), "&H00FFFFFF&")
    outline_col = hex_to_ass_color(typo.get("outline_color", "#000000"), "&H000000&")
    outline_w = typo.get("outline_width", 5)

    if style_name == "viral_split_topcam":
        default_y = 675
    elif style_name == "viral_box_hook":
        default_y = 1370
    else:  # viral_gameplay_fill
        default_y = 1420

    sub_y = typo.get("safe_zone_y", default_y)

    header_lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Subtitle,{font_name},{sub_size},{inactive_col},&H000000FF&,{outline_col},&H80000000,-1,0,0,0,100,100,2,0,1,{outline_w},2,5,40,40,40,1",
        f"Style: HookPill,{font_name},56,&H00000000&,&H00000000&,&H00FFFFFF&,&H00FFFFFF&,-1,0,0,0,100,100,2,0,3,14,0,5,30,30,30,1",
        f"Style: TopHeadline,{font_name},62,&H00FFFFFF&,&H00000000,&H00000000&,&H80000000,-1,0,0,0,100,100,2,0,1,5,3,5,20,20,20,1",
        f"Style: EndCTA,{font_name},46,&H00E6FF&,&H00000000,&H00000000&,&H80000000,-1,0,0,0,100,100,2,0,1,4,3,5,150,150,40,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    ]

    events = []

    # 1. Visual Style Specific Overlays
    # Note: viral_split_topcam renders high-quality PNG hook card with shadow via FFmpeg overlay;
    # viral_box_hook renders 2-line top headline in ASS.
    if style_name == "viral_box_hook":
        top_hl_cfg = style_cfg.get("top_headline", {})
        if hook_title and hook_title.strip() and top_hl_cfg.get("enabled", True):
            hl_y = top_hl_cfg.get("y_position", 320)
            if "|" in hook_title:
                parts = hook_title.split("|", 1)
                line1, line2 = parts[0].strip().upper(), parts[1].strip().upper()
            else:
                words = hook_title.strip().upper().split()
                if len(words) >= 4:
                    mid = len(words) // 2
                    line1 = " ".join(words[:mid])
                    line2 = " ".join(words[mid:])
                else:
                    line1 = hook_title.strip().upper()
                    line2 = "WATCH WHAT HAPPENS"

            headline_text = f"{line1}\\N{{\\c&H303BFF&\\fs64}}{line2}"
            events.append(
                f"Dialogue: 2,0:00:00.00,{format_ass_time(clip_duration)},TopHeadline,,0,0,0,,{{\\an5\\pos(540,{hl_y})}}{headline_text}"
            )

    # 2. Optional Creator Credit / Branding (End-only CTA in final 6-8s inside safe zones)
    credit_enabled = credit_cfg.get("enabled", False) or bool(credit_handle_override or credit_cta_override)
    if credit_enabled:
        cta_cfg = credit_cfg.get("cta", {})
        cta_dur = min(cta_cfg.get("duration_s", 7.0), clip_duration * 0.4)
        cta_start = max(0.0, clip_duration - cta_dur)
        cta_y = cta_cfg.get("y_position", 1450)

        primary = credit_cta_override or cta_cfg.get("primary_text", "WATCH FULL STREAM")
        secondary = credit_handle_override or cta_cfg.get("secondary_text", "")

        cta_text = f"{primary.upper()}"
        if secondary:
            cta_text += f"\\N{{\\fs36\\c&H00FFFF&}}{secondary}"

        events.append(
            f"Dialogue: 3,{format_ass_time(cta_start)},{format_ass_time(clip_duration)},EndCTA,,0,0,0,,{{\\an5\\pos(540,{cta_y})\\fscx104\\fscy104\\t(0,100,\\fscx100\\fscy100)}}{cta_text}"
        )

    # 3. Kinetic Word-Level Subtitles with Profanity Masking (2-3 words max)
    chunks = []
    current_chunk = []
    chunk_char_count = 0

    for w in words_data:
        raw_word = w.get("word", "").strip().upper()
        if not raw_word:
            continue
        if raw_word.startswith("#"):
            continue

        clean_word = mask_profanity(raw_word)

        w_copy = dict(w)
        w_copy["word"] = clean_word
        current_chunk.append(w_copy)
        chunk_char_count += len(clean_word) + 1

        ends_punct = bool(re.search(r"[.?!,;:]$", clean_word))
        # 2-3 words max chunking
        if len(current_chunk) >= 3 or (len(current_chunk) >= 2 and ends_punct) or chunk_char_count > 18:
            chunks.append(current_chunk)
            current_chunk = []
            chunk_char_count = 0

    if current_chunk:
        chunks.append(current_chunk)

    for chunk_idx, chunk in enumerate(chunks):
        ch_start = chunk[0].get("start", 0.0)
        ch_end = chunk[-1].get("end", ch_start + 1.0)

        for active_idx, active_word in enumerate(chunk):
            w_start = active_word.get("start", ch_start)
            w_end = active_word.get("end", w_start + 0.3)
            # Visual Fix: Ensure first active word subtitle begins immediately from 0:00 (eliminate opening gap)
            if chunk_idx == 0 and active_idx == 0 and w_start <= 2.5:
                w_start = 0.0
            ev_start = format_ass_time(w_start)
            ev_end = format_ass_time(w_end)

            line_parts = []
            for idx, w_obj in enumerate(chunk):
                w_str = w_obj.get("word", "").strip().upper()
                if idx == active_idx:
                    pop_tag = f"{{\\c{active_col}\\fscx114\\fscy114\\t(0,70,\\fscx120\\fscy120)\\t(70,170,\\fscx100\\fscy100)}}"
                    line_parts.append(f"{pop_tag}{w_str}{{\\r}}")
                else:
                    line_parts.append(f"{{\\c{inactive_col}}}{w_str}")

            formatted_line = " ".join(line_parts)
            events.append(
                f"Dialogue: 0,{ev_start},{ev_end},Subtitle,,0,0,0,,{{\\an5\\pos(540,{sub_y})}}{formatted_line}"
            )

    full_ass_content = "\n".join(header_lines + events) + "\n"
    with open(output_ass_path, "w", encoding="utf-8") as f:
        f.write(full_ass_content)

    return output_ass_path

# ---------------------------------------------------------------------------
# Visual Filtergraph Builder (Anti-Blur & Fast Lanczos)
# ---------------------------------------------------------------------------

def build_decoupled_visual_filtergraph(
    style_cfg: Dict[str, Any],
    source_w: int,
    source_h: int,
    clip_duration: float,
    fps: float,
    ass_path: str,
    hook_card_png: Optional[str] = None
) -> Tuple[str, List[str]]:
    """
    Construct pure FFmpeg video filtergraph:
    - viral_split_topcam: 40/60 split with unsharp on webcam panel, PIL rounded hook card overlay (0-3s), and ASS captions above seam.
    - viral_box_hook: centered 1080x1040 gameplay box on #000000 canvas.
    - viral_gameplay_fill: full 1080x1920 center crop (zero facecam blur).
    """
    style_name = style_cfg.get("style_name", "viral_split_topcam")
    safe_ass_path = ass_path.replace("\\", "/").replace(":", "\\:")
    extra_inputs = []

    if style_name == "viral_split_topcam":
        facecam_crop = style_cfg.get("facecam_crop")
        gameplay_crop = style_cfg.get("gameplay_crop")

        if facecam_crop and len(facecam_crop) == 4:
            cy1, cy2, cx1, cx2 = facecam_crop
            cw, ch = abs(cx2 - cx1), abs(cy2 - cy1)
            cam_crop = f"crop={cw}:{ch}:{cx1}:{cy1}"
        else:
            # Default Kai Cenat 1080p webcam crop [435, 615, 34, 288] (w=254, h=180 -> ratio 1.411)
            cam_crop = "crop=254:180:34:435"

        if gameplay_crop and len(gameplay_crop) == 4:
            gy1, gy2, gx1, gx2 = gameplay_crop
            gw, gh = abs(gx2 - gx1), abs(gy2 - gy1)
            gp_crop = f"crop={gw}:{gh}:{gx1}:{gy1}"
        else:
            # Bottom 60% panel is 1080x1152 (aspect ratio 1080 / 1152 = 0.9375)
            target_gw = int(source_h * (1080.0 / 1152.0))
            # Visual Fix: Shift horizontal crop away from webcam side so original webcam corner NEVER bleeds into gameplay pane
            if facecam_crop and len(facecam_crop) == 4:
                cam_cx = (facecam_crop[2] + facecam_crop[3]) / 2.0
                center_gx = max(0, (source_w - target_gw) // 2)
                if cam_cx < source_w * 0.5:
                    # Webcam is on the left -> ensure gx is shifted past the webcam right edge without over-shifting
                    cam_right = int(facecam_crop[3])
                    gx = max(center_gx, min(cam_right, source_w - target_gw))
                else:
                    # Webcam is on the right -> ensure gx ends before webcam left edge without over-shifting
                    cam_left = int(facecam_crop[2])
                    gx = min(center_gx, max(0, cam_left - target_gw))
            else:
                gx = max(0, (source_w - target_gw) // 2)
            gp_crop = f"crop={target_gw}:{source_h}:{gx}:0"

        # Exact 40% Top Facecam (1080x768) + 60% Bottom Gameplay (1080x1152)
        # Scaled with Lanczos + clean unsharp + subtle contrast boost so streamer face stays crisp
        hook_cfg = style_cfg.get("hook_card", {})
        has_hook_card = (hook_card_png and os.path.isfile(hook_card_png) and hook_cfg.get("enabled", True))

        if has_hook_card:
            extra_inputs.append(hook_card_png)
            hook_idx = len(extra_inputs)  # 1-indexed relative to main input 0
            card_y = hook_cfg.get("y_position", 805)
            start_t = hook_cfg.get("start_time", 0.0)
            end_t = min(hook_cfg.get("end_time", 3.0), clip_duration)
            v_graph = (
                f"[0:v]split=2[v_in1][v_in2];"
                f"[v_in1]{cam_crop},scale=1080:768:flags=lanczos,unsharp=5:5:0.8:3:3:0.3,eq=contrast=1.05:saturation=1.05[v_cam];"
                f"[v_in2]{gp_crop},scale=1080:1152:flags=lanczos[v_gp];"
                f"[v_cam][v_gp]vstack=inputs=2[v_stacked];"
                f"[v_stacked][{hook_idx}:v]overlay=(W-w)/2:{card_y}:enable='between(t,{start_t},{end_t})'[v_hooked];"
                f"[v_hooked]ass='{safe_ass_path}'[v_out]"
            )
        else:
            v_graph = (
                f"[0:v]split=2[v_in1][v_in2];"
                f"[v_in1]{cam_crop},scale=1080:768:flags=lanczos,unsharp=5:5:0.8:3:3:0.3,eq=contrast=1.05:saturation=1.05[v_cam];"
                f"[v_in2]{gp_crop},scale=1080:1152:flags=lanczos[v_gp];"
                f"[v_cam][v_gp]vstack=inputs=2[v_stacked];"
                f"[v_stacked]ass='{safe_ass_path}'[v_out]"
            )

    elif style_name == "viral_box_hook":
        target_w = int(source_h * (1080.0 / 1040.0))
        gx = max(0, (source_w - target_w) // 2)
        v_graph = (
            f"[0:v]crop={target_w}:{source_h}:{gx}:0,scale=1080:1040:flags=lanczos,"
            f"pad=1080:1920:0:440:color=black[v_padded];"
            f"[v_padded]ass='{safe_ass_path}'[v_out]"
        )

    else:  # viral_gameplay_fill
        target_w = int(source_h * (9.0 / 16.0))
        gx = max(0, (source_w - target_w) // 2)
        v_graph = (
            f"[0:v]crop={target_w}:{source_h}:{gx}:0,scale=1080:1920:flags=lanczos[v_fill];"
            f"[v_fill]ass='{safe_ass_path}'[v_out]"
        )

    return v_graph, extra_inputs

# ---------------------------------------------------------------------------
# Audio Filtergraph Builder (Clean Raw Dialogue Pass)
# ---------------------------------------------------------------------------

def build_decoupled_audio_filtergraph(
    style_cfg: Dict[str, Any],
    clip_duration: float
) -> Tuple[str, List[str]]:
    """
    Construct pure FFmpeg audio filtergraph:
    - Raw dialogue mapped once [0:a].
    - Zero fake SFX, zero BGM.
    - EBU R128 loudnorm (-14 LUFS, true peak -1.0 dBTP).
    """
    audio_cfg = style_cfg.get("audio", {})
    target_lufs = audio_cfg.get("target_lufs", -14.0)

    a_graph = (
        f"[0:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"loudnorm=I={target_lufs}:LRA=7:tp=-1.0[a_out]"
    )
    return a_graph, []

# ---------------------------------------------------------------------------
# Core Rendering Engine
# ---------------------------------------------------------------------------

def render_viral_short(
    input_media: str,
    output_path: str,
    style_name: str = "auto",
    credit_name: str = "none",
    credit_handle: Optional[str] = None,
    credit_cta: Optional[str] = None,
    start_sec: float = 0.0,
    duration_sec: Optional[float] = None,
    hook_title: Optional[str] = None,
    peak_rel_sec: Optional[float] = None,
    spoken_language: str = "auto",
    words_json_path: Optional[str] = None,
    facecam_crop: Optional[List[int]] = None,
    streamer_name: Optional[str] = None,
    hook_mode: str = "auto",
    creator_name: Optional[str] = None,
    region: str = "intl",
    game: str = "GTA 6",
    engine: str = "ffmpeg",
    no_ai: bool = False,
    dry_run: bool = False,
    campaign: Optional[str] = None,
    bgm: str = "auto",
    preset: Optional[str] = None,
    style_prompt: Optional[str] = None,
    trim_dead_air_flag: Optional[bool] = None,
    skip_master: bool = False,
    layout: Optional[str] = None,
    stills: bool = False,
    brand_kit: Optional[str] = None,
    restyle_manifest_path: Optional[str] = None,
    no_sfx: bool = False
) -> Dict[str, Any]:
    """
    End-to-end decoupled rendering pipeline:
    1. Selects visual style (viral_split_topcam, viral_box_hook, viral_gameplay_fill, or auto).
    2. Loads optional creator credit / branding.
    3. Transcribes word timestamps locally via faster-whisper.
    4. Generates kinetic ASS subtitles with bold yellow pop and profanity masking.
    5. Pure FFmpeg hardware-accelerated render (NVENC with libx264 fallback).
    6. Verifies A/V sync and outputs companion metadata.
    """
    # 0. Fast Restyle Mode (skips download, Whisper, AI director, and dead-air cutting)
    if restyle_manifest_path and os.path.isfile(restyle_manifest_path):
        print(f"\n[pipeline:restyle] Fast Restyle Mode activated from: {restyle_manifest_path}")
        with open(restyle_manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        chosen_preset_name = preset or manifest.get("styleConfig", {}).get("name") or "reach_zero_logo"
        base_preset = load_preset(chosen_preset_name, brand_kit_path=brand_kit)

        style_diff = {}
        if style_prompt and style_prompt.strip():
            base_preset, style_diff = apply_style_prompt_ai(base_preset, style_prompt, no_ai=no_ai)

        if layout:
            clean_lay = layout.strip().lower().replace("-", "_")
            if not isinstance(base_preset.get("layout"), dict):
                base_preset["layout"] = {}
            base_preset["layout"]["name"] = clean_lay
            if clean_lay == "split_42_58":
                base_preset["layout"]["splitRatio"] = "42/58"
            elif clean_lay == "split_50_50":
                base_preset["layout"]["splitRatio"] = "50/50"

            dur = manifest.get("durationSec", 30.0)
            manifest["layoutRanges"] = build_default_layout_ranges(dur, default_layout=clean_lay)

        manifest["styleConfig"] = base_preset

        if bgm and str(bgm).lower() == "none":
            manifest["bgmSrc"] = ""
            manifest["bgmVolume"] = 0.0

        output_stem = os.path.splitext(output_path)[0]
        restyled_manifest_path = f"{output_stem}.manifest.json"
        os.makedirs(os.path.dirname(os.path.abspath(restyled_manifest_path)), exist_ok=True)
        with open(restyled_manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        if stills:
            sheet_path = f"{output_stem}_sheet.jpg"
            print(f"[pipeline:stills] Rendering safe-zone review sheet: {sheet_path}")
            render_still_review_sheet(restyled_manifest_path, sheet_path)
            return {
                "status": "stills_rendered",
                "sheet_path": sheet_path,
                "manifest_path": restyled_manifest_path
            }

        # Render full MP4 via Remotion CLI
        print(f"[pipeline:restyle] Rendering restyled short via Remotion...")
        render_with_remotion(
            manifest_path=restyled_manifest_path,
            output_mp4=output_path,
            composition_id="ClipHavocShort"
        )

        qa_res = None
        if not dry_run and os.path.isfile(output_path):
            if not skip_master:
                from workflow.audio_master import master_and_remux
                try:
                    master_and_remux(output_path, output_path, target_lufs=-14.0)
                except Exception as e:
                    print(f"[pipeline:master:warning] Broadcast mastering error: {e}")

            from workflow.audio_qa import measure_audio_qa
            try:
                qa_res = measure_audio_qa(output_path, is_master=not skip_master)
                print(f"\n{qa_res['qa_line']}")
            except Exception as e:
                qa_res = None
                print(f"[pipeline:audio_qa:warning] Audio QA measurement error: {e}")

        meta_path = f"{output_stem}_metadata.json"
        meta_payload = {
            "output_video": output_path,
            "manifest_used": restyled_manifest_path,
            "preset_used": chosen_preset_name,
            "style_prompt": style_prompt,
            "style_diff": style_diff,
            "audio_qa": qa_res,
            "approved": False
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta_payload, f, indent=2)
        print(f"[pipeline:restyle] Restyle complete -> {output_path}")
        return meta_payload

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    temp_dir = os.path.join(os.path.dirname(os.path.abspath(output_path)), "_temp")
    os.makedirs(temp_dir, exist_ok=True)

    # Resolve creator metadata from roster if creator_name or streamer_name is passed
    target_creator = creator_name or streamer_name
    creators_json_path = os.path.join(_REPO_ROOT, "profiles", "creators.json")
    roster_crop_raw = None
    if os.path.isfile(creators_json_path) and target_creator:
        try:
            with open(creators_json_path, "r", encoding="utf-8") as f:
                c_roster = json.load(f).get("creators", {})
            for ckey, cinfo in c_roster.items():
                if ckey.lower() in target_creator.lower() or target_creator.lower() in ckey.lower():
                    creator_name = ckey
                    if region == "intl" and cinfo.get("region"):
                        region = cinfo["region"]
                    if spoken_language == "auto" and cinfo.get("spoken_language"):
                        spoken_language = cinfo["spoken_language"]
                    roster_crop_raw = cinfo.get("facecam_crop")
                    break
        except Exception:
            pass

    # Resolve campaign mode
    effective_campaign = (campaign or "").strip().lower()
    if not effective_campaign and target_creator and target_creator.lower() == "lacy":
        effective_campaign = "lacy"
    is_lacy = (effective_campaign == "lacy")

    is_hindi_mode = (spoken_language == "hi" or region == "in")

    # Audio-first stream ingestion for YouTube URLs
    if is_youtube_url(input_media):
        youtube_source_url = input_media
        candidates_dir = os.path.join(os.path.dirname(os.path.abspath(output_path)), "..", "candidates")
        os.makedirs(candidates_dir, exist_ok=True)
        print(f"\n[pipeline:audio_first] Ingesting YouTube URL via Audio-First path: {youtube_source_url}")

        # a) Download audio-only first via yt-dlp -f bestaudio
        audio_file = download_youtube_audio(
            url=youtube_source_url,
            output_dir=os.path.abspath(candidates_dir)
        )

        audio_info = probe_media(audio_file)
        audio_dur = audio_info["duration"]

        clip_target_dur = float(duration_sec if duration_sec and duration_sec > 0 else min(35.0, audio_dur - start_sec))
        slice_start = float(start_sec or 0.0)
        slice_end = min(audio_dur, slice_start + clip_target_dur)

        # b) Download ONLY the winning video slice padded +/-2.5s, then trim cleanly with FFmpeg
        clean_stem = re.sub(r'[^a-zA-Z0-9_\-]', '_', os.path.splitext(os.path.basename(output_path))[0])
        slice_out_path = os.path.join(candidates_dir, f"{clean_stem}_slice.mp4")

        captured_file = download_youtube_video_slice(
            url=youtube_source_url,
            start_sec=slice_start,
            end_sec=slice_end,
            output_path=slice_out_path
        )
        input_media = captured_file
        start_sec = 0.0
        duration_sec = slice_end - slice_start

    # 1. Probe Input Media
    media_info = probe_media(input_media)
    total_media_dur = media_info["duration"]
    source_w = media_info["width"]
    source_h = media_info["height"]
    fps = media_info["fps"] or 30.0

    roster_creator_crop = None
    if roster_crop_raw:
        if isinstance(roster_crop_raw, dict):
            y1 = int(roster_crop_raw.get("yPct", 0.0) * source_h)
            y2 = int((roster_crop_raw.get("yPct", 0.0) + roster_crop_raw.get("hPct", 0.0)) * source_h)
            x1 = int(roster_crop_raw.get("xPct", 0.0) * source_w)
            x2 = int((roster_crop_raw.get("xPct", 0.0) + roster_crop_raw.get("wPct", 0.0)) * source_w)
            roster_creator_crop = [y1, y2, x1, x2]
        elif isinstance(roster_crop_raw, list) and len(roster_crop_raw) == 4:
            roster_creator_crop = roster_crop_raw

    if duration_sec is None or duration_sec <= 0:
        duration_sec = min(35.0, total_media_dur - start_sec)
    clip_duration = min(duration_sec, total_media_dur - start_sec)

    # 2. Resolve JSON Preset & Style Prompt Overrides
    if preset:
        chosen_preset_name = preset
    elif is_lacy:
        chosen_preset_name = "reach_zero_logo"
    else:
        chosen_preset_name = "gaming_hype"

    base_preset = load_preset(chosen_preset_name, brand_kit_path=brand_kit)
    style_diff = {}
    if style_prompt and style_prompt.strip():
        style_cfg_merged, style_diff = apply_style_prompt_ai(base_preset, style_prompt, no_ai=no_ai)
    else:
        style_cfg_merged = base_preset

    if layout:
        clean_lay = layout.strip().lower().replace("-", "_")
        if not isinstance(style_cfg_merged.get("layout"), dict):
            style_cfg_merged["layout"] = {}
        style_cfg_merged["layout"]["name"] = clean_lay
        if clean_lay == "split_42_58":
            style_cfg_merged["layout"]["splitRatio"] = "42/58"
        elif clean_lay == "split_50_50":
            style_cfg_merged["layout"]["splitRatio"] = "50/50"

    chosen_layout = style_cfg_merged.get("layout", {}).get("name", "split_50_50") if isinstance(style_cfg_merged.get("layout"), dict) else "split_50_50"
    layout_ranges = build_default_layout_ranges(clip_duration, default_layout=chosen_layout)

    print(f"\n[pipeline:preset] Active Preset: '{chosen_preset_name}' (Style Prompt: '{style_prompt or 'none'}', Layout: '{chosen_layout}')")
    if style_diff:
        print(f"[pipeline:preset] Overrides Applied: {json.dumps(style_diff, indent=2)}")

    # 3. Audio Extraction & Whisper Transcription (with dialogue-isolating speech band filter)
    words_data = []
    if words_json_path and os.path.isfile(words_json_path):
        with open(words_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict) and "segments" in data and "words" not in data:
                words_data = []
                for seg in data["segments"]:
                    for w in seg.get("words", []):
                        words_data.append({
                            "word": w.get("word", "").strip(),
                            "start": round(float(w.get("start", 0.0)), 2),
                            "end": round(float(w.get("end", 0.0)), 2),
                            "probability": round(float(w.get("probability", 1.0)), 2)
                        })
            else:
                words_data = data.get("words", data)
    else:
        print("[pipeline] Extracting 16kHz mono audio PCM with speech-band filter for Whisper...")
        transcribe_dur = total_media_dur - start_sec
        audio_pcm = load_audio_pcm(input_media, sample_rate=16000, start_sec=start_sec, duration_sec=transcribe_dur, speech_filter=True)
        if len(audio_pcm) > 0:
            lang_arg = None if spoken_language == "auto" else spoken_language
            print(f"[pipeline] Transcribing with local faster-whisper (CUDA/CPU, lang: {spoken_language})...")
            whisper_model = get_whisper_model("base")
            segments, _ = whisper_model.transcribe(
                audio_pcm,
                word_timestamps=True,
                vad_filter=False,
                condition_on_previous_text=False,
                language=lang_arg
            )
            for seg in segments:
                if seg.words:
                    for w in seg.words:
                        raw_w = w.word.strip()
                        if is_hindi_mode:
                            raw_w = devanagari_to_hinglish(raw_w)
                        words_data.append({
                            "word": raw_w,
                            "start": round(w.start, 2),
                            "end": round(w.end, 2),
                            "probability": round(w.probability, 2)
                        })

    print(f"[pipeline] Extracted {len(words_data)} word timestamps.")

    # 4. Surgical Speech-Gap & Acoustic Dead-Air Jump Cutter
    should_trim_dead_air = (
        trim_dead_air_flag
        if trim_dead_air_flag is not None
        else style_cfg_merged.get("pacing", {}).get("trimDeadAir", True)
    )
    num_dead_air_cuts = 0
    if should_trim_dead_air:
        base_name_tmp = os.path.splitext(os.path.basename(output_path))[0]
        dead_air_out = os.path.join(temp_dir, f"{base_name_tmp}_dead_air_trimmed.mp4")
        trimmed_path, adjusted_words, num_dead_air_cuts, kept_segs = trim_dead_air(
            input_video=input_media,
            output_video=dead_air_out,
            words_data=words_data,
            min_gap_sec=2.2,
            breath_buffer=0.3,
            return_segments=True
        )
        if num_dead_air_cuts > 0:
            input_media = trimmed_path
            words_data = adjusted_words
            media_info = probe_media(input_media)
            total_media_dur = media_info["duration"]
            start_sec = 0.0
            clip_duration = min(clip_duration, total_media_dur)
            words_data = [w for w in words_data if float(w.get("start", 0.0)) <= clip_duration]
            layout_ranges = remap(layout_ranges, kept_segs)

    # 5. Resolve Visual Style & Credit
    chosen_style_key, style_reason = resolve_auto_style(input_media, style_name, facecam_crop=facecam_crop)
    style_cfg = load_style(chosen_style_key)
    credit_cfg = load_credit(credit_name)

    if chosen_style_key == "viral_split_topcam":
        if facecam_crop and len(facecam_crop) == 4:
            style_cfg["facecam_crop"] = facecam_crop
            print(f"[pipeline:facecam] Applied explicit facecam crop: {facecam_crop}")
        elif roster_creator_crop:
            style_cfg["facecam_crop"] = roster_creator_crop
            print(f"[pipeline:facecam] Applied verified roster creator crop ({target_creator}): {roster_creator_crop}")
        else:
            dyn_crop = detect_streamer_facecam_crop(input_media)
            if dyn_crop:
                style_cfg["facecam_crop"] = dyn_crop
                print(f"[pipeline:facecam] Applied dynamic facecam crop: {dyn_crop}")
            else:
                print(f"[pipeline:facecam] Using profile facecam crop: {style_cfg.get('facecam_crop')}")

    print(f"\n[pipeline:config] Visual Style : {style_cfg.get('style_name')} ({style_reason})")
    print(f"[pipeline:config] Creator Credit: {credit_cfg.get('credit_name')} (Enabled: {credit_cfg.get('enabled') or bool(credit_handle or credit_cta)})")
    if credit_handle or credit_cta:
        print(f"[pipeline:config] Inline Credit : handle='{credit_handle}', cta='{credit_cta}'")

    print(f"[pipeline] Processing Clip: {start_sec:.2f}s to {start_sec + clip_duration:.2f}s (Dur: {clip_duration:.2f}s, {source_w}x{source_h} @ {fps:.1f}fps)")

    # 3b. Gemini AI Director (Captions, Narrator Tags, Screams & Metadata)
    ai_director_result = direct_short_ai(
        words_data=words_data,
        clip_duration=clip_duration,
        streamer_name=target_creator or "Streamer",
        game=game,
        region=region,
        spoken_language=spoken_language,
        audio_peaks=[peak_rel_sec] if peak_rel_sec else None,
        clip_video_path=input_media,
        sfx_catalog=scan_sfx_catalog(),
        no_ai=no_ai,
        campaign=effective_campaign
    )

    # Smart Climax Freeze trimming: only if explicitly enabled in active preset (disabled in reach_zero_logo / lacy)
    climax_freeze_cfg = ai_director_result.get("climaxFreeze", {})
    preset_freeze_cfg = style_cfg_merged.get("pacing", {}).get("climaxFreeze", {})
    if is_lacy or preset_freeze_cfg.get("enabled") is False:
        climax_freeze_cfg["enabled"] = False

    if climax_freeze_cfg.get("enabled"):
        freeze_start_time = float(climax_freeze_cfg.get("startTime", 0.0)) + 0.25
        climax_freeze_cfg["startTime"] = round(freeze_start_time, 2)
        if freeze_start_time >= 5.0 and (freeze_start_time + 1.2) < clip_duration:
            new_dur = round(freeze_start_time + 1.2, 2)
            print(f"[pipeline:smart_freeze] Trimming clip duration to {new_dur:.2f}s (1.2s after payoff freeze at {freeze_start_time:.2f}s)...")
            clip_duration = new_dur
            words_data = [w for w in words_data if float(w.get("start", 0.0)) <= clip_duration]

    # Never trim or cut mid-word at the end of a Short:
    # Pad the clip end if ending abruptly, but respect explicit duration_sec >= 40.0
    if words_data and len(words_data) > 0:
        last_word_end = max(float(w.get("end", 0.0)) for w in words_data)
        min_pad_dur = round(last_word_end + 0.85, 2)
        if (duration_sec is None or duration_sec < 40.0) and min_pad_dur > clip_duration:
            clip_duration = min(min_pad_dur, total_media_dur - start_sec)
            print(f"[pipeline:word_pad] Padded clip duration to {clip_duration:.2f}s (+0.85s after final word ending at {last_word_end:.2f}s)")
        elif duration_sec and duration_sec >= 40.0:
            clip_duration = min(duration_sec, total_media_dur - start_sec)

    # Apply safe 1-to-1 caption fixes and scream styles to words_data
    words_data = apply_ai_director_to_words(
        words_data=words_data,
        caption_fixes=ai_director_result.get("caption_fixes", {}),
        scream_indices=ai_director_result.get("screamWordIndices", []),
        is_hindi_mode=is_hindi_mode
    )

    # Resolve base name
    base_name = os.path.splitext(os.path.basename(output_path))[0]

    # Resolve hook mode: auto, off, force
    # - Lacy Reach Campaign: ALWAYS omit white hook box (zero white box; only cyan typewriter text)
    # - International creators (Jynxzi, Kai, Speed): render 3s white hook box by default
    # - Indian creators (CarryisLive, Shreeman, Live Insaan, MortaL): omit white hook box by default
    should_render_hook_card = False
    if is_lacy:
        should_render_hook_card = False
    elif hook_mode == "force":
        should_render_hook_card = True
    elif hook_mode == "off":
        should_render_hook_card = False
    else:  # auto
        if is_hindi_mode:
            should_render_hook_card = bool(hook_title and hook_title.strip())
        else:
            should_render_hook_card = True

    effective_hook = ""
    hook_card_png = None
    if should_render_hook_card:
        effective_hook = generate_curiosity_hook(words_data, custom_hook=hook_title, streamer_name=target_creator)
        print(f"[pipeline] Active Curiosity Hook: '{effective_hook}'")
        if chosen_style_key == "viral_split_topcam":
            hook_card_path = os.path.join(temp_dir, f"{base_name}_hook_card.png")
            make_hook_card_png(effective_hook, hook_card_path, width=920, radius=28, font_size=48)
            hook_card_png = hook_card_path
            print(f"[pipeline] Generated 3s rounded hook card PNG -> {hook_card_png}")
    else:
        print("[pipeline] Hook box omitted (--campaign lacy / --hook-mode off / Indian creator default). Seam remains completely clear.")

    # 4. Generate Kinetic ASS Subtitles
    ass_path = os.path.join(temp_dir, f"{base_name}.ass")
    generate_kinetic_ass(
        words_data=words_data,
        output_ass_path=ass_path,
        style_cfg=style_cfg,
        credit_cfg=credit_cfg,
        clip_duration=clip_duration,
        hook_title=effective_hook if chosen_style_key != "viral_split_topcam" else "",
        peak_rel_sec=peak_rel_sec or (clip_duration * 0.5),
        credit_handle_override=credit_handle,
        credit_cta_override=credit_cta
    )
    print(f"[pipeline] Generated kinetic ASS subtitles: {ass_path}")

    # 5. Rendering Engine Execution (Remotion or FFmpeg)
    if engine == "remotion":
        print(f"\n[pipeline:engine] Using Remotion Shorts rendering engine (isolated React After Effects style)...")

        # Slice source clip if start_sec > 0 or clip_duration < total_media_dur
        source_slice_path = os.path.join(temp_dir, f"{base_name}_remotion_slice.mp4")
        if start_sec > 0 or clip_duration < (total_media_dur - 0.5):
            if os.path.isfile(source_slice_path):
                try:
                    os.remove(source_slice_path)
                except Exception:
                    pass
            cmd_slice = [
                FFMPEG_BIN, "-y",
                "-ss", f"{start_sec:.3f}",
                "-t", f"{clip_duration:.3f}",
                "-i", input_media,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
                "-c:a", "aac", "-b:a", "192k",
                source_slice_path
            ]
            run_res = subprocess.run(cmd_slice, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if run_res.returncode != 0:
                print(f"[pipeline:slice:warning] ffmpeg slice error: {run_res.stderr[-300:]}")
            remotion_input = source_slice_path if os.path.isfile(source_slice_path) else input_media
        else:
            remotion_input = input_media

        # Resolve BGM settings
        final_bgm_track = None if (bgm and bgm.lower() == "none") else style_cfg.get("bgm_track")
        final_bgm_vol = 0.0 if (bgm and bgm.lower() == "none") else 0.055

        output_stem = os.path.splitext(output_path)[0]
        persistent_manifest_path = f"{output_stem}.manifest.json"

        manifest = build_clip_manifest(
            source_clip_path=remotion_input,
            raw_words=words_data,
            output_manifest_path=persistent_manifest_path,
            facecam_box=style_cfg.get("facecam_crop"),
            hook_text=hook_title if (hook_title and hook_title.strip()) else None,
            peak_sec=peak_rel_sec,
            game_badge=game,
            watermark="CLIPHAVOC",
            streamer_name=target_creator,
            region=region,
            bgm_path=final_bgm_track,
            bgm_volume=final_bgm_vol,
            ai_director_data=ai_director_result,
            campaign=effective_campaign,
            sfx_cues=[] if (no_sfx or effective_campaign == "lacy") else ai_director_result.get("sfxCues", []),
            style_config=style_cfg_merged,
            layout_ranges=layout_ranges,
            hook_card={
                "enabled": True,
                "text": hook_title.strip().replace("*", "").upper(),
                "bgColor": "#FFFFFF",
                "textColor": "#000000",
                "borderRadius": 24,
                "fontSize": 38,
                "x": 540,
                "y": 140,
                "maxWidth": 880,
                "durationSec": 4.5
            } if (hook_title and hook_title.strip()) else None
        )

        if stills:
            sheet_path = f"{output_stem}_sheet.jpg"
            print(f"\n[pipeline:stills] Rendering safe-zone review sheet -> {sheet_path}")
            render_still_review_sheet(persistent_manifest_path, sheet_path)
            return {
                "status": "stills_rendered",
                "sheet_path": sheet_path,
                "manifest_path": persistent_manifest_path
            }

        if dry_run:
            print("\n[pipeline:dry-run] Remotion Validation Succeeded!")
            print(f"[pipeline:dry-run] Engine: remotion")
            print(f"[pipeline:dry-run] Manifest: {persistent_manifest_path}")
            return {
                "status": "dry_run_success",
                "engine": "remotion",
                "manifest": manifest,
                "output_path": output_path
            }

        # Render via Remotion CLI
        render_with_remotion(
            manifest_path=persistent_manifest_path,
            output_mp4=output_path,
            composition_id="ClipHavocShort"
        )
    else:
        # Default FFmpeg Rendering
        # 5. Build Filtergraphs
        v_graph, extra_v_inputs = build_decoupled_visual_filtergraph(
            style_cfg=style_cfg,
            source_w=source_w,
            source_h=source_h,
            clip_duration=clip_duration,
            fps=fps,
            ass_path=ass_path,
            hook_card_png=hook_card_png
        )

        a_graph, extra_a_inputs = build_decoupled_audio_filtergraph(
            style_cfg=style_cfg,
            clip_duration=clip_duration
        )

        combined_filter_complex = f"{v_graph};{a_graph}"

        # Build FFmpeg command
        cmd = [
            FFMPEG_BIN, "-y",
            "-ss", f"{start_sec:.3f}",
            "-t", f"{clip_duration:.3f}",
            "-i", input_media
        ]
        for ext_v in extra_v_inputs:
            cmd.extend(["-i", ext_v])
        for ext_a in extra_a_inputs:
            cmd.extend(["-i", ext_a])

        cmd.extend([
            "-filter_complex", combined_filter_complex,
            "-map", "[v_out]",
            "-map", "[a_out]",
            "-c:a", "aac",
            "-b:a", "192k",
            "-ar", "48000",
            "-shortest"
        ])

        nvenc_args = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20", "-pix_fmt", "yuv420p"]
        cpu_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]

        final_cmd_nvenc = cmd + nvenc_args + [output_path]
        final_cmd_cpu = cmd + cpu_args + [output_path]

        if dry_run:
            print("\n[pipeline:dry-run] Validation Succeeded!")
            print(f"[pipeline:dry-run] Style : {chosen_style_key}")
            print(f"[pipeline:dry-run] Credit: {credit_cfg.get('credit_name')}")
            print(f"[pipeline:dry-run] Output: {output_path}")
            print(f"[pipeline:dry-run] Filter Complex:\n{combined_filter_complex[:400]}...")
            return {
                "status": "dry_run_success",
                "style": chosen_style_key,
                "credit": credit_cfg.get("credit_name"),
                "output_path": output_path
            }

        # 6. Execute FFmpeg Rendering
        print(f"[pipeline] Executing render with h264_nvenc -> {output_path}")
        res = subprocess.run(final_cmd_nvenc, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        if res.returncode != 0:
            print(f"[pipeline] Notice: h264_nvenc failed ({res.stderr[:200]}). Falling back to libx264...")
            res = subprocess.run(final_cmd_cpu, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"FFmpeg render failed with code {res.returncode}: {res.stderr}")

    # 7. Verify A/V Sync
    out_probe = probe_media(output_path)
    av_sync_offset = out_probe["av_sync_offset_ms"]
    print(f"[pipeline] Render Complete! Resolution: {out_probe['width']}x{out_probe['height']}, Dur: {out_probe['duration']}s, A/V offset: {av_sync_offset}ms")

    # 7b. Pure-FFmpeg Broadcast Audio Mastering & Audio QA Gate + Companion SRT Export
    qa_res = None
    if not dry_run and os.path.isfile(output_path):
        if not skip_master:
            from workflow.audio_master import master_and_remux
            try:
                master_and_remux(output_path, output_path, target_lufs=-14.0)
            except Exception as e:
                print(f"[pipeline:master:warning] Broadcast mastering error: {e}")

        try:
            from workflow.core.hinglish_captions import export_srt
            srt_words = (manifest.get("words") if engine == "remotion" else words_data) or []
            srt_path = f"{os.path.splitext(output_path)[0]}.srt"
            export_srt(srt_words, srt_path)
            print(f"[pipeline] Exported companion captions: {srt_path}")
        except Exception as e:
            print(f"[pipeline:srt:warning] Companion SRT export error: {e}")

        from workflow.audio_qa import measure_audio_qa
        try:
            qa_res = measure_audio_qa(output_path, is_master=not skip_master)
            print(f"\n{qa_res['qa_line']}")
            if qa_res.get("warnings"):
                for w in qa_res["warnings"]:
                    print(f"  [WARN] {w}")
        except Exception as e:
            qa_res = None
            print(f"[pipeline:audio_qa:warning] Audio QA measurement error: {e}")

    # 8. Deliver Companion Metadata with Approval Gate
    meta = credit_cfg.get("social_metadata", {})
    tags_list = meta.get("campaign_tags", ["#KaiCenat", "#Gaming", "#GTA6", "#GamingClips", "#Shorts"])

    # Detect streamer name and customize hashtags
    if streamer_name and streamer_name.strip():
        streamer_display = streamer_name.strip()
    else:
        input_lower = (input_media + " " + output_path).lower()
        if "jynxzi" in input_lower or "pxsnpt1gnus" in input_lower:
            streamer_display = "Jynxzi"
        elif "kai" in input_lower or "5tdj53io" in input_lower:
            streamer_display = "Kai Cenat"
        elif "speed" in input_lower:
            streamer_display = "IShowSpeed"
        elif "caseoh" in input_lower:
            streamer_display = "CaseOh"
        elif "xqc" in input_lower:
            streamer_display = "xQc"
        else:
            streamer_display = "GTA 6"

    tags_list = [f"#{streamer_display.replace(' ', '')}", "#GTA6", "#Gaming", "#GamingClips", "#Shorts"]
    title, desc = generate_viral_title_and_desc(effective_hook, streamer_name=streamer_display)

    # Apply Gemini AI director metadata if available
    ai_meta = ai_director_result.get("metadata", {})
    if ai_meta.get("title"):
        title = ai_meta["title"]
    if ai_meta.get("description"):
        desc = ai_meta["description"]
    if ai_meta.get("hashtags"):
        tags_list = ai_meta["hashtags"]

    if is_lacy:
        if "lacy" not in title.lower():
            title = f"Lacy {title}"
        if "lacy" not in desc.lower():
            desc = f"Lacy brings the absolute funniest reactions to GTA 6! {desc}"
        if not any(h.upper() in ("#LACY", "#LACYSTREAM") for h in tags_list):
            tags_list.insert(0, "#LACY")

    meta_payload = {
        "output_video": output_path,
        "title": title,
        "description": desc,
        "hook_text": effective_hook if should_render_hook_card else None,
        "creator": creator_name or streamer_display,
        "region": region,
        "game": game,
        "campaign": effective_campaign,
        "hashtags": tags_list,
        "duration_seconds": round(out_probe["duration"], 2),
        "av_sync_offset_ms": av_sync_offset,
        "style_used": chosen_style_key,
        "engine_used": engine,
        "credit_used": credit_cfg.get("credit_name"),
        "resolution": f"{out_probe['width']}x{out_probe['height']}",
        "preset_used": chosen_preset_name,
        "style_prompt": style_prompt,
        "style_diff": style_diff,
        "dead_air_cuts": num_dead_air_cuts,
        "sfx_cues": ai_director_result.get("sfxCues", []),
        "ai_model_used": ai_director_result.get("model_used") or ai_director_result.get("_model_used", "heuristic"),
        "audio_qa": {
            "integrated_lufs": qa_res["integrated_lufs"],
            "true_peak_dbtp": qa_res["true_peak_dbtp"],
            "lra_lu": qa_res["lra_lu"],
            "status": qa_res["status"],
            "warnings": qa_res["warnings"]
        } if qa_res else None,
        "approved": False  # Approval gate required before Zernio scheduling
    }

    meta_path = os.path.splitext(output_path)[0] + "_metadata.json"
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta_payload, f, indent=2)

    print(f"\n[pipeline:metadata] Short Title      : {title}")
    print(f"[pipeline:metadata] Short Description:\n{desc}")
    print(f"[pipeline:metadata] Companion Metadata saved -> {meta_path}\n")
    return meta_payload

# ---------------------------------------------------------------------------
# CLI Interface
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Production 1080x1920 Viral Short Creation Pipeline (Decoupled)")
    parser.add_argument("--input", "-i", default=None, help="Path to input video file or stream URL")
    parser.add_argument("--restyle", default=None, help="Path to existing manifest.json to restyle without re-transcribing")
    parser.add_argument("--stills", action="store_true", default=False, help="Render fast JPEG contact sheet with safe zones and exit")
    parser.add_argument("--layout", default=None, choices=["split_50_50", "split_42_58", "fullscreen", "blurred_pillarbox"], help="Layout override")
    parser.add_argument("--brand-kit", default=None, help="Path to optional client brand kit JSON")
    parser.add_argument("--output", "-o", default=os.path.join(_REPO_ROOT, "output", "viral_short.mp4"), help="Path to output vertical short MP4")
    parser.add_argument(
        "--style", "-st",
        choices=["viral_split_topcam", "viral_box_hook", "viral_gameplay_fill", "auto"],
        default="auto",
        help="Visual style: viral_split_topcam, viral_box_hook, viral_gameplay_fill, or auto (default: auto)"
    )
    parser.add_argument(
        "--credit", "-cr",
        default="none",
        help="Creator credit / campaign branding: none, kai_cenat, or path to credit JSON (default: none)"
    )
    parser.add_argument("--credit-handle", help="Optional inline creator handle override (e.g. '@KaiCenat')")
    parser.add_argument("--credit-cta", help="Optional inline creator CTA override (e.g. 'Follow on Twitch @KaiCenat')")
    parser.add_argument(
        "--spoken-language",
        choices=["auto", "en", "hi"],
        default="auto",
        help="Spoken audio language for transcription: auto, en, or hi (default: auto)"
    )
    parser.add_argument(
        "--hook-mode",
        choices=["auto", "off", "force"],
        default="auto",
        help="Hook card mode: auto (default), off (omit hook box), force (always render hook box)"
    )
    parser.add_argument("--creator", help="Creator name from profiles/creators.json (e.g. CarryisLive, Jynxzi)")
    parser.add_argument("--region", choices=["intl", "in"], default="intl", help="Creator region: intl or in (default: intl)")
    parser.add_argument("--game", default="GTA 6", help="Game name: 'GTA 6', 'GTA 5', or 'Other' (default: GTA 6)")
    parser.add_argument(
        "--engine",
        choices=["ffmpeg", "remotion"],
        default="ffmpeg",
        help="Rendering engine: ffmpeg (default, fast local NVENC) or remotion (isolated After Effects-style React engine)"
    )
    parser.add_argument("--profile", "-p", help="Backwards compatibility alias for --style or profile path")
    parser.add_argument("--start", "-s", type=float, default=0.0, help="Clip start time in seconds (default: 0.0)")
    parser.add_argument("--duration", "-d", type=float, default=34.0, help="Clip duration in seconds (default: 34.0)")
    parser.add_argument("--hook-text", "--hook", dest="hook_text", help="Custom text for hook card (split) or 2-line top headline (box)")
    parser.add_argument("--facecam-crop", help="Explicit facecam crop y1,y2,x1,x2 override (e.g. '485,925,0,619')")
    parser.add_argument("--streamer", help="Streamer display name (e.g. 'Jynxzi', 'Kai Cenat', 'IShowSpeed')")
    parser.add_argument("--peak", type=float, help="Timestamp of audio excitement peak")
    parser.add_argument("--words-json", help="Path to precomputed Whisper words JSON")
    parser.add_argument("--campaign", default=None, help="Campaign compliance mode (e.g. 'lacy' for Reach zero-logo)")
    parser.add_argument("--bgm", default="auto", help="BGM track: auto (default), none (zero BGM), or path to audio file")
    parser.add_argument("--preset", default=None, help="Preset name: gaming_hype, reach_zero_logo, clean_authority, or path to JSON")
    parser.add_argument("--style-prompt", default=None, help="Natural language style adjustment prompt (e.g. 'bigger yellow active highlight')")
    parser.add_argument("--trim-dead-air", dest="trim_dead_air", action="store_true", default=None, help="Force surgical dead-air trimming")
    parser.add_argument("--no-trim-dead-air", dest="no_trim_dead_air", action="store_true", default=False, help="Disable dead-air trimming")
    parser.add_argument("--no-sfx", action="store_true", default=False, help="Completely disable sound effects (zero SFX cues)")
    parser.add_argument("--skip-master", action="store_true", default=False, help="Skip pure-FFmpeg broadcast mastering")
    parser.add_argument("--no-ai", action="store_true", help="Disable Gemini AI director and force heuristic fallback mode")
    parser.add_argument("--dry-run", action="store_true", help="Validate configs and build filtergraphs without rendering")

    args = parser.parse_args()

    if not args.input and not args.restyle:
        parser.error("Either --input / -i or --restyle must be provided.")

    style_choice = args.style
    credit_choice = args.credit
    if args.profile:
        if "box" in args.profile:
            style_choice = "viral_box_hook"
        elif "fill" in args.profile:
            style_choice = "viral_gameplay_fill"
        elif "split" in args.profile or "kai" in args.profile:
            style_choice = "viral_split_topcam"
        if "kai" in args.profile:
            credit_choice = "kai_cenat"

    parsed_crop = None
    if args.facecam_crop:
        try:
            parsed_crop = [int(v.strip()) for v in args.facecam_crop.split(",")]
        except Exception:
            pass

    render_viral_short(
        input_media=args.input or "",
        output_path=args.output,
        style_name=style_choice,
        credit_name=credit_choice,
        credit_handle=args.credit_handle,
        credit_cta=args.credit_cta,
        start_sec=args.start,
        duration_sec=args.duration,
        hook_title=args.hook_text,
        peak_rel_sec=args.peak,
        spoken_language=args.spoken_language,
        words_json_path=args.words_json,
        facecam_crop=parsed_crop,
        streamer_name=args.streamer or args.creator,
        hook_mode=args.hook_mode,
        creator_name=args.creator,
        region=args.region,
        game=args.game,
        engine=args.engine,
        no_ai=args.no_ai,
        dry_run=args.dry_run,
        campaign=args.campaign,
        bgm=args.bgm,
        preset=args.preset,
        style_prompt=args.style_prompt,
        trim_dead_air_flag=False if args.no_trim_dead_air else (True if args.trim_dead_air else None),
        skip_master=args.skip_master,
        layout=args.layout,
        stills=args.stills,
        brand_kit=args.brand_kit,
        restyle_manifest_path=args.restyle,
        no_sfx=args.no_sfx
    )

if __name__ == "__main__":
    main()
