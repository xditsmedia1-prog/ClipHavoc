"""
Faceless Guide Runner (mode="faceless_guide").
Pulls video metadata/chapters via yt-dlp, uses llm_router to generate a 4-beat
(hook -> step_1 -> step_2 -> payoff) story plan, generates TTS voiceover per beat,
slices matching HD gameplay sections, runs frozen-frame rejection, applies glossary,
and outputs a full_game manifest.
"""

import json
import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

from workflow.audio_master import master_and_remux
from workflow.core.fast_ingest import (
    apply_glossary,
    download_youtube_video_slice_resilient,
    probe_youtube_metadata,
    run_ytdlp_resilient,
)
from workflow.core.hinglish_captions import derive_video_id
from workflow.core.llm_router import complete_json
from workflow.core.media_guard import (
    get_encoder_video_args,
    is_frozen_clip,
    probe_best_h264_encoder,
)
from workflow.core.tts_client import generate_voiceover, synthesize_story_beats
from workflow.core.hinglish_captions import export_srt
from workflow.media_utils import (
    FFMPEG_BIN,
    is_youtube_url,
    probe_media,
)
from workflow.remotion_bridge import (
    build_clip_manifest,
    extract_preview_frame,
    render_still_review_sheet,
    render_with_remotion,
)
from workflow.style_registry import load_preset, resolve_text_style_colors


def _fetch_metadata(url_or_path: str, cookies_from_browser: Optional[str] = None) -> Dict[str, Any]:
    """Pull title, description, duration, and chapters via resilient yt-dlp wrapper or probe."""
    if is_youtube_url(url_or_path):
        try:
            rc, out, err, _ = run_ytdlp_resilient(
                ["--dump-json", "--skip-download", "--no-playlist"],
                url_or_path,
                cookies_from_browser=cookies_from_browser,
                stall_timeout_sec=45.0,
                max_total_sec=90.0,
            )
            if rc == 0 and out.strip():
                data = json.loads(out)
                return {
                    "title": data.get("title", "GTA Guide"),
                    "description": (data.get("description") or "")[:600],
                    "duration": float(data.get("duration", 60.0)),
                    "chapters": data.get("chapters", []) or [],
                }
            elif err.strip():
                print(f"[faceless_guide] yt-dlp metadata dump warning: {err.strip()[:240]}")
        except Exception as e:
            print(f"[faceless_guide] yt-dlp metadata dump warning: {e}")

    # Local file fallback
    dur = 60.0
    if os.path.isfile(url_or_path):
        info = probe_media(url_or_path)
        dur = float(info.get("duration", 60.0))
    base = os.path.splitext(os.path.basename(url_or_path))[0]
    return {
        "title": base.replace("_", " ").title(),
        "description": f"Gameplay footage from {base}",
        "duration": dur,
        "chapters": [],
    }


