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
import shutil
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
    export_srt,
    process_hinglish_captions,
    resolve_transcript_language_route,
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
    SLICE_PAD_SEC,
    build_clip_manifest,
    compute_padded_slice_bounds,
    compute_slice_padding_metadata,
    extract_preview_frame,
    prepare_trimmed_render_props,
    render_still_review_sheet,
    render_with_remotion,
)
from workflow.style_registry import load_preset, resolve_text_style_colors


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
    intent_prompt: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute hardened audio-first stream clip pipeline with 5-layer Hinglish & temp isolation."""
    os.makedirs(output_dir, exist_ok=True)
    is_yt = is_youtube_url(url_or_path)

    eff_repo_root = os.path.abspath(str(kwargs.get("repo_root") or _REPO_ROOT))
    tmp_root = os.path.join(eff_repo_root, "output", "tmp")
    video_id = derive_video_id(url_or_path)
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", output_name) if output_name else ""
    job_id = clean_stem or video_id
    tmp_dir = os.path.join(tmp_root, job_id)
    os.makedirs(tmp_dir, exist_ok=True)

    creator_profile = _lookup_creator_profile(streamer_name)
    req_lang = str(spoken_language or "auto").strip().lower()
    if req_lang == "auto" and region in ("in", "intl"):
        eff_probe_lang = "hinglish" if region == "in" else "en"
    else:
        eff_probe_lang = req_lang
    eff_region = region or creator_profile.get("region") or ("in" if eff_probe_lang in ("hi", "hinglish") else "intl")

    print(f"[stream_clip] Job={job_id} | VideoID={video_id} | Tmp={tmp_dir}")
    print(f"[stream_clip] Starting ingest for: {url_or_path} (region={eff_region}, lang={eff_probe_lang})")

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
    words: Optional[List[Dict[str, Any]]] = load_cached_transcript(video_id, tmp_root=tmp_root)
    if words:
        print(f"[stream_clip] Loaded cached transcript ({len(words)} words) for '{video_id}'.")

    # 3. Audio Ingestion (strictly inside output/tmp/<job_id>/)
    yt_dur = float(yt_meta.get("duration") or 0.0) if yt_meta else 0.0
    if is_yt:
        print("[stream_clip] Acquiring YouTube audio stream inside tmp workspace...")
        pad_aud_s = max(0.0, float(start) - SLICE_PAD_SEC) if (start is not None and end is not None) else start
        pad_aud_e = (
            (min(yt_dur, float(end) + SLICE_PAD_SEC) if yt_dur > 0.0 else float(end))
            if (start is not None and end is not None)
            else end
        )
        audio_path = download_youtube_audio_resilient(
            url_or_path,
            output_dir=tmp_dir,
            cookies_from_browser=cookies_from_browser,
            start_sec=pad_aud_s,
            end_sec=pad_aud_e,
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
            save_cached_transcript(video_id, words, tmp_root=tmp_root, meta={"source": "youtube_json3"})

    if not words:
        model_size = select_safe_whisper_model()
        print(f"[stream_clip] Running cache-verified Whisper ({model_size}, lang={eff_probe_lang})...")
        words = transcribe_with_cache(
            audio_or_video_path=audio_path,
            video_id=video_id,
            preferred_model=model_size,
            language=eff_probe_lang,
            tmp_root=tmp_root,
            metadata_hint=title_hint,
        )

    lang_info = resolve_transcript_language_route(
        words=words,
        video_id=video_id,
        tmp_root=tmp_root,
        explicit_language=eff_probe_lang,
        region=region,
        metadata_hint=title_hint,
    )
    caption_route = str(lang_info.get("route") or "english").lower()
    detected_language = str(lang_info.get("detected_language") or ("hi" if caption_route == "hinglish" else "en")).lower()
    direct_hinglish = bool(lang_info.get("direct_hinglish_model", False))
    eff_region = "in" if caption_route == "hinglish" else "intl"
    print(f"[stream_clip] Caption route={caption_route} (detected={detected_language}, direct_hinglish={direct_hinglish})")

    # Probe source duration so snap_clean_end stays inside media bounds
    yt_dur = float(yt_meta.get("duration") or 0.0) if yt_meta else 0.0
    try:
        src_probe = probe_media(url_or_path if not is_yt else audio_path)
        source_total_dur = max(yt_dur, float(src_probe.get("duration", 0.0) or 0.0))
    except Exception:
        source_total_dur = yt_dur

    # 5. Audio DSP + Heatmap Blending & Multi-Moment Selection (up to `count` clips)
    eff_count = max(1, min(15, int(kwargs.get("count", 1) or 1)))
    eff_prepare_only = bool(kwargs.get("prepare_only", False))
    eff_render = bool(render) and not eff_prepare_only

    target_windows: List[Dict[str, Any]] = []
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[stream_clip] Using explicit user timestamps: {win_start:.2f}s - {win_end:.2f}s")
        target_windows.append({"start": win_start, "end": win_end, "score": 1.0})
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
            top_k=max(10, eff_count * 2),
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
            print(f"[stream_clip] Re-ranking top {len(windows[:8])} candidates via bi-directional LLM pass...")
            try:
                ranked = rank_candidates_bidirectional(
                    windows[:8],
                    task_prompt="Rank the clips for maximum YouTube Shorts / TikTok engagement and retention.",
                )
            except Exception as rank_err:
                print(f"[stream_clip] Bi-directional ranking fallback ({rank_err}).")
                ranked = windows
        else:
            ranked = windows

        if not ranked:
            ranked = [{"start": 0.0, "end": min(window_sec, source_total_dur or 35.0), "score": 0.5}]

        # Select up to `eff_count` non-overlapping windows
        for cand in ranked:
            cs, ce = float(cand["start"]), float(cand["end"])
            overlaps = any(
                min(ce, float(sel["end"])) - max(cs, float(sel["start"])) > (min(ce - cs, float(sel["end"]) - float(sel["start"])) * 0.45)
                for sel in target_windows
            )
            if not overlaps:
                target_windows.append(dict(cand))
            if len(target_windows) >= eff_count:
                break

    # Pre-resolve style preset once across multi-clip outputs
    style_config: Optional[Dict[str, Any]] = None
    eff_text_style: Optional[Dict[str, Any]] = None

    # Compute viral scores for each selected window
    try:
        from workflow.core.moment_intel import compute_viral_score_and_features
        for _tw in target_windows:
            vs, sb, mf = compute_viral_score_and_features(_tw, words=words)
            _tw["_viral_score"] = vs
            _tw["_score_breakdown"] = sb
            _tw["_moment_features"] = mf
    except Exception as _vs_err:
        print(f"[stream_clip] Viral scoring skipped: {_vs_err}")

    if style_name:
        style_config = load_preset(style_name)
        style_config.setdefault("layout", {})
        style_config["layout"]["name"] = preset
        style_config["layout"]["splitRatio"] = "30/70" if preset in ("split_30_70", "split_42_58") else "50/50"
        style_config["layout"]["captionY"] = 576 if preset in ("split_30_70", "split_42_58") else 960
        eff_text_style = resolve_text_style_colors(style_name, style_config)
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

    encoder = probe_best_h264_encoder()
    base_stem = clean_stem or "clip"
    prepared_clips: List[Dict[str, Any]] = []

    for clip_idx, sel_win in enumerate(target_windows, start=1):
        clip_stem = base_stem if len(target_windows) == 1 else f"{base_stem}_{clip_idx}"
        clip_tmp_dir = os.path.join(tmp_root, clip_stem)
        os.makedirs(clip_tmp_dir, exist_ok=True)

        win_start, win_end = float(sel_win["start"]), float(sel_win["end"])
        if words and clean_end and (start is None or end is None):
            snapped_end = snap_clean_end(words, win_end, max_extend=8.0, route=caption_route)
            if source_total_dur > 0:
                snapped_end = min(source_total_dur, snapped_end)
            if snapped_end > win_start + 12.0:
                win_end = snapped_end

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
                    print(f"[stream_clip] Clip #{clip_idx}: trimmed {shift:.2f}s leading dead air -> start={win_start:.2f}s")

        # 6. Precise +/-15s Padded Video Slicing into output/tmp/<clip_stem>/ (NEVER output/shorts/)
        slice_start, slice_end = compute_padded_slice_bounds(
            win_start=win_start,
            win_end=win_end,
            source_total_dur=source_total_dur,
            pad_sec=SLICE_PAD_SEC,
        )
        video_slice_path = os.path.join(clip_tmp_dir, "source_clip.mp4")
        if is_yt:
            print(f"[stream_clip] Slicing HD video #{clip_idx} from YouTube ({slice_start:.1f}s to {slice_end:.1f}s, window {win_start:.1f}s-{win_end:.1f}s)...")
            download_youtube_video_slice_resilient(
                url_or_path,
                slice_start,
                slice_end,
                video_slice_path,
                cookies_from_browser=cookies_from_browser,
                temp_dir=clip_tmp_dir,
            )
        else:
            if source_total_dur > 0 and slice_start <= 0.05 and abs(slice_end - source_total_dur) <= 0.25:
                shutil.copy2(os.path.abspath(url_or_path), video_slice_path)
            else:
                print(f"[stream_clip] Slicing local file #{clip_idx} via {encoder} ({slice_start:.1f}s to {slice_end:.1f}s, window {win_start:.1f}s-{win_end:.1f}s)...")
                slice_dur = max(1.0, slice_end - slice_start)
                enc_args = get_encoder_video_args(encoder)
                cmd = [
                    FFMPEG_BIN, "-y",
                    "-ss", str(slice_start),
                    "-i", url_or_path,
                    "-t", str(slice_dur),
                    *enc_args,
                    "-c:a", "aac", "-b:a", "192k",
                    "-avoid_negative_ts", "make_zero",
                    video_slice_path,
                ]
                subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        if is_frozen_clip(video_slice_path):
            print(f"[stream_clip:warning] Video slice #{clip_idx} detected as frozen.")

        try:
            slice_probe = probe_media(video_slice_path)
            actual_slice_dur = float(slice_probe.get("duration") or 0.0)
        except Exception:
            actual_slice_dur = 0.0
        if actual_slice_dur <= 0.0:
            actual_slice_dur = max(1.0, slice_end - slice_start)

        # 7. Sample-Accurate GOP Keyframe Alignment
        align_info = align_slice_by_pcm_correlation(
            master_audio_path=audio_path,
            slice_video_path=video_slice_path,
            requested_start_sec=slice_start,
        )
        effective_slice_start = float(align_info["real_start_sec"])
        drift_sec = align_info["drift_sec"]

        pad_meta = compute_slice_padding_metadata(
            win_start=win_start,
            win_end=win_end,
            slice_end=slice_end,
            effective_slice_start=effective_slice_start,
            source_dur=actual_slice_dur,
        )
        effective_start = round(effective_slice_start + pad_meta["padBeforeSec"], 3)

        frame_jpg = extract_preview_frame(
            video_slice_path,
            os.path.join(clip_tmp_dir, "editor_frame.jpg"),
            timestamp_sec=pad_meta["padBeforeSec"] + 1.0,
        )

        # 8. Slice words across full padded slice relative to effective_slice_start & run 5-Layer Hinglish Caption Pipeline
        sliced_words: List[Dict[str, Any]] = []
        if words:
            for w in words:
                ws = float(w.get("start", 0.0))
                we = float(w.get("end", ws + 0.25))
                if (effective_slice_start - 0.05) <= ws <= (effective_slice_start + actual_slice_dur):
                    rel_s = max(0.0, round(ws - effective_slice_start, 3))
                    rel_e = max(round(rel_s + 0.05, 3), round(min(actual_slice_dur, we - effective_slice_start), 3))
                    sliced_words.append({
                        "word": w.get("word") or w.get("text") or "",
                        "start": rel_s,
                        "end": rel_e,
                        "style": w.get("style", "normal"),
                    })

        if sliced_words:
            sliced_words = process_hinglish_captions(
                sliced_words,
                glossary_dict=merged_glossary,
                game_hint=llm_game_hint,
                use_ai_repair=(caption_route in ("hinglish", "english") and not no_ai),
                uppercase=True,
                route=caption_route,
                skip_translit=direct_hinglish,
            )

        # 9. Verified Hook Gate (prioritize words inside the active [trimStartSec, trimEndSec] window)
        effective_hook = hook_text
        if not effective_hook and creator_profile.get("hook_mode", "auto") != "off" and sliced_words:
            hook_words = [
                sw for sw in sliced_words
                if (pad_meta["trimStartSec"] - 0.1) <= float(sw.get("start", 0.0)) <= (pad_meta["trimEndSec"] + 0.1)
            ] or sliced_words
            hook_res = generate_verified_hook(
                hook_words,
                game_hint=llm_game_hint,
                no_ai=no_ai,
                route=caption_route,
            )
            effective_hook = hook_res.get("hook")
            hl_set = {h.lower() for h in hook_res.get("highlight_words", [])}
            for sw in sliced_words:
                clean_tok = re.sub(r"[^\w]", "", (sw.get("word") or sw.get("text") or "").lower())
                if clean_tok in hl_set and sw.get("style") == "normal":
                    sw["style"] = "scream"

        # 10. Configure Pre-Effect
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

        # 11. Build Manifest (draft if prepare_only or !eff_render; exported when rendered)
        manifest_filename = (
            f"{clip_stem}.manifest.json"
            if (clean_stem or len(target_windows) > 1 or eff_prepare_only)
            else "clip.manifest.json"
        )
        manifest_stem = manifest_filename[:-14]
        manifest_path = os.path.join(output_dir, manifest_filename)
        clip_status = "exported" if eff_render else "draft"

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
            status=clip_status,
            trim_start_sec=pad_meta["trimStartSec"],
            trim_end_sec=pad_meta["trimEndSec"],
            source_duration_sec=pad_meta["sourceDurationSec"],
            pad_before_sec=pad_meta["padBeforeSec"],
            pad_after_sec=pad_meta["padAfterSec"],
            source_clip_path_meta=video_slice_path,
            source_frame_path=frame_jpg,
            skip_panes=eff_prepare_only,
            repo_root=eff_repo_root,
            caption_route=caption_route,
            detected_language=detected_language,
            viral_score=sel_win.get("_viral_score"),
            score_breakdown=sel_win.get("_score_breakdown"),
            moment_features=sel_win.get("_moment_features"),
        )
        print(f"[stream_clip] Manifest ({clip_status}) written: {manifest_path}")

        rendered_mp4: Optional[str] = None
        sheet_jpg: Optional[str] = None
        render_props_path = manifest_path
        render_words = manifest.get("words") or sliced_words
        if eff_render or (review_sheet and not eff_prepare_only):
            render_props_path, render_words = prepare_trimmed_render_props(
                manifest=manifest,
                manifest_path=manifest_path,
                source_clip_path=video_slice_path,
                clip_tmp_dir=clip_tmp_dir,
                manifest_stem=manifest_stem,
                repo_root=eff_repo_root,
            )

        if eff_render:
            mp4_filename = f"{manifest_stem}.mp4" if clean_stem or len(target_windows) > 1 else "rendered_short.mp4"
            rendered_mp4 = os.path.join(output_dir, mp4_filename)
            raw_rendered = os.path.join(clip_tmp_dir, f"{manifest_stem}_remotion_raw.mp4")
            print(f"[stream_clip] Triggering headless Remotion render: {rendered_mp4}...")
            render_with_remotion(render_props_path, raw_rendered)
            master_and_remux(raw_rendered, rendered_mp4)
            srt_path = os.path.splitext(rendered_mp4)[0] + ".srt"
            export_srt(render_words, srt_path)
            print(f"[stream_clip] Mastered render complete: {rendered_mp4} (SRT: {srt_path})")

        if review_sheet and not eff_prepare_only:
            sheet_filename = f"{manifest_stem}_sheet.jpg" if clean_stem or len(target_windows) > 1 else "review_sheet.jpg"
            sheet_jpg = os.path.join(output_dir, sheet_filename)
            render_still_review_sheet(
                render_props_path,
                sheet_jpg,
                show_safe_zones=bool(debug_safe_zones),
            )

        prepared_clips.append({
            "clip_id": manifest_stem,
            "status": clip_status,
            "manifest_path": manifest_path,
            "manifest": manifest,
            "video_path": video_slice_path,
            "rendered_mp4": rendered_mp4,
            "review_sheet": sheet_jpg,
            "source_frame_path": frame_jpg,
            "start": effective_start,
            "end": win_end,
            "keyframe_drift_sec": drift_sec,
            "words_count": len(sliced_words),
        })

    print(f"CLIPHAVOC_CLIPS_JSON:{json.dumps([c['clip_id'] for c in prepared_clips])}")
    primary = prepared_clips[0]
    return {
        "mode": "stream_clip",
        "status": primary["status"],
        "clip_ids": [c["clip_id"] for c in prepared_clips],
        "clips": prepared_clips,
        "manifest_path": primary["manifest_path"],
        "manifest": primary["manifest"],
        "video_path": primary["video_path"],
        "rendered_mp4": primary["rendered_mp4"],
        "review_sheet": primary["review_sheet"],
        "start": primary["start"],
        "end": primary["end"],
        "keyframe_drift_sec": primary["keyframe_drift_sec"],
        "words_count": primary["words_count"],
        "game_context": game_ctx.to_dict() if game_ctx else {},
    }
