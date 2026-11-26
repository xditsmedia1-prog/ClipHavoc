"""
Comparison Split Runner (mode="comparison_split").
Accepts two sources/timestamp ranges (Clip A top, Clip B bottom) with topLabel/bottomLabel.
Outputs a locked split_50_50 manifest with optional A/B game audio routing.
"""

import json
import os
import re
import subprocess
from typing import Any, Dict, List, Optional

from workflow.core.fast_ingest import download_youtube_video_slice_resilient
from workflow.core.hinglish_captions import derive_video_id
from workflow.core.media_guard import (
    get_encoder_video_args,
    is_frozen_clip,
    probe_best_h264_encoder,
)
from workflow.media_utils import (
    FFMPEG_BIN,
    is_youtube_url,
)
from workflow.remotion_bridge import (
    build_clip_manifest,
    extract_preview_frame,
    render_with_remotion,
)


def _slice_source(
    src: str,
    start_sec: float,
    end_sec: float,
    out_path: str,
    encoder: str,
    temp_dir: Optional[str] = None,
) -> str:
    """Slice a segment from YouTube or local media file."""
    if is_youtube_url(src):
        return download_youtube_video_slice_resilient(src, start_sec, end_sec, out_path, temp_dir=temp_dir)

    dur = end_sec - start_sec
    enc_args = get_encoder_video_args(encoder)
    cmd = [
        FFMPEG_BIN,
        "-y",
        "-ss",
        str(start_sec),
        "-i",
        src,
        "-t",
        str(dur),
        *enc_args,
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-avoid_negative_ts",
        "make_zero",
        out_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out_path


def run_comparison_split(
    source_a: str,
    source_b: Optional[str] = None,
    top_label: str = "BEFORE",
    bottom_label: str = "AFTER",
    output_dir: str = "output/comparison",
    start_a: float = 0.0,
    end_a: Optional[float] = None,
    start_b: float = 0.0,
    end_b: Optional[float] = None,
    duration_sec: float = 15.0,
    audio_source: str = "both",
    preset: str = "split_50_50",
    pre_effect: str = "none",
    render: bool = False,
    game_badge: str = "COMPARISON",
    watermark: str = "CLIPHAVOC",
    hook_text: Optional[str] = None,
    words_to_avoid: Optional[List[str]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute locked 50/50 comparison split pipeline."""
    os.makedirs(output_dir, exist_ok=True)
    encoder = probe_best_h264_encoder()
    actual_source_b = source_b if (source_b and source_b.strip()) else source_a
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    tmp_dir = os.path.join(repo_root, "output", "tmp", derive_video_id(source_a))
    os.makedirs(tmp_dir, exist_ok=True)

    # Resolve durations
    eff_end_a = end_a if (end_a is not None and end_a > start_a) else (start_a + duration_sec)
    eff_end_b = end_b if (end_b is not None and end_b > start_b) else (start_b + duration_sec)
    actual_dur = max(eff_end_a - start_a, eff_end_b - start_b)

    # 1. Slice Clip A (Top) into tmp_dir
    clip_a_path = os.path.join(tmp_dir, "clip_a_top.mp4")
    print(f"[comparison_split] Slicing Top Clip A ({start_a:.1f}s - {eff_end_a:.1f}s)...")
    _slice_source(source_a, start_a, eff_end_a, clip_a_path, encoder, temp_dir=tmp_dir)
    if is_frozen_clip(clip_a_path):
        print("[comparison_split:warning] Top Clip A is detected as frozen/static.")

    # 2. Slice Clip B (Bottom) into tmp_dir
    clip_b_path = os.path.join(tmp_dir, "clip_b_bottom.mp4")
    print(f"[comparison_split] Slicing Bottom Clip B ({start_b:.1f}s - {eff_end_b:.1f}s)...")
    _slice_source(actual_source_b, start_b, eff_end_b, clip_b_path, encoder, temp_dir=tmp_dir)
    if is_frozen_clip(clip_b_path):
        print("[comparison_split:warning] Bottom Clip B is detected as frozen/static.")

    # 3. Configure Comparison Object
    valid_audio_sources = {"top", "bottom", "both", "tts"}
    eff_audio_source = audio_source.lower() if audio_source.lower() in valid_audio_sources else "both"

    comparison_config = {
        "topLabel": top_label,
        "bottomLabel": bottom_label,
        "topSrc": clip_a_path,
        "bottomSrc": clip_b_path,
        "audioSource": eff_audio_source,
    }

    # 4. Configure Pre-Effect
    has_pe = pre_effect.strip().lower() not in ("", "none", "false")
    effective_hook = hook_text or f"{top_label} VS {bottom_label}"
    pre_effect_dict = {
        "enabled": has_pe,
        "preset": pre_effect if has_pe else "none",
        "durationSec": 1.5,
        "sourceOffsetSec": 0.0,
        "zoomFrom": 1.05,
        "zoomTo": 1.24,
        "hookText": effective_hook,
        "sfx": "",
    }

    # 5. Build Remotion Manifest
    eff_prepare_only = bool(kwargs.get("prepare_only", False))
    eff_render = bool(render) and not eff_prepare_only
    raw_name = str(kwargs.get("output_name") or "").strip()
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw_name) if raw_name else ""
    manifest_filename = f"{clean_stem}.manifest.json" if clean_stem else "clip.manifest.json"
    manifest_stem = manifest_filename[:-14]
    manifest_path = os.path.join(output_dir, manifest_filename)
    clip_tmp_dir = os.path.join(repo_root, "output", "tmp", manifest_stem)
    frame_jpg = extract_preview_frame(
        clip_a_path,
        os.path.join(clip_tmp_dir, "editor_frame.jpg"),
        timestamp_sec=0.5,
    )
    clip_status = "exported" if eff_render else "draft"

    manifest = build_clip_manifest(
        source_clip_path=clip_a_path,
        raw_words=[],
        output_manifest_path=manifest_path,
        game_badge=game_badge,
        watermark=watermark,
        layout_preset=preset,  # locked to split_50_50
        pre_effect=pre_effect_dict,
        mode="comparison_split",
        comparison=comparison_config,
        status=clip_status,
        source_clip_path_meta=os.path.abspath(clip_a_path),
        source_frame_path=frame_jpg,
        skip_panes=eff_prepare_only,
    )
    print(f"[comparison_split] Manifest ({clip_status}) written: {manifest_path}")

    # 6. Headless Render if requested
    rendered_mp4: Optional[str] = None
    if eff_render:
        mp4_filename = f"{manifest_stem}.mp4" if clean_stem else "rendered_short.mp4"
        rendered_mp4 = os.path.join(output_dir, mp4_filename)
        print(f"[comparison_split] Triggering headless Remotion render: {rendered_mp4}...")
        render_with_remotion(manifest_path, rendered_mp4)
        print(f"[comparison_split] Render complete: {rendered_mp4}")

    print(f"CLIPHAVOC_CLIPS_JSON:{json.dumps([manifest_stem])}")
    return {
        "mode": "comparison_split",
        "status": clip_status,
        "clip_ids": [manifest_stem],
        "manifest_path": manifest_path,
        "manifest": manifest,
        "clip_a_path": clip_a_path,
        "clip_b_path": clip_b_path,
        "rendered_mp4": rendered_mp4,
        "duration_sec": actual_dur,
        "comparison": comparison_config,
    }