def _generate_story_plan(
    meta: Dict[str, Any],
    topic: Optional[str] = None,
    words_to_avoid: Optional[List[str]] = None,
    no_ai: bool = False,
) -> List[Dict[str, Any]]:
    """Use llm_router to generate a 4-beat guide plan (hook -> step1 -> step2 -> payoff)."""
    title = meta.get("title", "GTA Guide")
    desc = meta.get("description", "")
    dur = meta.get("duration", 60.0)
    chapters = meta.get("chapters", [])
    effective_topic = topic or title

    system_prompt = (
        "You are an elite short-form video director. You script fast-paced, high-retention "
        "faceless gaming guides (TikTok/Shorts). Always return strict JSON with a 'beats' array "
        "containing exactly 4 beats: 'hook', 'step_1', 'step_2', 'payoff'. "
        "Lines must be punchy, spoken conversational English, under 18 words each."
    )

    avoid_clause = ""
    if words_to_avoid:
        avoid_clause = f" Do NOT use any of these words: {', '.join(words_to_avoid)}."

    user_prompt = f"""Create a 4-beat short guide plan for this video:
Topic/Goal: {effective_topic}
Video Title: {title}
Description snippet: {desc[:300]}
Duration: {dur:.1f}s
Chapters: {json.dumps([{'title': c.get('title'), 'start': c.get('start_time'), 'end': c.get('end_time')} for c in chapters[:6]])}
{avoid_clause}

Return a JSON object with:
{{
  "beats": [
    {{
      "id": "beat_1",
      "role": "hook",
      "line": "punchy opening claim or question",
      "sourceStart": 0.0,
      "sourceEnd": 4.5
    }},
    {{
      "id": "beat_2",
      "role": "step_1",
      "line": "first clear actionable step",
      "sourceStart": 5.0,
      "sourceEnd": 11.0
    }},
    {{
      "id": "beat_3",
      "role": "step_2",
      "line": "crucial twist, re-hook, or pro tip",
      "sourceStart": 12.0,
      "sourceEnd": 18.0
    }},
    {{
      "id": "beat_4",
      "role": "payoff",
      "line": "final payoff result and quick call to action",
      "sourceStart": 19.0,
      "sourceEnd": 24.0
    }}
  ]
}}"""

    if not no_ai:
        print("[faceless_guide] Querying llm_router for story beats...")
        try:
            data = complete_json(user_prompt, system_prompt=system_prompt, task="director")
            if data and isinstance(data.get("beats"), list) and len(data["beats"]) >= 3:
                print(f"[faceless_guide] Generated {len(data['beats'])} story beats from LLM router.")
                return data["beats"]
        except Exception as e:
            print(f"[faceless_guide] LLM planning failed ({e}). Using deterministic fallback.")

    # Neutral deterministic fallback grounded strictly in video metadata/chapters
    step_span = max(5.0, dur / 5.0)
    if len(chapters) >= 2:
        beats: List[Dict[str, Any]] = []
        roles = ("hook", "step_1", "step_2", "payoff")
        for idx, role in enumerate(roles):
            ch = chapters[min(idx, len(chapters) - 1)]
            ch_title = str(ch.get("title") or effective_topic).strip()
            s_t = float(ch.get("start_time") or (idx * step_span))
            e_t = float(ch.get("end_time") or (s_t + 5.5))
            if e_t <= s_t + 1.0:
                e_t = s_t + 5.5
            beats.append(
                {
                    "id": f"beat_{idx + 1}",
                    "role": role,
                    "line": f"{effective_topic}: {ch_title}." if idx == 0 else f"Section {idx + 1}: {ch_title}.",
                    "sourceStart": round(s_t, 2),
                    "sourceEnd": round(min(s_t + 6.0, e_t), 2),
                }
            )
        return beats

    return [
        {
            "id": "beat_1",
            "role": "hook",
            "line": f"Overview of {effective_topic} from {title}.",
            "sourceStart": 0.0,
            "sourceEnd": 4.5,
        },
        {
            "id": "beat_2",
            "role": "step_1",
            "line": f"Part one: key moment covering {effective_topic}.",
            "sourceStart": min(dur * 0.2, step_span),
            "sourceEnd": min(dur * 0.2, step_span) + 6.0,
        },
        {
            "id": "beat_3",
            "role": "step_2",
            "line": f"Part two: continuing {title}.",
            "sourceStart": min(dur * 0.5, step_span * 2),
            "sourceEnd": min(dur * 0.5, step_span * 2) + 6.0,
        },
        {
            "id": "beat_4",
            "role": "payoff",
            "line": f"Final wrap-up on {effective_topic}.",
            "sourceStart": min(dur * 0.75, step_span * 3),
            "sourceEnd": min(dur * 0.75, step_span * 3) + 5.0,
        },
    ]


def _slice_gameplay_beat(
    url_or_path: str,
    src_start: float,
    needed_dur: float,
    out_path: str,
    encoder: str,
    cookies_from_browser: Optional[str] = None,
) -> None:
    """Slice a beat section from YouTube or local file."""
    if is_youtube_url(url_or_path):
        download_youtube_video_slice_resilient(
            url_or_path,
            src_start,
            src_start + needed_dur,
            out_path,
            cookies_from_browser=cookies_from_browser,
            temp_dir=os.path.dirname(os.path.abspath(out_path)),
        )
    else:
        enc_args = get_encoder_video_args(encoder)
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-ss",
            str(src_start),
            "-i",
            url_or_path,
            "-t",
            str(needed_dur),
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


