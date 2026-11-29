#!/usr/bin/env python3
"""
ClipHavoc Segregated 4-Mode CLI Runner.

CLI entrypoint for executing all Phase 3 short-form production pipelines:
  1. stream_clip: Audio-first fast ingest + loudness energy spikes + Remotion split layout.
  2. npc_chaos: Funny NPC dialogue, arguments, and fights; 100% in-game live audio + captions.
  3. faceless_guide: 4-beat LLM-scripted guide, TTS voiceover per beat, full_game HD gameplay.
  4. comparison_split: 50/50 locked split comparison with A/B labels and audio routing.

Usage:
  py workflow/run_mode.py --mode stream_clip -i <URL_or_path> [--render]
  py workflow/run_mode.py --mode npc_chaos -i <URL_or_path> [--render]
  py workflow/run_mode.py --mode faceless_guide -i <URL_or_path> --topic "secret weapon" [--render]
  py workflow/run_mode.py --mode comparison_split -i <URL_A> --clip-b <URL_B> --label-a "RTX OFF" --label-b "RTX ON" [--render]
"""

import argparse
import json
import os
import sys
from typing import List, Optional

# Ensure repository root is on PYTHONPATH
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.hinglish_captions import load_permanent_glossary
from workflow.modes.stream_clip import run_stream_clip
from workflow.modes.npc_chaos import run_npc_chaos
from workflow.modes.faceless_guide import run_faceless_guide
from workflow.modes.comparison_split import run_comparison_split


def parse_words_to_avoid(raw: Optional[str]) -> Optional[List[str]]:
    """Parse comma-separated or space-separated words to avoid."""
    if not raw:
        return None
    # Support comma, semicolon, or whitespace separation
    cleaned = raw.replace(";", ",").replace("\n", ",")
    words = [w.strip() for w in cleaned.split(",") if w.strip()]
    return words if words else None


