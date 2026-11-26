"""
NPC Chaos Runner (mode="npc_chaos").
Targets no-commentary gameplay for funny NPC dialogue, arguments, and fights:
  1. Keeps 100% live in-game NPC audio + NPC captions (TTS strictly OFF).
  2. Audio DSP epoch analysis ('bang' impulse bursts + vocal shout/screaming spikes).
  3. Hardware-accelerated video slicing with frozen-frame detection.
  4. Precise GOP keyframe sync via PCM cross-correlation alignment.
  5. Defaults to layoutPreset="full_game" and preEffect.preset="bw_zoom_freeze".
"""

import json
import os
import re
import subprocess
from typing import Any, Dict, List, Optional

import numpy as np

from workflow.core.audio_dsp import (
    align_slice_by_pcm_correlation,
    compute_audio_dsp_epochs,
    stream_audio_pcm_8k,
)
from workflow.core.fast_ingest import (
    apply_glossary,
    detect_audio_energy_windows,
    download_youtube_audio_resilient,
    download_youtube_video_slice_resilient,
    fetch_youtube_word_captions,
    select_safe_whisper_model,
)
from workflow.core.hinglish_captions import (
    derive_video_id,
    load_cached_transcript,
    process_hinglish_captions,
    save_cached_transcript,
    transcribe_with_cache,
)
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


