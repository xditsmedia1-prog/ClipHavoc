"""
Stream Clip Runner (mode="stream_clip").
Hardened Step 2 audio-first ingest path:
  1. Cache-first transcription (output/tmp/<video_id>/transcript.json) + hardened yt-dlp wrapper.
  2. 5-layer Hinglish caption engine (script gate, deterministic transliterator, glossary,
     6-validator short-clip AI spelling repair, hard sanitizer + snap_clean_end).
  3. Audio DSP epoch analysis blended with YouTube 'Most Replayed' heatmap when present.
  4. Anti-hallucination AI hook gate + Game Context enrichment.
  5. Smarter facecam detection + dynamic split_50_50 / split_30_70 / full_game fallback.
  6. Strict temp isolation: raw 16:9 slices, temp audio, transcript.json in output/tmp/<job_id>/;
     ONLY final MP4, .manifest.json, and _sheet.jpg in output_dir (output/shorts/).
"""

import json
import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.audio_master import master_and_remux
from workflow.core.audio_dsp import (
    align_slice_by_pcm_correlation,
    blend_heatmap_into_windows,
    compute_audio_dsp_epochs,
    stream_audio_pcm_8k,
)
from workflow.core.fast_ingest import (
    detect_audio_energy_windows,
    download_youtube_audio_resilient,
    download_youtube_video_slice_resilient,
    fetch_youtube_word_captions,
    probe_youtube_metadata,
    select_safe_whisper_model,
)
from workflow.core.games import detect_game_context
from workflow.core.hinglish_captions import (
    derive_video_id,
    load_cached_transcript,
    process_hinglish_captions,
    save_cached_transcript,
    snap_clean_end,
    transcribe_with_cache,
    trim_leading_dead_air,
)
from workflow.core.llm_router import (
    generate_verified_hook,
    rank_candidates_bidirectional,
)
from workflow.core.media_guard import (
    get_encoder_video_args,
    is_frozen_clip,
    probe_best_h264_encoder,
)
from workflow.media_utils import (
    FFMPEG_BIN,
    is_youtube_url,
    probe_media,
)
from workflow.remotion_bridge import (
    build_clip_manifest,
    render_still_review_sheet,
    render_with_remotion,
)
from workflow.style_registry import load_preset


