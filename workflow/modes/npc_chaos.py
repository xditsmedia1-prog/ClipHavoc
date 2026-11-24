"""
NPC Chaos Runner (mode="npc_chaos").
Targets no-commentary gameplay for funny NPC dialogue, arguments, and fights.
Keeps 100% live in-game NPC audio + NPC captions.
Defaults to layoutPreset="full_game" and preEffect.preset="bw_zoom_freeze". TTS strictly OFF.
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
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute NPC Chaos pipeline targeting funny NPC dialogue/fights."""
    os.makedirs(output_dir, exist_ok=True)
    is_yt = is_youtube_url(url_or_path)

    print(f"[npc_chaos] Ingesting gameplay source: {url_or_path}")

    # 1. Fetch Fast-path or Whisper Captions
    words: Optional[List[Dict[str, Any]]] = None
    if is_yt:
        words = fetch_youtube_word_captions(url_or_path, out_dir=output_dir)

    # 2. Audio Ingestion
    if is_yt:
        audio_path = download_youtube_audio(url_or_path, output_dir=output_dir)
    else:
        audio_path = os.path.join(output_dir, "gameplay_audio.wav")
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
        print("[npc_chaos] Transcribing NPC dialogue with Whisper...")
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
        print(f"[npc_chaos] Transcribed {len(words)} dialogue words.")

    # 4. Energy Spike Windows (NPC screaming, fighting, argument outbursts)
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[npc_chaos] Using explicit timestamps: {win_start:.2f}s - {win_end:.2f}s")
    else:
        print("[npc_chaos] Searching for NPC chaos / confrontation peaks...")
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
                f"[npc_chaos] Winning NPC confrontation: {win_start:.2f}s - {win_end:.2f}s "
                f"(RMS score: {best_win['score']:.4f})"
            )
        else:
            win_start, win_end = 0.0, min(30.0, float(len(words) * 0.4 if words else 30.0))

    # 5. Precise HD Video Slicing
    video_slice_path = os.path.join(output_dir, "source_clip.mp4")
    if is_yt:
        print(f"[npc_chaos] Slicing gameplay video: {win_start}s to {win_end}s...")
        download_youtube_video_slice(
            url_or_path,
            win_start,
            win_end,
            video_slice_path,
        )
    else:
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

    # 6. Sliced NPC Word Captions
    sliced_words: List[Dict[str, Any]] = []
    if words:
        for w in words:
            if win_start <= w["start"] <= win_end:
                sliced_words.append(
                    {
                        "text": w["word"],
                        "start": max(0.0, round(w["start"] - win_start, 3)),
                        "end": max(0.05, round(w["end"] - win_start, 3)),
                        "style": "scream" if any(p in w["word"] for p in ["!", "?", "*"]) else "normal",
                    }
                )

    # Determine default hook text from first NPC line if not provided
    effective_hook = hook_text
    if not effective_hook and sliced_words:
        first_few = [w["text"] for w in sliced_words[:4]]
        effective_hook = " ".join(first_few).upper()

    # 7. Pre-Effect Configuration (defaults to bw_zoom_freeze)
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

    # 8. Build Remotion Manifest (TTS strictly OFF, 100% live in-game audio)
    manifest_path = os.path.join(output_dir, "clip.manifest.json")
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
    )
    print(f"[npc_chaos] Manifest generated: {manifest_path}")

    # 9. Headless Render if requested
    rendered_mp4: Optional[str] = None
    if render:
        rendered_mp4 = os.path.join(output_dir, "rendered_short.mp4")
        print(f"[npc_chaos] Triggering headless Remotion render: {rendered_mp4}...")
        render_with_remotion(manifest_path, rendered_mp4)
        print(f"[npc_chaos] Render complete: {rendered_mp4}")

    return {
        "mode": "npc_chaos",
        "manifest_path": manifest_path,
        "manifest": manifest,
        "video_path": video_slice_path,
        "rendered_mp4": rendered_mp4,
        "start": win_start,
        "end": win_end,
        "words_count": len(sliced_words),
    }