def run_faceless_guide(
    url_or_path: str,
    output_dir: str = "output/faceless_guide",
    topic: Optional[str] = None,
    words_to_avoid: Optional[List[str]] = None,
    preset: str = "full_game",
    pre_effect: str = "none",
    render: bool = False,
    dry_run_tts: bool = False,
    game_badge: str = "GTA 6 GUIDE",
    watermark: str = "CLIPHAVOC",
    glossary_dict: Optional[Dict[str, str]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Execute Faceless Guide pipeline with LLM story beats, TTS, and video slicing."""
    os.makedirs(output_dir, exist_ok=True)
    encoder = probe_best_h264_encoder()
    default_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    repo_root = os.path.abspath(str(kwargs.get("repo_root") or default_root))
    tmp_dir = os.path.join(repo_root, "output", "tmp", derive_video_id(url_or_path))
    os.makedirs(tmp_dir, exist_ok=True)

    cookies_from_browser = kwargs.get("cookies_from_browser")
    no_ai = bool(kwargs.get("no_ai", False))
    no_sfx = bool(kwargs.get("no_sfx", False))
    bgm_path = kwargs.get("bgm_path")
    style_name = kwargs.get("style_name")
    hook_text = kwargs.get("hook_text")
    face_size_percent = kwargs.get("face_size_percent")
    review_sheet = bool(kwargs.get("review_sheet", False))
    debug_safe_zones = bool(kwargs.get("debug_safe_zones", False))

    # 1. Fetch metadata
    meta = _fetch_metadata(url_or_path, cookies_from_browser=cookies_from_browser)
    total_dur = meta.get("duration", 60.0)
    print(f"[faceless_guide] Title: {meta.get('title')}")

    # 2. Plan Story Beats
    raw_beats = _generate_story_plan(meta, topic=topic, words_to_avoid=words_to_avoid, no_ai=no_ai)

    # 3. Batch Voiceover Synthesis (Qwen3 voice cloning, Kokoro, or dry-run)
    tts_engine = kwargs.get("tts_engine")
    if not tts_engine:
        tts_engine = "qwen3" if kwargs.get("voice_ref") else "kokoro"
    if dry_run_tts:
        tts_engine = "dry_run"

    print(f"[faceless_guide] Synthesizing voiceover for {len(raw_beats)} story beats via {tts_engine.upper()}...")
    synth_beats = synthesize_story_beats(
        beats=raw_beats,
        out_dir=tmp_dir,
        engine=tts_engine,
        ref_audio=kwargs.get("voice_ref"),
        ref_text=kwargs.get("voice_ref_text"),
        qwen_model=kwargs.get("qwen_model", "1.7b"),
        force_dry_run=dry_run_tts,
        glossary_dict=glossary_dict,
    )

    # 4. Slice matching HD gameplay range into tmp_dir for each beat with frozen-frame rejection
    story_beats: List[Dict[str, Any]] = []
    for idx, beat in enumerate(synth_beats):
        b_id = beat.get("id", f"beat_{idx}")
        dur_sec = float(beat.get("ttsDurationSec", 2.0))
        src_start = max(0.0, float(beat.get("sourceStart", idx * 5.0)))
        needed_dur = dur_sec + 0.6  # slight buffer so gameplay never cuts short

        beat_video_path = os.path.join(tmp_dir, f"{b_id}_video.mp4")
        print(f"[faceless_guide] Slicing video for {b_id} ({src_start:.1f}s - {src_start + needed_dur:.1f}s)...")
        _slice_gameplay_beat(url_or_path, src_start, needed_dur, beat_video_path, encoder, cookies_from_browser=cookies_from_browser)

        # Frozen-frame guard: if pause menu / loading screen is detected, skip ahead by 6s
        if is_frozen_clip(beat_video_path):
            alt_start = min(total_dur - needed_dur - 1.0, src_start + 6.0)
            if alt_start > src_start and alt_start >= 0.0:
                print(f"[faceless_guide:frozen_guard] {b_id} is frozen; retrying at {alt_start:.1f}s...")
                _slice_gameplay_beat(url_or_path, alt_start, needed_dur, beat_video_path, encoder, cookies_from_browser=cookies_from_browser)

        item = dict(beat)
        item["sourceSrc"] = beat_video_path
        item["sourceStart"] = 0.0
        item["sourceEnd"] = dur_sec
        story_beats.append(item)

    # 5. Pre-Effect Configuration
    has_pe = pre_effect.strip().lower() not in ("", "none", "false")
    pre_effect_dict = {
        "enabled": has_pe,
        "preset": pre_effect if has_pe else "none",
        "durationSec": 1.5,
        "sourceOffsetSec": 0.0,
        "zoomFrom": 1.05,
        "zoomTo": 1.24,
        "hookText": hook_text or (story_beats[0]["line"] if story_beats else "PRO GUIDE"),
        "sfx": "",
    }

    # 6. Build Remotion Manifest
    eff_prepare_only = bool(kwargs.get("prepare_only", False))
    eff_render = bool(render) and not eff_prepare_only
    raw_name = str(kwargs.get("output_name") or "").strip()
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw_name) if raw_name else ""
    manifest_filename = f"{clean_stem}.manifest.json" if clean_stem else "clip.manifest.json"
    manifest_stem = manifest_filename[:-14]
    manifest_path = os.path.join(output_dir, manifest_filename)
    primary_src = story_beats[0]["sourceSrc"] if story_beats else ""
    clip_tmp_dir = os.path.join(repo_root, "output", "tmp", manifest_stem)
    frame_jpg = extract_preview_frame(
        primary_src,
        os.path.join(clip_tmp_dir, "editor_frame.jpg"),
        timestamp_sec=0.5,
    ) if primary_src else None
    clip_status = "exported" if eff_render else "draft"

    style_config = None
    eff_text_style = None
    if style_name:
        style_config = load_preset(style_name)
        style_config.setdefault("layout", {})
        style_config["layout"]["name"] = preset
        eff_text_style = resolve_text_style_colors(style_name, style_config)

    manifest = build_clip_manifest(
        source_clip_path=primary_src,
        raw_words=[],
        output_manifest_path=manifest_path,
        hook_text=hook_text,
        game_badge=game_badge,
        watermark=watermark,
        bgm_path=bgm_path,
        bgm_volume=0.045 if bgm_path and str(bgm_path).lower() != "none" else 0.0,
        style_config=style_config,
        layout_preset=preset,  # defaults to "full_game"
        text_style=eff_text_style,
        pre_effect=pre_effect_dict,
        sfx_cues=[] if no_sfx else None,
        mode="faceless_guide",
        face_size_percent=face_size_percent,
        story_beats=story_beats,
        status=clip_status,
        source_clip_path_meta=os.path.abspath(primary_src) if primary_src else None,
        source_frame_path=frame_jpg,
        skip_panes=eff_prepare_only,
        repo_root=repo_root,
        caption_route="hinglish" if str(kwargs.get("spoken_language") or "").lower() in ("hi", "hinglish") else "english",
        detected_language="hi" if str(kwargs.get("spoken_language") or "").lower() in ("hi", "hinglish") else "en",
    )
    print(f"[faceless_guide] Manifest ({clip_status}) written with {len(story_beats)} story beats: {manifest_path}")

    # 7. Headless Render + Audio Mastering if requested
    rendered_mp4: Optional[str] = None
    sheet_jpg: Optional[str] = None
    if eff_render:
        os.makedirs(clip_tmp_dir, exist_ok=True)
        mp4_filename = f"{manifest_stem}.mp4" if clean_stem else "rendered_short.mp4"
        rendered_mp4 = os.path.join(output_dir, mp4_filename)
        raw_rendered = os.path.join(clip_tmp_dir, f"{manifest_stem}_remotion_raw.mp4")
        print(f"[faceless_guide] Triggering headless Remotion render: {rendered_mp4}...")
        render_with_remotion(manifest_path, raw_rendered)
        master_and_remux(raw_rendered, rendered_mp4, target_lufs=-14.0)
        srt_path = os.path.splitext(rendered_mp4)[0] + ".srt"
        srt_words = list(manifest.get("words") or [])
        if not srt_words and story_beats:
            cur_t = 0.0
            for beat in story_beats:
                b_dur = max(0.2, float(beat.get("ttsDurationSec", 2.0)))
                b_words = beat.get("words") or []
                if b_words:
                    srt_words.extend(b_words)
                elif beat.get("line"):
                    srt_words.append({"word": str(beat["line"]), "start": cur_t, "end": cur_t + b_dur})
                cur_t += b_dur
        export_srt(srt_words, srt_path)
        print(f"[faceless_guide] Mastered render complete: {rendered_mp4} (SRT: {srt_path})")

    if review_sheet and not eff_prepare_only:
        sheet_filename = f"{manifest_stem}_sheet.jpg" if clean_stem else "review_sheet.jpg"
        sheet_jpg = os.path.join(output_dir, sheet_filename)
        render_still_review_sheet(manifest_path, sheet_jpg, show_safe_zones=debug_safe_zones)

    print(f"CLIPHAVOC_CLIPS_JSON:{json.dumps([manifest_stem])}")
    return {
        "mode": "faceless_guide",
        "status": clip_status,
        "clip_ids": [manifest_stem],
        "manifest_path": manifest_path,
        "manifest": manifest,
        "rendered_mp4": rendered_mp4,
        "review_sheet": sheet_jpg,
        "story_beats_count": len(story_beats),
        "total_duration_sec": sum(b["ttsDurationSec"] for b in story_beats),
    }