def _lookup_creator_profile(streamer_name: Optional[str]) -> Dict[str, Any]:
    if not streamer_name:
        return {}
    creators_path = os.path.join(_REPO_ROOT, "profiles", "creators.json")
    if not os.path.isfile(creators_path):
        return {}
    try:
        with open(creators_path, "r", encoding="utf-8") as f:
            creators = json.load(f).get("creators", {})
        t = streamer_name.strip().lower()
        for k, v in creators.items():
            if t in (k.lower(), str(v.get("name", "")).lower(), str(v.get("handle", "")).lower().lstrip("@")):
                return v
        for k, v in creators.items():
            if k.lower() in t or t in k.lower():
                return v
    except Exception:
        pass
    return {}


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
    style_name: Optional[str] = None,
    streamer_name: Optional[str] = None,
    output_name: Optional[str] = None,
    review_sheet: bool = False,
    debug_safe_zones: bool = False,
    bgm_path: Optional[str] = None,
    bgm_volume: float = 0.045,
    region: Optional[str] = None,
    spoken_language: Optional[str] = None,
    face_size_percent: Optional[int] = None,
    cookies_from_browser: Optional[str] = None,
    no_ai: bool = False,
    no_sfx: bool = False,
    window_sec: float = 35.0,
    facecam_box: Optional[List[int]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute hardened audio-first stream clip pipeline with 5-layer Hinglish & temp isolation."""
    os.makedirs(output_dir, exist_ok=True)
    is_yt = is_youtube_url(url_or_path)

    video_id = derive_video_id(url_or_path)
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", output_name) if output_name else ""
    job_id = clean_stem or video_id
    tmp_dir = os.path.join(_REPO_ROOT, "output", "tmp", job_id)
    os.makedirs(tmp_dir, exist_ok=True)

    creator_profile = _lookup_creator_profile(streamer_name)
    eff_region = region or creator_profile.get("region") or ("in" if (spoken_language == "hi") else "intl")
    eff_lang = spoken_language or creator_profile.get("spoken_language") or ("hi" if eff_region == "in" else "en")

    print(f"[stream_clip] Job={job_id} | VideoID={video_id} | Tmp={tmp_dir}")
    print(f"[stream_clip] Starting ingest for: {url_or_path} (region={eff_region}, lang={eff_lang})")

    # 1. Probe metadata (YouTube rejects active live streams & gives heatmap + title)
    yt_meta: Dict[str, Any] = {}
    heatmap_data: List[Dict[str, Any]] = []
    title_hint = os.path.basename(str(url_or_path))
    if is_yt:
        try:
            yt_meta = probe_youtube_metadata(
                url_or_path,
                cookies_from_browser=cookies_from_browser,
                reject_live=True,
            )
            heatmap_data = yt_meta.get("heatmap") or []
            title_hint = yt_meta.get("title") or title_hint
            if not streamer_name and yt_meta.get("uploader"):
                streamer_name = yt_meta["uploader"]
        except Exception as meta_err:
            # Re-raise live stream rejections immediately instead of hanging
            if "live stream" in str(meta_err).lower():
                raise
            print(f"[stream_clip:warning] Metadata probe warning ({meta_err}); continuing...")

    game_aware = kwargs.get("game_aware", True)
    use_heatmap = kwargs.get("use_heatmap", True)
    clean_end = kwargs.get("clean_end", True)

    if game_aware:
        game_ctx = detect_game_context(
            title=title_hint,
            description=yt_meta.get("description", ""),
            fallback_game=game_badge,
        )
        eff_game_badge = game_badge if kwargs.get("explicit_game_badge") else game_ctx.badge
        merged_glossary: Dict[str, str] = dict(game_ctx.glossary)
        llm_game_hint = game_ctx.llm_hint
    else:
        game_ctx = None
        eff_game_badge = game_badge
        merged_glossary = {}
        llm_game_hint = ""

    if glossary_dict:
        merged_glossary.update(glossary_dict)

    # 2. Cache-first transcript lookup (never re-runs Whisper on re-style/re-crop)
    words: Optional[List[Dict[str, Any]]] = load_cached_transcript(video_id)
    if words:
        print(f"[stream_clip] Loaded cached transcript ({len(words)} words) for '{video_id}'.")

    # 3. Audio Ingestion (strictly inside output/tmp/<job_id>/)
    if is_yt:
        print("[stream_clip] Acquiring YouTube audio stream inside tmp workspace...")
        audio_path = download_youtube_audio_resilient(
            url_or_path,
            output_dir=tmp_dir,
            cookies_from_browser=cookies_from_browser,
            start_sec=start,
            end_sec=end,
        )
    else:
        audio_path = os.path.join(tmp_dir, "source_audio.wav")
        if not os.path.exists(audio_path):
            cmd = [
                FFMPEG_BIN, "-y",
                "-i", url_or_path,
                "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                audio_path,
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # 4. Fast YouTube json3 captions OR cache-verified Whisper transcription
    if not words and is_yt:
        print("[stream_clip] Trying fast-path YouTube word captions...")
        words = fetch_youtube_word_captions(
            url_or_path,
            out_dir=tmp_dir,
            cookies_from_browser=cookies_from_browser,
        )
        if words:
            save_cached_transcript(video_id, words, meta={"source": "youtube_json3"})

    if not words:
        model_size = select_safe_whisper_model()
        print(f"[stream_clip] Running cache-verified Whisper ({model_size})...")
        words = transcribe_with_cache(
            audio_or_video_path=audio_path,
            video_id=video_id,
            preferred_model=model_size,
            language=eff_lang,
        )

    # Probe source duration so snap_clean_end stays inside media bounds
    try:
        src_probe = probe_media(url_or_path if not is_yt else audio_path)
        source_total_dur = float(src_probe.get("duration", 0.0) or 0.0)
    except Exception:
        source_total_dur = 0.0

    # 5. Audio DSP + Heatmap Blending & Candidate Selection
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[stream_clip] Using explicit user timestamps: {win_start:.2f}s - {win_end:.2f}s")
    else:
        print("[stream_clip] Computing audio DSP epochs (rolling z-score + shout + bang + heatmap)...")
        try:
            pcm_8k = stream_audio_pcm_8k(audio_path)
            dsp_epochs = compute_audio_dsp_epochs(
                pcm_8k,
                heatmap_data=heatmap_data if use_heatmap else None,
            )
            composite_scores = dsp_epochs["composite_score"]
            total_sec = len(composite_scores)
        except Exception as dsp_err:
            print(f"[stream_clip] DSP analysis warning ({dsp_err}); using loudness fallback.")
            composite_scores = None
            total_sec = 0

        windows = detect_audio_energy_windows(
            audio_path,
            top_k=10,
            window_sec=window_sec,
            words_to_avoid=words_to_avoid,
            words=words,
        )

        if composite_scores is not None and len(composite_scores) > 0:
            for w in windows:
                s_idx = max(0, int(w["start"]))
                e_idx = min(total_sec, int(w["end"]))
                dsp_mean = (
                    float(np.mean(composite_scores[s_idx:e_idx]))
                    if e_idx > s_idx
                    else float(composite_scores[min(s_idx, total_sec - 1)])
                )
                w["score"] = round(0.5 * w["score"] + 0.5 * dsp_mean, 3)

        if use_heatmap and heatmap_data and windows:
            windows = blend_heatmap_into_windows(windows, heatmap_data, weight=0.25)

        if len(windows) >= 2 and not no_ai:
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
            best_win = {"start": 0.0, "end": min(35.0, source_total_dur or 35.0), "score": 0.5}

        win_start, win_end = float(best_win["start"]), float(best_win["end"])
        if words and clean_end:
            snapped_end = snap_clean_end(words, win_end, max_extend=8.0)
            if source_total_dur > 0:
                snapped_end = min(source_total_dur, snapped_end)
            if snapped_end > win_start + 12.0:
                win_end = snapped_end

    # Trim leading dead air (> 2.5s) before slicing video
    if words:
        window_words_pre = [
            dict(w) for w in words
            if (win_start - 0.1) <= float(w.get("start", 0.0)) <= win_end
        ]
        if window_words_pre:
            first_rel_start = float(window_words_pre[0].get("start", win_start)) - win_start
            if first_rel_start > 2.5:
                shift = max(0.0, first_rel_start - 0.25)
                win_start = round(win_start + shift, 3)
                print(f"[stream_clip] Trimmed {shift:.2f}s leading dead air -> new start={win_start:.2f}s")

    # 6. Precise Video Slicing into output/tmp/<job_id>/ (NEVER output/shorts/)
    encoder = probe_best_h264_encoder()
    video_slice_path = os.path.join(tmp_dir, "source_clip.mp4")

    if is_yt:
        print(f"[stream_clip] Slicing HD video from YouTube ({win_start:.1f}s to {win_end:.1f}s)...")
        download_youtube_video_slice_resilient(
            url_or_path,
            win_start,
            win_end,
            video_slice_path,
            cookies_from_browser=cookies_from_browser,
            temp_dir=tmp_dir,
        )
    else:
        # If local file already matches [0, source_total_dur] within 0.2s, reuse directly or slice cleanly into tmp_dir
        if source_total_dur > 0 and win_start <= 0.05 and abs(win_end - source_total_dur) <= 0.25:
            video_slice_path = url_or_path
        else:
            print(f"[stream_clip] Slicing local file via {encoder} ({win_start:.1f}s to {win_end:.1f}s)...")
            slice_dur = max(1.0, win_end - win_start)
            enc_args = get_encoder_video_args(encoder)
            cmd = [
                FFMPEG_BIN, "-y",
                "-ss", str(win_start),
                "-i", url_or_path,
                "-t", str(slice_dur),
                *enc_args,
                "-c:a", "aac", "-b:a", "192k",
                "-avoid_negative_ts", "make_zero",
                video_slice_path,
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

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

    # 8. Slice words & run 5-Layer Hinglish Caption Pipeline (Stages a-e)
    sliced_words: List[Dict[str, Any]] = []
    if words:
        slice_dur = max(1.0, win_end - win_start)
        for w in words:
            ws = float(w.get("start", 0.0))
            we = float(w.get("end", ws + 0.25))
            if effective_start - 0.05 <= ws <= (effective_start + slice_dur):
                sliced_words.append({
                    "word": w.get("word") or w.get("text") or "",
                    "start": max(0.0, round(ws - effective_start, 3)),
                    "end": max(0.05, round(we - effective_start, 3)),
                    "style": w.get("style", "normal"),
                })

    if sliced_words:
        sliced_words, _ = trim_leading_dead_air(sliced_words, max_leading_dead_air=2.5)
        sliced_words = process_hinglish_captions(
            sliced_words,
            glossary_dict=merged_glossary,
            game_hint=llm_game_hint,
            use_ai_repair=(eff_region == "in" and not no_ai),
            uppercase=True,
        )

    # 9. Style Preset Resolution
    style_config: Optional[Dict[str, Any]] = None
    eff_text_style: Optional[Dict[str, Any]] = None
    if style_name:
        style_config = load_preset(style_name)
        style_config.setdefault("layout", {})
        style_config["layout"]["name"] = preset
        style_config["layout"]["splitRatio"] = "30/70" if preset in ("split_30_70", "split_42_58") else "50/50"
        style_config["layout"]["captionY"] = 576 if preset in ("split_30_70", "split_42_58") else 960
        typo = style_config.get("typography", {})
        eff_text_style = {
            "baseColor": typo.get("inactiveWordColor", "#FFFFFF"),
            "highlightColor": typo.get("accentColor") or typo.get("activeWordColor") or "#FFD400",
            "effect": "normal",
        }
        # Respect style preset branding when user did not explicitly override
        branding = style_config.get("branding", {})
        if branding.get("hideLogos"):
            game_badge_final = ""
            watermark_final = ""
        else:
            game_badge_final = eff_game_badge if kwargs.get("explicit_game_badge") else (branding.get("gameBadge") or eff_game_badge)
            watermark_final = watermark or branding.get("watermark", "CLIPHAVOC")
    else:
        game_badge_final = eff_game_badge
        watermark_final = watermark

    # 10. Verified Hook Gate (only when hook requested or creator hook_mode != off)
    effective_hook = hook_text
    if not effective_hook and creator_profile.get("hook_mode", "auto") != "off" and sliced_words:
        hook_res = generate_verified_hook(sliced_words, game_hint=llm_game_hint, no_ai=no_ai)
        effective_hook = hook_res.get("hook")
        hl_set = {h.lower() for h in hook_res.get("highlight_words", [])}
        for sw in sliced_words:
            clean_tok = re.sub(r"[^\w]", "", (sw.get("word") or sw.get("text") or "").lower())
            if clean_tok in hl_set and sw.get("style") == "normal":
                sw["style"] = "scream"
    elif effective_hook and sliced_words and not no_ai:
        # Check user-supplied hook for hallucinated numbers if auto check desired, keep user explicit text
        pass

    # 11. Configure Pre-Effect
    has_pe = pre_effect.strip().lower() not in ("", "none", "false")
    pre_effect_dict = {
        "enabled": has_pe,
        "preset": pre_effect if has_pe else "none",
        "durationSec": 1.5,
        "sourceOffsetSec": 0.0,
        "zoomFrom": 1.05,
        "zoomTo": 1.24,
        "hookText": effective_hook or "",
        "sfx": "",
    }

    # 12. Build Remotion Manifest (ONLY final artifacts written to output_dir)
    manifest_filename = f"{clean_stem}.manifest.json" if clean_stem else "clip.manifest.json"
    manifest_path = os.path.join(output_dir, manifest_filename)
    manifest = build_clip_manifest(
        source_clip_path=video_slice_path,
        raw_words=sliced_words,
        output_manifest_path=manifest_path,
        facecam_box=facecam_box,
        hook_text=effective_hook,
        game_badge=game_badge_final,
        watermark=watermark_final,
        streamer_name=streamer_name,
        region=eff_region,
        bgm_path=bgm_path,
        bgm_volume=bgm_volume if bgm_path and str(bgm_path).lower() != "none" else 0.0,
        style_config=style_config,
        layout_preset=preset,
        text_style=eff_text_style,
        pre_effect=pre_effect_dict,
        sfx_cues=[] if no_sfx else None,
        mode="stream_clip",
        face_size_percent=face_size_percent,
        show_safe_zones=False,
    )
    print(f"[stream_clip] Manifest written: {manifest_path}")

    # 13. Headless Render & Review Sheet if requested
    rendered_mp4: Optional[str] = None
    sheet_jpg: Optional[str] = None
    if render:
        mp4_filename = f"{clean_stem}.mp4" if clean_stem else "rendered_short.mp4"
        rendered_mp4 = os.path.join(output_dir, mp4_filename)
        raw_rendered = os.path.join(tmp_dir, f"{job_id}_remotion_raw.mp4")
        print(f"[stream_clip] Triggering headless Remotion render: {rendered_mp4}...")
        render_with_remotion(manifest_path, raw_rendered)
        master_and_remux(raw_rendered, rendered_mp4)
        print(f"[stream_clip] Mastered render complete: {rendered_mp4}")

    if review_sheet:
        sheet_filename = f"{clean_stem}_sheet.jpg" if clean_stem else "review_sheet.jpg"
        sheet_jpg = os.path.join(output_dir, sheet_filename)
        render_still_review_sheet(
            manifest_path,
            sheet_jpg,
            show_safe_zones=bool(debug_safe_zones),
        )

    return {
        "mode": "stream_clip",
        "manifest_path": manifest_path,
        "manifest": manifest,
        "video_path": video_slice_path,
        "rendered_mp4": rendered_mp4,
        "review_sheet": sheet_jpg,
        "start": effective_start,
        "end": win_end,
        "keyframe_drift_sec": drift_sec,
        "words_count": len(sliced_words),
        "game_context": game_ctx.to_dict() if game_ctx else {},
    }
