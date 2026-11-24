"""
workflow/core: Shared clean-room engine primitives.
- llm_router: Multi-provider task-based router, complete_json, and rank_candidates_bidirectional
- fast_ingest: YouTube json3 subtitle parsing, audio energy windows, select_safe_whisper_model, apply_glossary
- tts_client: Voiceover generation with Kokoro-FastAPI and dry-run fallback
- audio_dsp: 8kHz PCM streaming, 1s epoch analysis (RMS, shout ratio, rolling z-score, bang), PCM cross-correlation alignment
- media_guard: Hardware encoder probing (h264_nvenc / libx264) and frozen-frame detection (tblend/signalstats YDIF)
"""

from .llm_router import complete, complete_json, rank_candidates_bidirectional
from .fast_ingest import (
    fetch_youtube_word_captions,
    detect_audio_energy_windows,
    select_safe_whisper_model,
    apply_glossary,
    DEFAULT_GTA_GLOSSARY,
)
from .tts_client import generate_voiceover, synthesize_story_beats
from .audio_dsp import (
    stream_audio_pcm_8k,
    compute_audio_dsp_epochs,
    align_slice_by_pcm_correlation,
)
from .media_guard import (
    probe_best_h264_encoder,
    get_encoder_video_args,
    is_frozen_clip,
)

__all__ = [
    "complete",
    "complete_json",
    "rank_candidates_bidirectional",
    "fetch_youtube_word_captions",
    "detect_audio_energy_windows",
    "select_safe_whisper_model",
    "apply_glossary",
    "DEFAULT_GTA_GLOSSARY",
    "generate_voiceover",
    "synthesize_story_beats",
    "stream_audio_pcm_8k",
    "compute_audio_dsp_epochs",
    "align_slice_by_pcm_correlation",
    "probe_best_h264_encoder",
    "get_encoder_video_args",
    "is_frozen_clip",
]
