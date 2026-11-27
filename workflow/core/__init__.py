"""
workflow/core: Shared clean-room engine primitives.
- llm_router: Multi-provider task-based router, complete_json, rank_candidates_bidirectional, anti-hallucination hook gate
- fast_ingest: Hardened yt-dlp wrapper (JS runtime detection, retry ladder, 60s stall watchdog, live reject), audio energy windows
- hinglish_captions: 5-layer Hinglish caption engine, cache-first transcripts, Whisper cache verification, snap_clean_end
- games: Game keyword -> canonical name, hashtags, glossary, LLM spelling hint
- facecam_detect: Smarter 14-frame Sobel + YuNet/Haar + temporal-variance + borderless fallback detector
- tts_client: Voiceover generation with Kokoro/Qwen3 and dry-run fallback
- audio_dsp: 8kHz PCM streaming, 1s epoch analysis with YouTube heatmap blending, PCM cross-correlation alignment
- media_guard: Hardware encoder probing (h264_nvenc / libx264) and frozen-frame detection
"""

from .llm_router import (
    complete,
    complete_json,
    rank_candidates_bidirectional,
    verify_hook_and_highlights,
    generate_verified_hook,
)
from .fast_ingest import (
    LiveStreamRejectedError,
    StalledDownloadError,
    detect_js_runtimes,
    probe_youtube_metadata,
    fetch_youtube_word_captions,
    download_youtube_audio_resilient,
    download_youtube_video_slice_resilient,
    detect_audio_energy_windows,
    select_safe_whisper_model,
    apply_glossary,
    DEFAULT_GTA_GLOSSARY,
)
from .hinglish_captions import (
    DEFAULT_GLOSSARY_PATH,
    load_permanent_glossary,
    add_permanent_glossary_entry,
    verify_whisper_model_cache,
    resolve_cached_whisper_model,
    detect_spoken_route,
    resolve_transcript_language_route,
    transcribe_with_cache,
    load_cached_transcript,
    load_cached_transcript_bundle,
    save_cached_transcript,
    transliterate_token_to_hinglish,
    ai_repair_clip_captions,
    validate_and_apply_ai_repair,
    sanitize_caption_text,
    sanitize_caption_words,
    collapse_repeats,
    trim_leading_dead_air,
    snap_clean_end,
    process_hinglish_captions,
)
from .games import GameContext, detect_game_context
from .facecam_detect import (
    lookup_creator_facecam,
    detect_facecam,
    detect_facecam_crop,
)
from .tts_client import generate_voiceover, synthesize_story_beats
from .audio_dsp import (
    stream_audio_pcm_8k,
    extract_heatmap_curve,
    blend_heatmap_into_windows,
    compute_audio_dsp_epochs,
    align_slice_by_pcm_correlation,
)
from .media_guard import (
    probe_best_h264_encoder,
    get_encoder_video_args,
    is_frozen_clip,
)
from .job_queue import JobQueue, LANE_PIPELINE, LANE_REEXPORT
from .live_radar import (
    BUILTIN_GAMES,
    fetch_live_streams,
    load_watchlist,
    update_watchlist,
    capture_live_recent_segment,
)
from .publisher import (
    PublishQueue,
    PUBLISH_PLATFORMS,
    PUBLISH_STATUSES,
    get_accounts_overview,
    save_platform_config,
)
from .storage_cleaner import (
    inspect_clip_footprint,
    delete_clips,
    scan_orphan_temp,
    purge_orphan_temp,
    get_storage_summary,
)

__all__ = [
    "complete",
    "complete_json",
    "rank_candidates_bidirectional",
    "verify_hook_and_highlights",
    "generate_verified_hook",
    "LiveStreamRejectedError",
    "StalledDownloadError",
    "detect_js_runtimes",
    "probe_youtube_metadata",
    "fetch_youtube_word_captions",
    "download_youtube_audio_resilient",
    "download_youtube_video_slice_resilient",
    "detect_audio_energy_windows",
    "select_safe_whisper_model",
    "apply_glossary",
    "DEFAULT_GTA_GLOSSARY",
    "DEFAULT_GLOSSARY_PATH",
    "load_permanent_glossary",
    "add_permanent_glossary_entry",
    "verify_whisper_model_cache",
    "resolve_cached_whisper_model",
    "detect_spoken_route",
    "resolve_transcript_language_route",
    "transcribe_with_cache",
    "load_cached_transcript",
    "load_cached_transcript_bundle",
    "save_cached_transcript",
    "transliterate_token_to_hinglish",
    "ai_repair_clip_captions",
    "validate_and_apply_ai_repair",
    "sanitize_caption_text",
    "sanitize_caption_words",
    "collapse_repeats",
    "trim_leading_dead_air",
    "snap_clean_end",
    "process_hinglish_captions",
    "GameContext",
    "detect_game_context",
    "lookup_creator_facecam",
    "detect_facecam",
    "detect_facecam_crop",
    "generate_voiceover",
    "synthesize_story_beats",
    "stream_audio_pcm_8k",
    "extract_heatmap_curve",
    "blend_heatmap_into_windows",
    "compute_audio_dsp_epochs",
    "align_slice_by_pcm_correlation",
    "probe_best_h264_encoder",
    "get_encoder_video_args",
    "is_frozen_clip",
    "JobQueue",
    "LANE_PIPELINE",
    "LANE_REEXPORT",
    "BUILTIN_GAMES",
    "fetch_live_streams",
    "load_watchlist",
    "update_watchlist",
    "capture_live_recent_segment",
]