def load_glossary_file(path: Optional[str]) -> Optional[dict]:
    """Load JSON glossary file mapping misheard words/phrases to canonical terms."""
    if not path:
        return None
    if not os.path.isfile(path):
        print(f"[run_mode:warning] Glossary file not found: {path}", file=sys.stderr)
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                raw_map = data.get("glossary", data) if "glossary" in data and isinstance(data["glossary"], dict) else data
                return {str(k): str(v) for k, v in raw_map.items()}
    except Exception as exc:
        print(f"[run_mode:warning] Failed to load glossary JSON ({exc})", file=sys.stderr)
    return None


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the clean CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="run_mode.py",
        description="ClipHavoc Segregated 4-Mode Pipeline CLI Runner (Phase 3 Clean-Room Core).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--mode",
        choices=["stream_clip", "npc_chaos", "faceless_guide", "comparison_split"],
        required=True,
        help="Target short-form production format mode.",
    )

    parser.add_argument(
        "-i",
        "--input",
        dest="input_source",
        required=True,
        help="Primary input source (YouTube URL or local video/audio filepath).",
    )

    parser.add_argument(
        "--clip-b",
        dest="clip_b",
        default=None,
        help="Secondary input source for comparison_split mode (Clip B bottom).",
    )

    parser.add_argument(
        "-o",
        "--output-dir",
        dest="output_dir",
        default=None,
        help="Target output directory (defaults to output/<mode>).",
    )

    parser.add_argument(
        "--preset",
        dest="preset",
        default=None,
        help="Framing layout preset (split_50_50, full_game, split_30_70, blurred_pillarbox).",
    )

    parser.add_argument(
        "--pre-effect",
        dest="pre_effect",
        default=None,
        help="Pre-Effect cold open preset (none, bw_zoom_freeze).",
    )

    parser.add_argument(
        "--words-to-avoid",
        dest="words_to_avoid",
        default=None,
        help="Prohibited keywords/phrases to filter from candidate clips (comma-separated).",
    )

    parser.add_argument(
        "--start",
        dest="start",
        type=float,
        default=None,
        help="Explicit start timestamp (seconds) for Clip A.",
    )

    parser.add_argument(
        "--end",
        dest="end",
        type=float,
        default=None,
        help="Explicit end timestamp (seconds) for Clip A.",
    )

    parser.add_argument(
        "--start-b",
        dest="start_b",
        type=float,
        default=0.0,
        help="Explicit start timestamp (seconds) for Clip B in comparison_split.",
    )

    parser.add_argument(
        "--end-b",
        dest="end_b",
        type=float,
        default=None,
        help="Explicit end timestamp (seconds) for Clip B in comparison_split.",
    )

    parser.add_argument(
        "--label-a",
        dest="label_a",
        default="BEFORE",
        help="Top pane badge label for comparison_split (default: 'BEFORE').",
    )

    parser.add_argument(
        "--label-b",
        dest="label_b",
        default="AFTER",
        help="Bottom pane badge label for comparison_split (default: 'AFTER').",
    )

    parser.add_argument(
        "--audio-source",
        dest="audio_source",
        choices=["top", "bottom", "both", "tts"],
        default="both",
        help="Audio routing for comparison_split mode (default: 'both').",
    )

    parser.add_argument(
        "--topic",
        dest="topic",
        default=None,
        help="Topic / goal theme for faceless_guide script generation.",
    )

    parser.add_argument(
        "--dry-run-tts",
        dest="dry_run_tts",
        action="store_true",
        help="Generate synthetic dry-run voiceover without requiring Kokoro server.",
    )

    parser.add_argument(
        "--hook-text",
        dest="hook_text",
        default=None,
        help="Optional hook text override for hook cards and pre-effects.",
    )

    parser.add_argument(
        "--game-badge",
        dest="game_badge",
        default="GTA 6",
        help="Branding game badge (default: 'GTA 6').",
    )

    parser.add_argument(
        "--watermark",
        dest="watermark",
        default="CLIPHAVOC",
        help="Watermark branding text (default: 'CLIPHAVOC').",
    )

    parser.add_argument(
        "--glossary",
        dest="glossary",
        default=None,
        help="Path to JSON file containing word mappings to normalize misheard names.",
    )

    parser.add_argument(
        "--tts-engine",
        dest="tts_engine",
        choices=["qwen3", "kokoro", "dry_run"],
        default=None,
        help="Voiceover TTS engine for faceless_guide / comparison_split (default: qwen3 if voice-ref provided, else kokoro).",
    )

    parser.add_argument(
        "--voice-ref",
        dest="voice_ref",
        default=None,
        help="Reference audio WAV file for Qwen3-TTS human voice cloning (default: assets/voices/narrator.wav).",
    )

    parser.add_argument(
        "--voice-ref-text",
        dest="voice_ref_text",
        default=None,
        help="Reference transcript text (or path to text file) matching --voice-ref audio.",
    )

    parser.add_argument(
        "--qwen-model",
        dest="qwen_model",
        choices=["1.7b", "0.6b"],
        default="1.7b",
        help="Qwen3-TTS model size (1.7b or 0.6b, default: '1.7b').",
    )

    parser.add_argument(
        "--style",
        dest="style",
        default=None,
        help="Caption/visual style preset (e.g. viral_pop, gaming_hype, glow_pill, minimal_bar, clean_authority, reach_zero_logo).",
    )

    parser.add_argument(
        "--streamer",
        dest="streamer",
        default=None,
        help="Creator/streamer name for profiles/creators.json crop & language lookup (e.g. Mythpat).",
    )

    parser.add_argument(
        "--output-name",
        dest="output_name",
        default=None,
        help="Output filename stem inside output_dir (writes <name>.mp4, <name>.manifest.json, <name>_sheet.jpg).",
    )

    parser.add_argument(
        "--review-sheet",
        dest="review_sheet",
        action="store_true",
        help="Generate 5-frame _sheet.jpg review sheet alongside manifest/render.",
    )

    parser.add_argument(
        "--debug-safe-zones",
        dest="debug_safe_zones",
        action="store_true",
        help="Enable debug safe-zone guides on review sheet (OFF by default on final MP4s).",
    )

    parser.add_argument(
        "--bgm",
        dest="bgm",
        default=None,
        help="Background music file path or 'none' to disable.",
    )

    parser.add_argument(
        "--region",
        dest="region",
        default=None,
        help="Region code ('in' for Hinglish, 'intl' for English).",
    )

    parser.add_argument(
        "--spoken-language",
        dest="spoken_language",
        default="auto",
        help="Spoken audio language ('auto', 'en', 'hinglish', or 'hi', default: 'auto').",
    )

    parser.add_argument(
        "--face-size-percent",
        dest="face_size_percent",
        type=int,
        default=None,
        help="Explicit split facecam percentage (e.g. 50 for split_50_50, 30 for split_30_70).",
    )

    parser.add_argument(
        "--cookies-from-browser",
        dest="cookies_from_browser",
        default=None,
        help="Optional browser name for yt-dlp --cookies-from-browser (e.g. chrome, edge).",
    )

    parser.add_argument(
        "--no-ai",
        dest="no_ai",
        action="store_true",
        help="Disable LLM calls and run deterministic local processing only.",
    )

    parser.add_argument(
        "--no-sfx",
        dest="no_sfx",
        action="store_true",
        help="Disable all added SFX cues (keeps original audio only).",
    )

    parser.add_argument(
        "--window-sec",
        dest="window_sec",
        type=float,
        default=35.0,
        help="Target clip window length in seconds for auto moment selection (default: 35.0).",
    )

    parser.add_argument(
        "--facecam-crop",
        dest="facecam_crop",
        default=None,
        help="Optional explicit facecam crop y1,y2,x1,x2 in source pixels.",
    )

    parser.add_argument(
        "--quality",
        dest="quality",
        choices=["fast", "balanced", "best"],
        default="balanced",
        help="Speed/quality preset (fast, balanced, best).",
    )

    parser.add_argument(
        "--no-clean-end",
        dest="no_clean_end",
        action="store_true",
        help="Disable snap_clean_end sentence-boundary extension.",
    )

    parser.add_argument(
        "--no-heatmap",
        dest="no_heatmap",
        action="store_true",
        help="Disable YouTube Most Replayed heatmap blending.",
    )

    parser.add_argument(
        "--no-game-aware",
        dest="no_game_aware",
        action="store_true",
        help="Disable automatic game keyword context detection.",
    )

    parser.add_argument(
        "--prepare-only",
        dest="prepare_only",
        action="store_true",
        help="Draft-first mode: slice segments, extract preview frame, transcribe/Hinglish, save draft manifest(s), skip Remotion MP4 render.",
    )

    parser.add_argument(
        "--count",
        dest="count",
        type=int,
        default=3,
        help="Maximum number of candidate clips to extract cleanly (default: 3).",
    )

    parser.add_argument(
        "--intent",
        dest="intent",
        type=str,
        default="",
        help="Natural-language intent prompt for moment selection (e.g. 'funny NPC banter').",
    )

    parser.add_argument(
        "--render",
        action="store_true",
        help="Trigger headless Remotion MP4 export after writing manifest.",
    )

    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    mode = args.mode
    out_dir = args.output_dir or os.path.join("output", mode)
    words_to_avoid = parse_words_to_avoid(args.words_to_avoid)
    perm_glossary = load_permanent_glossary()
    file_glossary = load_glossary_file(args.glossary)
    glossary_dict = dict(perm_glossary)
    if file_glossary:
        glossary_dict.update(file_glossary)
    if not glossary_dict:
        glossary_dict = None

    # Resolve default voice cloning reference assets if present
    default_voice_ref = os.path.join(REPO_ROOT, "assets", "voices", "narrator.wav")
    voice_ref = args.voice_ref or (default_voice_ref if os.path.isfile(default_voice_ref) else None)

    default_voice_ref_text = os.path.join(REPO_ROOT, "assets", "voices", "narrator.txt")
    voice_ref_text = args.voice_ref_text or (default_voice_ref_text if os.path.isfile(default_voice_ref_text) else None)

    tts_engine = args.tts_engine
    if not tts_engine:
        tts_engine = "qwen3" if voice_ref else "kokoro"

    print("=" * 64)
    print(f" ClipHavoc CLI Runner: Mode = {mode.upper()}")
    print(f" Input: {args.input_source}")
    print(f" Output directory: {out_dir}")
    if words_to_avoid:
        print(f" Words to avoid: {', '.join(words_to_avoid)}")
    if glossary_dict:
        print(f" Custom glossary terms: {len(glossary_dict)} loaded")
    if mode in ("faceless_guide", "comparison_split"):
        print(f" Voice engine: {tts_engine.upper()} (model: {args.qwen_model})")
        if voice_ref:
            print(f" Voice clone reference: {voice_ref}")
    print("=" * 64)

    eff_prepare_only = bool(args.prepare_only)
    eff_render = bool(args.render) and not eff_prepare_only
    eff_count = 1 if (args.start is not None and args.end is not None) else max(1, min(15, int(args.count or 3)))

    try:
        if mode == "stream_clip":
            preset = args.preset or "split_50_50"
            pre_effect = args.pre_effect or "none"
            parsed_facecam = None
            if args.facecam_crop:
                try:
                    parts = [int(v.strip()) for v in args.facecam_crop.split(",")]
                    if len(parts) == 4:
                        parsed_facecam = parts
                except Exception:
                    parsed_facecam = None
            result = run_stream_clip(
                url_or_path=args.input_source,
                output_dir=out_dir,
                words_to_avoid=words_to_avoid,
                preset=preset,
                pre_effect=pre_effect,
                start=args.start,
                end=args.end,
                render=eff_render,
                game_badge=args.game_badge,
                watermark=args.watermark,
                hook_text=args.hook_text,
                glossary_dict=glossary_dict,
                style_name=args.style,
                streamer_name=args.streamer,
                output_name=args.output_name,
                review_sheet=args.review_sheet and not eff_prepare_only,
                debug_safe_zones=args.debug_safe_zones,
                bgm_path=args.bgm,
                region=args.region,
                spoken_language=args.spoken_language,
                face_size_percent=args.face_size_percent,
                cookies_from_browser=args.cookies_from_browser,
                no_ai=args.no_ai,
                no_sfx=args.no_sfx,
                window_sec=args.window_sec,
                facecam_box=parsed_facecam,
                explicit_game_badge=("--game-badge" in sys.argv),
                clean_end=not args.no_clean_end,
                use_heatmap=not args.no_heatmap,
                game_aware=not args.no_game_aware,
                quality=args.quality,
                prepare_only=eff_prepare_only,
                count=eff_count,
                intent_prompt=getattr(args, "intent", "") or "",
            )

        elif mode == "npc_chaos":
            preset = args.preset or "full_game"
            pre_effect = args.pre_effect or "bw_zoom_freeze"
            result = run_npc_chaos(
                url_or_path=args.input_source,
                output_dir=out_dir,
                words_to_avoid=words_to_avoid,
                preset=preset,
                pre_effect=pre_effect,
                start=args.start,
                end=args.end,
                render=eff_render,
                game_badge=args.game_badge or "GTA 6 NPC",
                watermark=args.watermark,
                hook_text=args.hook_text,
                glossary_dict=glossary_dict,
                style_name=args.style,
                cookies_from_browser=args.cookies_from_browser,
                no_ai=args.no_ai,
                no_sfx=args.no_sfx,
                bgm_path=args.bgm,
                region=args.region,
                spoken_language=args.spoken_language,
                face_size_percent=args.face_size_percent,
                window_sec=args.window_sec,
                review_sheet=args.review_sheet and not eff_prepare_only,
                debug_safe_zones=args.debug_safe_zones,
                prepare_only=eff_prepare_only,
                output_name=args.output_name,
                count=eff_count,
                intent_prompt=getattr(args, "intent", "") or "",
            )

        elif mode == "faceless_guide":
            preset = args.preset or "full_game"
            pre_effect = args.pre_effect or "none"
            result = run_faceless_guide(
                url_or_path=args.input_source,
                output_dir=out_dir,
                topic=args.topic,
                words_to_avoid=words_to_avoid,
                preset=preset,
                pre_effect=pre_effect,
                render=eff_render,
                dry_run_tts=args.dry_run_tts,
                game_badge=args.game_badge or "GTA 6 GUIDE",
                watermark=args.watermark,
                hook_text=args.hook_text,
                glossary_dict=glossary_dict,
                style_name=args.style,
                cookies_from_browser=args.cookies_from_browser,
                no_ai=args.no_ai,
                no_sfx=args.no_sfx,
                bgm_path=args.bgm,
                face_size_percent=args.face_size_percent,
                review_sheet=args.review_sheet and not eff_prepare_only,
                debug_safe_zones=args.debug_safe_zones,
                tts_engine=tts_engine,
                voice_ref=voice_ref,
                voice_ref_text=voice_ref_text,
                qwen_model=args.qwen_model,
                prepare_only=eff_prepare_only,
                output_name=args.output_name,
                spoken_language=args.spoken_language,
            )

        elif mode == "comparison_split":
            preset = args.preset or "split_50_50"
            pre_effect = args.pre_effect or "none"
            result = run_comparison_split(
                source_a=args.input_source,
                source_b=args.clip_b,
                top_label=args.label_a,
                bottom_label=args.label_b,
                output_dir=out_dir,
                start_a=args.start or 0.0,
                end_a=args.end,
                start_b=args.start_b,
                end_b=args.end_b,
                duration_sec=float(args.window_sec or 15.0),
                audio_source=args.audio_source,
                preset=preset,
                pre_effect=pre_effect,
                render=eff_render,
                game_badge=args.game_badge or "COMPARISON",
                watermark=args.watermark,
                hook_text=args.hook_text,
                words_to_avoid=words_to_avoid,
                style_name=args.style,
                cookies_from_browser=args.cookies_from_browser,
                no_sfx=args.no_sfx,
                bgm_path=args.bgm,
                face_size_percent=args.face_size_percent,
                review_sheet=args.review_sheet and not eff_prepare_only,
                debug_safe_zones=args.debug_safe_zones,
                tts_engine=tts_engine,
                voice_ref=voice_ref,
                voice_ref_text=voice_ref_text,
                qwen_model=args.qwen_model,
                prepare_only=eff_prepare_only,
                output_name=args.output_name,
                spoken_language=args.spoken_language,
            )

        else:
            print(f"[ERROR] Unknown mode: {mode}", file=sys.stderr)
            return 1

        print("\n" + "=" * 64)
        print(" RUN COMPLETED SUCCESSFULLY")
        print(f" Manifest: {result.get('manifest_path')}")
        if result.get("rendered_mp4"):
            print(f" Rendered Video: {result.get('rendered_mp4')}")
        if result.get("review_sheet"):
            print(f" Review Sheet: {result.get('review_sheet')}")
        print("=" * 64)
        return 0

    except Exception as exc:
        print(f"\n[ERROR] Mode execution failed: {exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
