"""
Stream Clip Runner (mode="stream_clip").
Audio-first ingest path: fast yt-dlp json3 word captions + audio energy window detection +
Whisper fallback + precise video slicing. TTS strictly OFF.
"""

import os
import subprocess
from typing import Any, Dict, List, Optional

from workflow.core.fast_ingest import (
    detect_audio_energy_windows,
    fetch_youtube_word_captions,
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
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute audio-first stream clip pipeline."""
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
        print("[stream_clip] Downloading audio-only stream...")
        audio_path = download_youtube_audio(url_or_path, output_dir=output_dir)
    else:
        # Local video or audio file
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

    # 3. Whisper Fallback if needed
    if not words:
        print("[stream_clip] Running Whisper transcription on audio...")
        whisper_model = get_whisper_model("base")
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

    # 4. Energy Spike Windows & Moment Selection
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[stream_clip] Using explicit user timestamps: {win_start:.2f}s - {win_end:.2f}s")
    else:
        print("[stream_clip] Detecting audio loudness energy spikes...")
        windows = detect_audio_energy_windows(
            audio_path,
            top_k=12,
            words_to_avoid=words_to_avoid,
            words=words,
        )
        if windows:
            best_win = windows[0]
            win_start, win_end = best_win["start"], best_win["end"]
            print(
                f"[stream_clip] Selected peak window: {win_start:.2f}s - {win_end:.2f}s "
                f"(RMS score: {best_win['score']:.4f})"
            )
        else:
            win_start, win_end = 0.0, min(30.0, float(len(words) * 0.4 if words else 30.0))
            print(f"[stream_clip] Falling back to default window: {win_start:.2f}s - {win_end:.2f}s")

    # 5. Precise Video Slicing
    video_slice_path = os.path.join(output_dir, "source_clip.mp4")
    if is_yt:
        print(f"[stream_clip] Slicing HD video from YouTube: {win_start}s to {win_end}s...")
        download_youtube_video_slice(
            url_or_path,
            win_start,
            win_end,
            video_slice_path,
        )
    else:
        print(f"[stream_clip] Slicing local file with FFmpeg: {win_start}s to {win_end}s...")
        slice_dur = win_end - win_start
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-ss",
            str(win_start),
            "-i",
            url_or_path,
            "-t",
            str(slice_dur),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-avoid_negative_ts",
            "make_zero",
            video_slice_path,
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # 6. Slice and normalize word captions
    sliced_words: List[Dict[str, Any]] = []
    if words:
        for w in words:
            if win_start <= w["start"] <= win_end:
                sliced_words.append(
                    {
                        "text": w["word"],
                        "start": max(0.0, round(w["start"] - win_start, 3)),
                        "end": max(0.05, round(w["end"] - win_start, 3)),
                        "style": "normal",
                    }
                )

    # 7. Configure Pre-Effect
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

    # 8. Build Remotion Manifest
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

    # 9. Headless Render if requested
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
        "start": win_start,
        "end": win_end,
        "words_count": len(sliced_words),
    }
