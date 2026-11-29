"""
NPC Chaos Runner (mode="npc_chaos").
Targets no-commentary gameplay for funny NPC dialogue, arguments, and fights:
  1. Keeps 100% live in-game NPC audio + NPC captions (TTS strictly OFF).
  2. Audio DSP epoch analysis ('bang' impulse bursts + vocal shout/screaming spikes).
  3. Hardware-accelerated video slicing with frozen-frame detection.
  4. Precise GOP keyframe sync via PCM cross-correlation alignment.
  5. Supports multi-clip generation (`count`), audio mastering (-14 LUFS), and optional review sheets.
"""

import json
import os
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional

import numpy as np

from workflow.audio_master import master_and_remux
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
    export_srt,
    load_cached_transcript,
    process_hinglish_captions,
    resolve_transcript_language_route,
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
    intent_prompt: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute NPC Chaos pipeline targeting funny NPC dialogue/fights."""
    os.makedirs(output_dir, exist_ok=True)
    is_yt = is_youtube_url(url_or_path)
    video_id = derive_video_id(url_or_path)
    default_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    eff_repo_root = os.path.abspath(str(kwargs.get("repo_root") or default_root))
    tmp_root = os.path.join(eff_repo_root, "output", "tmp")
    tmp_dir = os.path.join(tmp_root, video_id)
    os.makedirs(tmp_dir, exist_ok=True)

    print(f"[npc_chaos] Ingesting gameplay source: {url_or_path} (tmp={tmp_dir})")

    cookies_from_browser = kwargs.get("cookies_from_browser")
    raw_region = kwargs.get("region")
    req_lang = str(kwargs.get("spoken_language") or "auto").strip().lower()
    if req_lang == "auto" and raw_region in ("in", "intl"):
        eff_probe_lang = "hinglish" if raw_region == "in" else "en"
    else:
        eff_probe_lang = req_lang
    eff_region = raw_region or ("in" if eff_probe_lang in ("hi", "hinglish") else "intl")
    style_name = kwargs.get("style_name")
    no_sfx = bool(kwargs.get("no_sfx", False))
    bgm_path = kwargs.get("bgm_path")
    face_size_percent = kwargs.get("face_size_percent")
    window_sec = float(kwargs.get("window_sec") or 30.0)
    review_sheet = bool(kwargs.get("review_sheet", False))
    debug_safe_zones = bool(kwargs.get("debug_safe_zones", False))
    eff_count = max(1, min(15, int(kwargs.get("count", 1) or 1)))
    eff_prepare_only = bool(kwargs.get("prepare_only", False))
    eff_render = bool(render) and not eff_prepare_only

    # 1. Cache-first transcript or fast-path YouTube captions
    words: Optional[List[Dict[str, Any]]] = load_cached_transcript(video_id, tmp_root=tmp_root)
    if not words and is_yt:
        words = fetch_youtube_word_captions(
            url_or_path,
            out_dir=tmp_dir,
            cookies_from_browser=cookies_from_browser,
        )
        if words:
            save_cached_transcript(video_id, words, tmp_root=tmp_root, meta={"source": "youtube_json3"})

    # 2. Audio Ingestion (inside output/tmp/<video_id>/)
    if is_yt:
        audio_path = download_youtube_audio_resilient(
            url_or_path,
            output_dir=tmp_dir,
            cookies_from_browser=cookies_from_browser,
        )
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
        print(f"[npc_chaos] Transcribing NPC dialogue with Whisper ({model_size}, lang={eff_probe_lang})...")
        words = transcribe_with_cache(
            audio_or_video_path=audio_path,
            video_id=video_id,
            preferred_model=model_size,
            language=eff_probe_lang,
            tmp_root=tmp_root,
            metadata_hint=hook_text or "",
        )
        print(f"[npc_chaos] Transcribed {len(words)} dialogue words.")

    lang_info = resolve_transcript_language_route(
        words=words,
        video_id=video_id,
        tmp_root=tmp_root,
        explicit_language=eff_probe_lang,
        region=raw_region,
        metadata_hint=hook_text or "",
    )
    caption_route = str(lang_info.get("route") or "english").lower()
    detected_language = str(lang_info.get("detected_language") or ("hi" if caption_route == "hinglish" else "en")).lower()
    direct_hinglish = bool(lang_info.get("direct_hinglish_model", False))
    eff_region = "in" if caption_route == "hinglish" else "intl"

    # Apply route-aware caption gate & game glossary normalization
    if words:
        words = process_hinglish_captions(
            words,
            glossary_dict=glossary_dict,
            use_ai_repair=(not bool(kwargs.get("no_ai", False))),
            route=caption_route,
            skip_translit=direct_hinglish,
        )

    try:
        src_probe = probe_media(url_or_path if not is_yt else audio_path)
        source_total_dur = float(src_probe.get("duration", 0.0) or 0.0)
    except Exception:
        source_total_dur = 0.0

    # 4. Audio DSP Epoch Analysis ('bang' sub-bass + vocal shout/screaming spikes)
    target_windows: List[Dict[str, Any]] = []
    if start is not None and end is not None:
        win_start, win_end = float(start), float(end)
        print(f"[npc_chaos] Using explicit timestamps: {win_start:.2f}s - {win_end:.2f}s")
        target_windows.append({"start": win_start, "end": win_end, "score": 1.0})
    else:
        print("[npc_chaos] Analyzing audio DSP for chaos bursts (bang impulse + vocal shouts)...")
        try:
            pcm_8k = stream_audio_pcm_8k(audio_path)
            dsp = compute_audio_dsp_epochs(pcm_8k)
            chaos_score = (dsp["bang"] * 0.45) + (dsp["shout_ratio"] * 0.40) + (dsp["z_norm"] * 0.15)
            total_sec = len(chaos_score)
        except Exception as dsp_err:
            print(f"[npc_chaos] DSP error ({dsp_err}); falling back to standard loudness.")
            chaos_score = None
            total_sec = 0

        windows = detect_audio_energy_windows(
            audio_path,
            top_k=max(12, eff_count * 2),
            window_sec=window_sec,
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

        for cand in windows:
            cs, ce = float(cand["start"]), float(cand["end"])
            overlaps = any(
                min(ce, float(sel["end"])) - max(cs, float(sel["start"]))
                > (min(ce - cs, float(sel["end"]) - float(sel["start"])) * 0.45)
                for sel in target_windows
            )
            if not overlaps:
                target_windows.append(dict(cand))
            if len(target_windows) >= eff_count:
                break

        if not target_windows:
            target_windows = [
                {
                    "start": 0.0,
                    "end": min(window_sec, float(len(words) * 0.4 if words else window_sec)),
                    "score": 0.5,
                }
            ]

    style_config = None
    eff_text_style = None

    # Compute viral scores for each selected window
    try:
        from workflow.core.moment_intel import compute_viral_score_and_features
        for _tw in target_windows:
            vs, sb, mf = compute_viral_score_and_features(_tw, words=words)
            _tw["_viral_score"] = vs
            _tw["_score_breakdown"] = sb
            _tw["_moment_features"] = mf
    except Exception as _vs_err:
        print(f"[npc_chaos] Viral scoring skipped: {_vs_err}")

    if style_name:
        style_config = load_preset(style_name)
        style_config.setdefault("layout", {})
        style_config["layout"]["name"] = preset
        eff_text_style = resolve_text_style_colors(style_name, style_config)

    raw_name = str(kwargs.get("output_name") or "").strip()
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw_name) if raw_name else ""
    base_stem = clean_stem or "clip"
    encoder = probe_best_h264_encoder()
    prepared_clips: List[Dict[str, Any]] = []

    for clip_idx, sel_win in enumerate(target_windows, start=1):
        win_start, win_end = float(sel_win["start"]), float(sel_win["end"])
        clip_stem = base_stem if len(target_windows) == 1 else f"{base_stem}_{clip_idx}"
        clip_tmp_dir = os.path.join(tmp_root, clip_stem)
        os.makedirs(clip_tmp_dir, exist_ok=True)
        video_slice_path = os.path.join(clip_tmp_dir, "source_clip.mp4")

        # 5. Precise +/-15s Padded HD Video Slicing into output/tmp/<clip_stem>/
        slice_start, slice_end = compute_padded_slice_bounds(
            win_start=win_start,
            win_end=win_end,
            source_total_dur=source_total_dur,
            pad_sec=SLICE_PAD_SEC,
        )
        if is_yt:
            print(f"[npc_chaos] Slicing gameplay #{clip_idx} from YouTube ({slice_start:.1f}s to {slice_end:.1f}s, window {win_start:.1f}s-{win_end:.1f}s)...")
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
                print(f"[npc_chaos] Slicing local file #{clip_idx} via {encoder} ({slice_start:.1f}s to {slice_end:.1f}s, window {win_start:.1f}s-{win_end:.1f}s)...")
                slice_dur = max(1.0, slice_end - slice_start)
                enc_args = get_encoder_video_args(encoder)
                cmd = [
                    FFMPEG_BIN,
                    "-y",
                    "-ss",
                    str(slice_start),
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
            print(f"[npc_chaos:warning] Video slice #{clip_idx} detected as frozen.")

        try:
            slice_probe = probe_media(video_slice_path)
            actual_slice_dur = float(slice_probe.get("duration") or 0.0)
        except Exception:
            actual_slice_dur = 0.0
        if actual_slice_dur <= 0.0:
            actual_slice_dur = max(1.0, slice_end - slice_start)

        # 7. Sample-Accurate GOP Keyframe Sync via PCM Cross-Correlation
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

        # 8. Sliced NPC Word Captions aligned to effective_slice_start across full padded slice
        sliced_words: List[Dict[str, Any]] = []
        if words:
            for w in words:
                w_start = float(w.get("start", 0.0))
                w_end = float(w.get("end", w_start + 0.25))
                if (effective_slice_start - 0.05) <= w_start <= (effective_slice_start + actual_slice_dur):
                    txt = w.get("text") or w.get("word") or ""
                    rel_s = max(0.0, round(w_start - effective_slice_start, 3))
                    rel_e = max(round(rel_s + 0.05, 3), round(min(actual_slice_dur, w_end - effective_slice_start), 3))
                    sliced_words.append(
                        {
                            "text": txt,
                            "start": rel_s,
                            "end": rel_e,
                            "style": "scream" if any(p in txt for p in ["!", "?", "*"]) else "normal",
                        }
                    )

        effective_hook = hook_text
        if not effective_hook and sliced_words:
            win_words = [
                w for w in sliced_words
                if (pad_meta["trimStartSec"] - 0.1) <= float(w.get("start", 0.0)) <= (pad_meta["trimEndSec"] + 0.1)
            ] or sliced_words
            first_few = [w["text"] for w in win_words[:4]]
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
        manifest_filename = (
            f"{clip_stem}.manifest.json"
            if (clean_stem or len(target_windows) > 1 or eff_prepare_only)
            else "clip.manifest.json"
        )
        manifest_stem = manifest_filename[:-14]
        manifest_path = os.path.join(output_dir, manifest_filename)
        frame_jpg = extract_preview_frame(
            video_slice_path,
            os.path.join(clip_tmp_dir, "editor_frame.jpg"),
            timestamp_sec=pad_meta["padBeforeSec"] + 1.0,
        )
        clip_status = "exported" if eff_render else "draft"

        manifest = build_clip_manifest(
            source_clip_path=video_slice_path,
            raw_words=sliced_words,
            output_manifest_path=manifest_path,
            hook_text=effective_hook,
            game_badge=game_badge,
            watermark=watermark,
            region=eff_region,
            bgm_path=bgm_path,
            bgm_volume=0.045 if bgm_path and str(bgm_path).lower() != "none" else 0.0,
            style_config=style_config,
            layout_preset=preset,
            text_style=eff_text_style,
            pre_effect=pre_effect_dict,
            sfx_cues=[] if no_sfx else None,
            mode="npc_chaos",
            face_size_percent=face_size_percent,
            status=clip_status,
            trim_start_sec=pad_meta["trimStartSec"],
            trim_end_sec=pad_meta["trimEndSec"],
            source_duration_sec=pad_meta["sourceDurationSec"],
            pad_before_sec=pad_meta["padBeforeSec"],
            pad_after_sec=pad_meta["padAfterSec"],
            source_clip_path_meta=os.path.abspath(video_slice_path),
            source_frame_path=frame_jpg,
            skip_panes=eff_prepare_only,
            repo_root=eff_repo_root,
            caption_route=caption_route,
            detected_language=detected_language,
            viral_score=sel_win.get("_viral_score"),
            score_breakdown=sel_win.get("_score_breakdown"),
            moment_features=sel_win.get("_moment_features"),
        )
        print(f"[npc_chaos] Manifest ({clip_status}) generated: {manifest_path}")

        # 11. Headless Render + Audio Mastering (-14 LUFS) if requested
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
            print(f"[npc_chaos] Triggering headless Remotion render: {rendered_mp4}...")
            render_with_remotion(render_props_path, raw_rendered)
            master_and_remux(raw_rendered, rendered_mp4, target_lufs=-14.0)
            srt_path = os.path.splitext(rendered_mp4)[0] + ".srt"
            export_srt(render_words, srt_path)
            print(f"[npc_chaos] Mastered render complete: {rendered_mp4} (SRT: {srt_path})")

        if review_sheet and not eff_prepare_only:
            sheet_filename = f"{manifest_stem}_sheet.jpg" if clean_stem or len(target_windows) > 1 else "review_sheet.jpg"
            sheet_jpg = os.path.join(output_dir, sheet_filename)
            render_still_review_sheet(render_props_path, sheet_jpg, show_safe_zones=debug_safe_zones)

        prepared_clips.append(
            {
                "clip_id": manifest_stem,
                "status": clip_status,
                "manifest_path": manifest_path,
                "manifest": manifest,
                "video_path": video_slice_path,
                "rendered_mp4": rendered_mp4,
                "review_sheet": sheet_jpg,
                "start": effective_start,
                "end": win_end,
                "keyframe_drift_sec": drift_sec,
                "words_count": len(sliced_words),
            }
        )

    print(f"CLIPHAVOC_CLIPS_JSON:{json.dumps([c['clip_id'] for c in prepared_clips])}")
    primary = prepared_clips[0]
    return {
        "mode": "npc_chaos",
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
    }