def run_npc_chaos(
    url_or_path: str,
    output_dir: str = "output/npc_chaos",
    words_to_avoid: Optional[List[str]] = None,
    preset: str = "full_game",
    pre_effect: str = "bw_zoom_freeze",
    start: Optional[float] = None,
    end: Optional[float] = None,
    render: bool = False,
    game_badge: str = "GTA 6 NPC",
    watermark: str = "CLIPHAVOC",
    hook_text: Optional[str] = None,
    glossary_dict: Optional[Dict[str, str]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute NPC Chaos pipeline targeting funny NPC dialogue/fights."""
    os.makedirs(output_dir, exist_ok=True)
    is_yt = is_youtube_url(url_or_path)
    video_id = derive_video_id(url_or_path)
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    tmp_dir = os.path.join(repo_root, "output", "tmp", video_id)
    os.makedirs(tmp_dir, exist_ok=True)

    print(f"[npc_chaos] Ingesting gameplay source: {url_or_path} (tmp={tmp_dir})")

    # 1. Cache-first transcript or fast-path YouTube captions
    words: Optional[List[Dict[str, Any]]] = load_cached_transcript(video_id)
    if not words and is_yt:
        words = fetch_youtube_word_captions(url_or_path, out_dir=tmp_dir)
        if words:
            save_cached_transcript(video_id, words, meta={"source": "youtube_json3"})

    # 2. Audio Ingestion (inside output/tmp/<video_id>/)
    if is_yt:
        audio_path = download_youtube_audio_resilient(url_or_path, output_dir=tmp_dir)
    else:
        audio_path = os.path.join(tmp_dir, "gameplay_audio.wav")
        if not os.path.exists(audio_path):
            cmd = [
                FFMPEG_BIN,
                "-y",
                "-i",
                url_or_path,
                "-vn",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                audio_path,
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # 3. Cache-verified Whisper Fallback if needed
    if not words:
        model_size = select_safe_whisper_model()
        print(f"[npc_chaos] Transcribing NPC dialogue with Whisper ({model_size})...")
        words = transcribe_with_cache(
            audio_or_video_path=audio_path,
            video_id=video_id,
            preferred_model=model_size,
        )
        print(f"[npc_chaos] Transcribed {len(words)} dialogue words.")

    # Apply 5-layer Hinglish gate & game glossary normalization
    if words:
        words = process_hinglish_captions(words, glossary_dict=glossary_dict, use_ai_repair=False)

    # 4. Audio DSP Epoch Analysis ('bang' sub-bass + vocal shout/screaming spikes)
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[npc_chaos] Using explicit timestamps: {win_start:.2f}s - {win_end:.2f}s")
    else:
        print("[npc_chaos] Analyzing audio DSP for chaos bursts (bang impulse + vocal shouts)...")
        try:
            pcm_8k = stream_audio_pcm_8k(audio_path)
            dsp = compute_audio_dsp_epochs(pcm_8k)
            # Chaos score highlights physical impacts (gunshots/crashes/punches) and loud shouts
            chaos_score = (dsp["bang"] * 0.45) + (dsp["shout_ratio"] * 0.40) + (dsp["z_norm"] * 0.15)
            total_sec = len(chaos_score)
        except Exception as dsp_err:
            print(f"[npc_chaos] DSP error ({dsp_err}); falling back to standard loudness.")
            chaos_score = None
            total_sec = 0

        windows = detect_audio_energy_windows(
            audio_path,
            top_k=12,
            words_to_avoid=words_to_avoid,
            words=words,
        )

        if chaos_score is not None and len(chaos_score) > 0 and windows:
            for w in windows:
                s_idx = max(0, int(w["start"]))
                e_idx = min(total_sec, int(w["end"]))
                if e_idx > s_idx:
                    c_mean = float(np.mean(chaos_score[s_idx:e_idx]))
                else:
                    c_mean = float(chaos_score[min(s_idx, total_sec - 1)])
                w["score"] = round(0.4 * w["score"] + 0.6 * c_mean, 3)

            windows.sort(key=lambda x: x["score"], reverse=True)

        if windows:
            best_win = windows[0]
            win_start, win_end = best_win["start"], best_win["end"]
            print(
                f"[npc_chaos] Winning NPC confrontation: {win_start:.2f}s - {win_end:.2f}s "
                f"(Chaos score: {best_win['score']:.4f})"
            )
        else:
            win_start, win_end = 0.0, min(30.0, float(len(words) * 0.4 if words else 30.0))

    # 5. Precise HD Video Slicing into output/tmp/
    encoder = probe_best_h264_encoder()
    video_slice_path = os.path.join(tmp_dir, "source_clip.mp4")

    if is_yt:
        print(f"[npc_chaos] Slicing gameplay video from YouTube ({win_start:.1f}s to {win_end:.1f}s)...")
        download_youtube_video_slice_resilient(
            url_or_path,
            win_start,
            win_end,
            video_slice_path,
            temp_dir=tmp_dir,
        )
    else:
        print(f"[npc_chaos] Slicing local file via {encoder} ({win_start:.1f}s to {win_end:.1f}s)...")
        slice_dur = win_end - win_start
        enc_args = get_encoder_video_args(encoder)
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-ss",
            str(win_start),
            "-i",
            url_or_path,
            "-t",
            str(slice_dur),
            *enc_args,
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-avoid_negative_ts",
            "make_zero",
            video_slice_path,
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # 6. Frozen-Frame Safety Check
    if is_frozen_clip(video_slice_path):
        print("[npc_chaos:warning] Video slice detected as frozen (pause menu / loading screen).")

    # 7. Sample-Accurate GOP Keyframe Sync via PCM Cross-Correlation
    align_info = align_slice_by_pcm_correlation(
        master_audio_path=audio_path,
        slice_video_path=video_slice_path,
        requested_start_sec=win_start,
    )
    effective_start = align_info["real_start_sec"]
    drift_sec = align_info["drift_sec"]

    # 8. Sliced NPC Word Captions
    sliced_words: List[Dict[str, Any]] = []
    if words:
        for w in words:
            if effective_start <= w["start"] <= (effective_start + (win_end - win_start)):
                sliced_words.append(
                    {
                        "text": w.get("text") or w.get("word") or "",
                        "start": max(0.0, round(w["start"] - effective_start, 3)),
                        "end": max(0.05, round(w["end"] - effective_start, 3)),
                        "style": "scream" if any(p in (w.get("text") or w.get("word") or "") for p in ["!", "?", "*"]) else "normal",
                    }
                )

    # Determine default hook text from first NPC line if not provided
    effective_hook = hook_text
    if not effective_hook and sliced_words:
        first_few = [w["text"] for w in sliced_words[:4]]
        effective_hook = " ".join(first_few).upper()

    # 9. Pre-Effect Configuration (defaults to bw_zoom_freeze)
    has_pe = pre_effect.strip().lower() not in ("", "none", "false")
    pre_effect_dict = {
        "enabled": has_pe,
        "preset": pre_effect if has_pe else "bw_zoom_freeze",
        "durationSec": 1.5,
        "sourceOffsetSec": 0.0,
        "zoomFrom": 1.05,
        "zoomTo": 1.25,
        "hookText": effective_hook or "NPC LOST IT 😂",
        "sfx": "",
    }

    # 10. Build Remotion Manifest (TTS strictly OFF, 100% live in-game audio)
    eff_prepare_only = bool(kwargs.get("prepare_only", False))
    eff_render = bool(render) and not eff_prepare_only
    raw_name = str(kwargs.get("output_name") or "").strip()
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw_name) if raw_name else ""
    manifest_filename = f"{clean_stem}.manifest.json" if clean_stem else "clip.manifest.json"
    manifest_stem = manifest_filename[:-14]
    manifest_path = os.path.join(output_dir, manifest_filename)
    clip_tmp_dir = os.path.join(repo_root, "output", "tmp", manifest_stem)
    os.makedirs(clip_tmp_dir, exist_ok=True)
    frame_jpg = extract_preview_frame(
        video_slice_path,
        os.path.join(clip_tmp_dir, "editor_frame.jpg"),
        timestamp_sec=1.0,
    )
    clip_status = "exported" if eff_render else "draft"

    manifest = build_clip_manifest(
        source_clip_path=video_slice_path,
        raw_words=sliced_words,
        output_manifest_path=manifest_path,
        hook_text=effective_hook,
        game_badge=game_badge,
        watermark=watermark,
        layout_preset=preset,  # defaults to "full_game"
        pre_effect=pre_effect_dict,
        mode="npc_chaos",
        status=clip_status,
        source_clip_path_meta=os.path.abspath(video_slice_path),
        source_frame_path=frame_jpg,
        skip_panes=eff_prepare_only,
    )
    print(f"[npc_chaos] Manifest ({clip_status}) generated: {manifest_path}")

    # 11. Headless Render if requested
    rendered_mp4: Optional[str] = None
    if eff_render:
        mp4_filename = f"{manifest_stem}.mp4" if clean_stem else "rendered_short.mp4"
        rendered_mp4 = os.path.join(output_dir, mp4_filename)
        print(f"[npc_chaos] Triggering headless Remotion render: {rendered_mp4}...")
        render_with_remotion(manifest_path, rendered_mp4)
        print(f"[npc_chaos] Render complete: {rendered_mp4}")

    print(f"CLIPHAVOC_CLIPS_JSON:{json.dumps([manifest_stem])}")
    return {
        "mode": "npc_chaos",
        "status": clip_status,
        "clip_ids": [manifest_stem],
        "manifest_path": manifest_path,
        "manifest": manifest,
        "video_path": video_slice_path,
        "rendered_mp4": rendered_mp4,
        "start": effective_start,
        "end": win_end,
        "keyframe_drift_sec": drift_sec,
        "words_count": len(sliced_words),
    }
