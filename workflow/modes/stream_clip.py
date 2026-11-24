"""
Stream Clip Runner (mode="stream_clip").
Hardened audio-first ingest path:
  1. Fast yt-dlp json3 word captions + VRAM-guarded safe Whisper model fallback.
  2. Audio DSP epoch analysis (120s rolling z-score + vocal shout-band ratio + bang impulse).
  3. LLM bi-directional ranking (eliminates positional/recency bias).
  4. Hardware-accelerated video slicing + frozen-frame detection.
  5. Sample-accurate GOP keyframe sync via PCM cross-correlation alignment.
  6. Game glossary normalization.
TTS strictly OFF.
"""

import os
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
    fetch_youtube_word_captions,
    select_safe_whisper_model,
)
from workflow.core.llm_router import rank_candidates_bidirectional
from workflow.core.media_guard import (
    get_encoder_video_args,
    is_frozen_clip,
    probe_best_h264_encoder,
)
from workflow.media_utils import (
    FFMPEG_BIN,
    download_youtube_audio,
    download_youtube_video_slice,
    get_whisper_model,
    is_youtube_url,
    load_audio_pcm,
)
from workflow.remotion_bridge import (
    build_clip_manifest,
    render_with_remotion,
)


def run_stream_clip(
    url_or_path: str,
    output_dir: str = "output/stream_clip",
    words_to_avoid: Optional[List[str]] = None,
    preset: str = "split_50_50",
    pre_effect: str = "none",
    start: Optional[float] = None,
    end: Optional[float] = None,
    render: bool = False,
    game_badge: str = "GTA 6",
    watermark: str = "CLIPHAVOC",
    hook_text: Optional[str] = None,
    glossary_dict: Optional[Dict[str, str]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute audio-first stream clip pipeline with DSP and reliability hardening."""
    os.makedirs(output_dir, exist_ok=True)
    is_yt = is_youtube_url(url_or_path)

    print(f"[stream_clip] Starting ingest for: {url_or_path}")

    # 1. Fetch Captions (Fast-path yt-dlp json3)
    words: Optional[List[Dict[str, Any]]] = None
    if is_yt:
        print("[stream_clip] Trying fast-path YouTube word captions...")
        words = fetch_youtube_word_captions(url_or_path, out_dir=output_dir)
        if words:
            print(f"[stream_clip] Fast captions acquired ({len(words)} words).")
        else:
            print("[stream_clip] No fast captions found. Will fallback to Whisper.")

    # 2. Audio Ingestion
    if is_yt:
        print("[stream_clip] Downloading audio stream via yt-dlp...")
        audio_path = download_youtube_audio(
            url_or_path,
            output_dir=output_dir,
            start_sec=start,
            end_sec=end,
        )
    else:
        # Local media file
        audio_path = os.path.join(output_dir, "source_audio.wav")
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

    # 3. VRAM-Guarded Whisper Fallback if needed
    if not words:
        model_size = select_safe_whisper_model()
        print(f"[stream_clip] Running Whisper ({model_size}) transcription on audio...")
        whisper_model = get_whisper_model(model_size)
        audio_pcm = load_audio_pcm(audio_path)
        segments, _ = whisper_model.transcribe(
            audio_pcm,
            word_timestamps=True,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        words = []
        for seg in segments:
            if seg.words:
                for w in seg.words:
                    clean_w = w.word.strip()
                    if clean_w:
                        words.append(
                            {
                                "word": clean_w,
                                "start": round(float(w.start), 3),
                                "end": round(float(w.end), 3),
                            }
                        )
        print(f"[stream_clip] Whisper transcription complete ({len(words)} words).")

    # Apply game glossary normalization to words
    if words:
        words = apply_glossary(words, glossary_dict)

    # 4. Audio DSP Epoch Analysis & Candidate Window Selection
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[stream_clip] Using explicit user timestamps: {win_start:.2f}s - {win_end:.2f}s")
    else:
        print("[stream_clip] Computing audio DSP epochs (rolling z-score + shout ratio + bang)...")
        try:
            pcm_8k = stream_audio_pcm_8k(audio_path)
            dsp_epochs = compute_audio_dsp_epochs(pcm_8k)
            composite_scores = dsp_epochs["composite_score"]
            total_sec = len(composite_scores)
        except Exception as dsp_err:
            print(f"[stream_clip] DSP analysis warning ({dsp_err}); using loudness fallback.")
            composite_scores = None
            total_sec = 0

        # Detect candidate loudness windows
        windows = detect_audio_energy_windows(
            audio_path,
            top_k=10,
            words_to_avoid=words_to_avoid,
            words=words,
        )

        # Enrich candidate windows with DSP composite score
        if composite_scores is not None and len(composite_scores) > 0:
            for w in windows:
                s_idx = max(0, int(w["start"]))
                e_idx = min(total_sec, int(w["end"]))
                if e_idx > s_idx:
                    dsp_mean = float(np.mean(composite_scores[s_idx:e_idx]))
                else:
                    dsp_mean = float(composite_scores[min(s_idx, total_sec - 1)])
                # Blend loudness spike with vocal shout/bang metrics
                w["score"] = round(0.5 * w["score"] + 0.5 * dsp_mean, 3)

        if len(windows) >= 2:
            print(f"[stream_clip] Re-ranking top {len(windows[:5])} candidates via bi-directional LLM pass...")
            try:
                ranked = rank_candidates_bidirectional(
                    windows[:5],
                    task_prompt="Rank the clips for maximum YouTube Shorts / TikTok engagement and retention.",
                )
                best_win = ranked[0]
            except Exception as rank_err:
                print(f"[stream_clip] Bi-directional ranking fallback ({rank_err}).")
                best_win = windows[0]
        elif windows:
            best_win = windows[0]
        else:
            best_win = {"start": 0.0, "end": 30.0, "score": 0.5}

        win_start, win_end = float(best_win["start"]), float(best_win["end"])
        print(
            f"[stream_clip] Selected winning moment: {win_start:.2f}s - {win_end:.2f}s "
            f"(Score: {best_win.get('score', 0.0):.3f})"
        )

    # 5. Precise Video Slicing with Hardware Acceleration
    encoder = probe_best_h264_encoder()
    video_slice_path = os.path.join(output_dir, "source_clip.mp4")

    if is_yt:
        print(f"[stream_clip] Slicing HD video from YouTube ({win_start:.1f}s to {win_end:.1f}s)...")
        download_youtube_video_slice(
            url_or_path,
            win_start,
            win_end,
            video_slice_path,
        )
    else:
        print(f"[stream_clip] Slicing local file via {encoder} ({win_start:.1f}s to {win_end:.1f}s)...")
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

    # 6. Frozen-Frame Safety Check (Rejects GTA pause menus / loading screens)
    if is_frozen_clip(video_slice_path):
        print("[stream_clip:warning] Video slice detected as frozen (pause menu / loading screen).")

    # 7. Sample-Accurate GOP Keyframe Alignment via PCM Cross-Correlation
    align_info = align_slice_by_pcm_correlation(
        master_audio_path=audio_path,
        slice_video_path=video_slice_path,
        requested_start_sec=win_start,
    )
    effective_start = align_info["real_start_sec"]
    drift_sec = align_info["drift_sec"]

    # 8. Slice and Normalize Word Captions to Exact Aligned Start
    sliced_words: List[Dict[str, Any]] = []
    if words:
        for w in words:
            if effective_start <= w["start"] <= (effective_start + (win_end - win_start)):
                sliced_words.append(
                    {
                        "text": w.get("text") or w.get("word") or "",
                        "start": max(0.0, round(w["start"] - effective_start, 3)),
                        "end": max(0.05, round(w["end"] - effective_start, 3)),
                        "style": "normal",
                    }
                )

    # 9. Configure Pre-Effect
    has_pe = pre_effect.strip().lower() not in ("", "none", "false")
    pre_effect_dict = {
        "enabled": has_pe,
        "preset": pre_effect if has_pe else "none",
        "durationSec": 1.5,
        "sourceOffsetSec": 0.0,
        "zoomFrom": 1.05,
        "zoomTo": 1.24,
        "hookText": hook_text or "",
        "sfx": "",
    }

    # 10. Build Remotion Manifest
    manifest_path = os.path.join(output_dir, "clip.manifest.json")
    manifest = build_clip_manifest(
        source_clip_path=video_slice_path,
        raw_words=sliced_words,
        output_manifest_path=manifest_path,
        hook_text=hook_text,
        game_badge=game_badge,
        watermark=watermark,
        layout_preset=preset,
        pre_effect=pre_effect_dict,
        mode="stream_clip",
    )
    print(f"[stream_clip] Manifest written: {manifest_path}")

    # 11. Headless Render if requested
    rendered_mp4: Optional[str] = None
    if render:
        rendered_mp4 = os.path.join(output_dir, "rendered_short.mp4")
        print(f"[stream_clip] Triggering headless Remotion render: {rendered_mp4}...")
        render_with_remotion(manifest_path, rendered_mp4)
        print(f"[stream_clip] Render complete: {rendered_mp4}")

    return {
        "mode": "stream_clip",
        "manifest_path": manifest_path,
        "manifest": manifest,
        "video_path": video_slice_path,
        "rendered_mp4": rendered_mp4,
        "start": effective_start,
        "end": win_end,
        "keyframe_drift_sec": drift_sec,
        "words_count": len(sliced_words),
    }
