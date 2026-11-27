"""
workflow/core/hinglish_captions.py

Clean-Room 5-Layer Hinglish Caption Engine:
  Cache-first transcripts:
    - Stores per-video word-level transcript.json in output/tmp/<video_id>/transcript.json.
    - Verifies required faster-whisper model files exist in cache before loading so
      half-downloaded models never silently hang.

  5-Stage Pipeline on [{word, start, end}]:
    (a) Devanagari script gate (\\u0900-\\u097F):
        Leave pure Latin/English tokens untouched; split precomposed nukta codepoints (U+0958-U+095F).
    (b) Deterministic Hinglish transliterator:
        - KEEP_HINDI protection (इन, बस, ना, पर, ...)
        - English gaming & everyday loanword whitelist WITH Hindi suffix stripping
          (-वाले/-वाला/-वाली/-वालों/-ों/-ें)
        - Common spoken Hindi chat-style dictionary
        - Right-to-left Hindi schwa-deletion rules + casual Hinglish trimming
    (c) apply_glossary(words, glossary_dict) preserving exact start/end timestamps.
    (d) Short-clip AI spelling repair (only on final 20-60s clip word list, ~80-150 words)
        via llm_router with 6 mandatory defensive validators in Python.
    (e) Hard sanitizer + snap_clean_end(words, target_end_sec, max_extend=8.0) +
        trim_leading_dead_air(words, max_dead_air=2.5).
"""

import copy
import difflib
import gc
import hashlib
import json
import logging
import os

logger = logging.getLogger(__name__)
import re
import sys
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

try:
    import dotenv as _dotenv
except ImportError:
    _dotenv = None

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
if _dotenv is not None:
    _env_file = os.path.join(_REPO_ROOT, ".env")
    if os.path.isfile(_env_file):
        _dotenv.load_dotenv(_env_file, override=False)


# ---------------------------------------------------------------------------
# Cache-First Transcript & Whisper Cache Verification
# ---------------------------------------------------------------------------

_DEFAULT_TMP_ROOT = os.path.join(_REPO_ROOT, "output", "tmp")

# CTranslate2 / faster-whisper required files
_WHISPER_REQUIRED_FILES = ("config.json", "model.bin")
_WHISPER_TOKENIZER_CANDIDATES = ("tokenizer.json", "vocabulary.json", "vocabulary.txt")


def is_cliphavoc_offline() -> bool:
    return os.getenv("CLIPHAVOC_OFFLINE", "").strip().lower() in ("1", "true", "yes")


def _get_hf_hub_cache_dirs() -> List[str]:
    dirs: List[str] = []
    for var in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        val = (os.getenv(var) or "").strip()
        if val and val not in dirs:
            dirs.append(val)
    hf_home = (os.getenv("HF_HOME") or "").strip()
    if hf_home:
        hub = os.path.join(hf_home, "hub")
        if hub not in dirs:
            dirs.append(hub)
    if not dirs:
        default_hub = os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")
        dirs.append(default_hub)
    return dirs


def get_hf_download_root() -> str:
    return _get_hf_hub_cache_dirs()[0]


def _check_snapshot_dir(snapshot_dir: str) -> bool:
    if not os.path.isdir(snapshot_dir):
        return False
    for req in _WHISPER_REQUIRED_FILES:
        fpath = os.path.join(snapshot_dir, req)
        if not os.path.isfile(fpath):
            return False
        min_bytes = 1_000_000 if req == "model.bin" else 10
        if os.path.getsize(fpath) < min_bytes:
            return False
    has_tok = any(
        os.path.isfile(os.path.join(snapshot_dir, cand))
        and os.path.getsize(os.path.join(snapshot_dir, cand)) > 10
        for cand in _WHISPER_TOKENIZER_CANDIDATES
    )
    return has_tok


def _hf_repo_folder_name(model_spec: str) -> str:
    """Map a stock Whisper size or HuggingFace 'owner/repo' spec to its HF hub cache folder name."""
    spec = (model_spec or "").strip()
    if spec.startswith("models--"):
        return spec
    if "/" in spec:
        owner, repo = spec.strip("/").split("/", 1)
        return f"models--{owner}--{repo}"
    return f"models--Systran--faster-whisper-{spec}"


def verify_whisper_model_cache(
    model_size: str = "base",
    cache_dir: Optional[str] = None,
) -> Tuple[bool, Optional[str], str]:
    """
    Verify all required faster-whisper / CTranslate2 model files exist and are non-truncated
    in the HuggingFace cache directory (supports stock sizes and 'owner/repo' IDs) before
    instantiating WhisperModel.

    Returns (is_valid, snapshot_path_or_none, reason).
    """
    spec = (model_size or "").strip()
    if spec and os.path.isdir(spec):
        ok = _check_snapshot_dir(spec)
        return (
            ok,
            spec if ok else None,
            "Verified local model directory." if ok else f"Incomplete model files in {spec}.",
        )

    hub_dirs = [cache_dir] if cache_dir else _get_hf_hub_cache_dirs()
    repo_folder = _hf_repo_folder_name(spec)
    checked_paths: List[str] = []

    for hub_dir in hub_dirs:
        model_root = os.path.join(hub_dir, repo_folder)
        snapshots_dir = os.path.join(model_root, "snapshots")
        checked_paths.append(snapshots_dir)
        if not os.path.isdir(snapshots_dir):
            continue

        # Check refs/main first if present
        ref_main = os.path.join(model_root, "refs", "main")
        candidate_snaps: List[str] = []
        if os.path.isfile(ref_main):
            try:
                with open(ref_main, "r", encoding="utf-8") as f:
                    rev = f.read().strip()
                if rev:
                    candidate_snaps.append(os.path.join(snapshots_dir, rev))
            except Exception as exc:
                logger.debug("Failed reading Whisper refs/main %s: %s", ref_main, exc)

        for entry in sorted(os.listdir(snapshots_dir)):
            snap_path = os.path.join(snapshots_dir, entry)
            if snap_path not in candidate_snaps:
                candidate_snaps.append(snap_path)

        for snap in candidate_snaps:
            if _check_snapshot_dir(snap):
                return True, snap, f"Verified complete Whisper cache at {snap}."

    return (
        False,
        None,
        f"Incomplete or missing Whisper cache for '{model_size}' (checked: {', '.join(checked_paths)}).",
    )


def resolve_cached_whisper_model(
    preferred_size: str = "base",
    cache_dir: Optional[str] = None,
) -> Tuple[str, str]:
    """
    Return (model_size_or_path, snapshot_path) for the best completely cached
    Whisper / CTranslate2 model, stepping down stock sizes cleanly rather than hanging
    on half-downloaded models. Explicit HuggingFace 'owner/repo' or local paths are never
    silently downgraded to stock Whisper sizes.
    Raises FileNotFoundError if no complete cached model exists.
    """
    pref = (preferred_size or "").strip()
    is_explicit_custom = bool(pref and ("/" in pref or pref.startswith("models--") or os.path.isdir(pref)))
    fallback_order = [pref] if is_explicit_custom else [pref, "small", "base", "tiny"]
    seen: Set[str] = set()
    ordered: List[str] = []
    for m in fallback_order:
        if m and m not in seen:
            seen.add(m)
            ordered.append(m)

    reasons: List[str] = []
    for m in ordered:
        ok, snap, reason = verify_whisper_model_cache(m, cache_dir=cache_dir)
        if ok and snap:
            if m != preferred_size:
                print(
                    f"[hinglish_captions:cache_guard] Preferred Whisper '{preferred_size}' not fully cached; "
                    f"using verified cached '{m}' ({snap})."
                )
            return m, snap
        reasons.append(f"{m}: {reason}")

    raise FileNotFoundError(
        "No complete faster-whisper model found in cache. Checked: " + " | ".join(reasons)
    )


def derive_video_id(url_or_path: str) -> str:
    """Derive a stable filesystem-safe video_id for per-video caching."""
    if isinstance(url_or_path, str):
        m = re.search(r"(?:v=|\/|youtu\.be\/|live\/)([0-9A-Za-z_-]{11})", url_or_path)
        if m and ("youtube.com" in url_or_path or "youtu.be" in url_or_path):
            return m.group(1)

    base = os.path.splitext(os.path.basename(str(url_or_path)))[0]
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "_", base).strip("_") or "video"
    if len(clean) > 48:
        digest = hashlib.sha1(str(url_or_path).encode("utf-8", errors="ignore")).hexdigest()[:8]
        clean = f"{clean[:39]}_{digest}"
    return clean


def get_transcript_cache_path(
    video_id_or_source: str,
    tmp_root: Optional[str] = None,
) -> str:
    """Return output/tmp/<video_id>/transcript.json path."""
    root = tmp_root or _DEFAULT_TMP_ROOT
    vid = (
        video_id_or_source
        if re.fullmatch(r"[A-Za-z0-9_\-]{3,64}", str(video_id_or_source))
        else derive_video_id(str(video_id_or_source))
    )
    return os.path.join(root, vid, "transcript.json")


def load_cached_transcript_bundle(
    video_id_or_source: str,
    tmp_root: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Load full transcript.json payload (words + language_detection + meta) if non-empty."""
    path = get_transcript_cache_path(video_id_or_source, tmp_root=tmp_root)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if isinstance(payload, dict):
            words = payload.get("words")
            if isinstance(words, list) and len(words) > 0:
                return payload
        elif isinstance(payload, list) and len(payload) > 0:
            return {"words": payload, "meta": {}, "language_detection": {}}
    except Exception:
        return None
    return None


def load_cached_transcript(
    video_id_or_source: str,
    tmp_root: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Load cached word-level transcript if present and non-empty."""
    bundle = load_cached_transcript_bundle(video_id_or_source, tmp_root=tmp_root)
    if bundle and isinstance(bundle.get("words"), list):
        return bundle["words"]
    return None


def save_cached_transcript(
    video_id_or_source: str,
    words: List[Dict[str, Any]],
    tmp_root: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
    language_detection: Optional[Dict[str, Any]] = None,
) -> str:
    """Persist raw word-level transcript.json (with language_detection) inside output/tmp/<video_id>/."""
    path = get_transcript_cache_path(video_id_or_source, tmp_root=tmp_root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload: Dict[str, Any] = {
        "video_id": derive_video_id(video_id_or_source)
        if not re.fullmatch(r"[A-Za-z0-9_\-]{3,64}", str(video_id_or_source))
        else str(video_id_or_source),
        "word_count": len(words),
        "meta": meta or {},
        "words": words,
    }
    if language_detection:
        payload["language_detection"] = language_detection
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    return path


def _is_cuda_whisper_ready() -> bool:
    """Return True only when CUDA runtime & cublas64_12.dll are actually loadable."""
    try:
        from workflow.media_utils import register_nvidia_dlls
        register_nvidia_dlls()
    except Exception as exc:
        logger.debug("NVIDIA DLL registration skipped during CUDA probe: %s", exc)

    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception as exc:
        logger.debug("ctranslate2 CUDA probe unavailable: %s", exc)
        return False

    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.WinDLL("cublas64_12.dll")
        except Exception as exc:
            logger.debug("cublas64_12.dll unavailable for CUDA Whisper: %s", exc)
            return False
    return True


def _resolve_hinglish_model_override() -> str:
    """Return optional direct-Hinglish CTranslate2 model path/ID from env, .env, or studio_settings.json."""
    if "CLIPHAVOC_HINGLISH_MODEL" in os.environ:
        return (os.environ.get("CLIPHAVOC_HINGLISH_MODEL") or "").strip()
    if _dotenv is not None:
        env_file = os.path.join(_REPO_ROOT, ".env")
        if os.path.isfile(env_file):
            try:
                vals = _dotenv.dotenv_values(env_file)
                dot_val = str(vals.get("CLIPHAVOC_HINGLISH_MODEL") or "").strip()
                if dot_val:
                    return dot_val
            except Exception:
                pass
    settings_path = os.path.join(_REPO_ROOT, "profiles", "studio_settings.json")
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return str(data.get("cliphavoc_hinglish_model") or "").strip()
        except Exception:
            pass
    return ""


def _resolve_whisper_model_source(preferred_model: str) -> Tuple[str, str, Optional[str], bool]:
    """
    Resolve (model_name, model_source, download_root, local_files_only) cleanly.
    When online, resolves/downloads the exact preferred model instead of silently
    stepping down to an older cached 'small' or 'base' model.
    """
    pref = (preferred_model or "").strip() or "base"
    if os.path.isdir(pref):
        return pref, pref, None, True
    ok, snap, _ = verify_whisper_model_cache(pref)
    if ok and snap:
        return pref, snap, None, True
    if is_cliphavoc_offline():
        model_name, model_source = resolve_cached_whisper_model(pref)
        return model_name, model_source, None, True
    download_root = get_hf_download_root()
    os.makedirs(download_root, exist_ok=True)
    print(
        f"[hinglish_captions] Whisper '{pref}' not cached locally; "
        f"downloading into HF cache ({download_root})..."
    )
    return pref, pref, download_root, False


def _instantiate_whisper_model(
    model_source: str,
    download_root: Optional[str],
    local_only: bool,
    compute_type: Optional[str] = None,
) -> Any:
    """Instantiate WhisperModel using CUDA int8_float16 (or explicit compute_type) when ready, else CPU."""
    from faster_whisper import WhisperModel
    from workflow.media_utils import register_nvidia_dlls

    register_nvidia_dlls()
    common_kw: Dict[str, Any] = {"local_files_only": local_only}
    if download_root:
        common_kw["download_root"] = download_root

    cuda_ct = (compute_type or "").strip() or "int8_float16"
    cpu_ct = (compute_type or "").strip() or "int8"

    if _is_cuda_whisper_ready():
        try:
            return WhisperModel(model_source, device="cuda", compute_type=cuda_ct, **common_kw)
        except Exception as exc:
            print(f"[hinglish_captions] CUDA Whisper init failed ({exc}); falling back to CPU.")
    try:
        return WhisperModel(model_source, device="cpu", compute_type=cpu_ct, **common_kw)
    except Exception:
        if cpu_ct != "int8":
            return WhisperModel(model_source, device="cpu", compute_type="int8", **common_kw)
        raise


def _release_whisper_model(model: Any) -> None:
    """Release WhisperModel and free CTranslate2 / CUDA memory strictly before loading another model."""
    try:
        del model
    except Exception:
        pass
    gc.collect()
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None:
        try:
            if torch_mod.cuda.is_available():
                torch_mod.cuda.empty_cache()
        except Exception:
            pass


def _select_probe_model_name() -> str:
    """Pick the smallest completely cached Whisper model for fast language probing."""
    for cand in ("tiny", "base", "small", "medium", "turbo", "large-v3"):
        ok, _, _ = verify_whisper_model_cache(cand)
        if ok:
            return cand
    return "tiny"


def detect_spoken_route(
    audio_path: str,
    explicit_language: str = "auto",
    metadata_hint: str = "",
) -> Dict[str, Any]:
    """
    Detect spoken audio route for captions & hooks:
      - 'english'  when en_prob >= 0.70 and indic_prob < 0.15 and no Devanagari in metadata_hint
      - 'hinglish' when top_lang in ('hi', 'ur') or indic_prob >= 0.15 (or Devanagari hint)
      - 'native'   for all other languages (preserving detected_language)
    Explicit 'en'/'english' or 'hi'/'hinglish' overrides auto-detection immediately.
    """
    exp = str(explicit_language or "auto").strip().lower()
    if exp in ("en", "english"):
        return {
            "route": "english",
            "detected_language": "en",
            "confidence": 1.0,
            "en_prob": 1.0,
            "indic_prob": 0.0,
            "explicit": True,
        }
    if exp in ("hi", "hinglish", "hindi"):
        return {
            "route": "hinglish",
            "detected_language": "hi",
            "confidence": 1.0,
            "en_prob": 0.0,
            "indic_prob": 1.0,
            "explicit": True,
        }
    if exp and exp != "auto":
        return {
            "route": "native",
            "detected_language": exp,
            "confidence": 1.0,
            "en_prob": 0.0,
            "indic_prob": 0.0,
            "explicit": True,
        }

    from workflow.media_utils import load_audio_pcm

    audio_arr = load_audio_pcm(audio_path, sample_rate=16000)
    probe_pref = _select_probe_model_name()
    _, probe_src, probe_dl, probe_local = _resolve_whisper_model_source(probe_pref)
    probe_model = _instantiate_whisper_model(probe_src, probe_dl, probe_local)
    try:
        try:
            top_lang, confidence, all_probs = probe_model.detect_language(
                audio_arr,
                vad_filter=True,
                language_detection_segments=3,
            )
        except Exception as vad_exc:
            print(f"[hinglish_captions:lang_probe] VAD probe fallback ({vad_exc}); retrying without VAD.")
            top_lang, confidence, all_probs = probe_model.detect_language(
                audio_arr,
                vad_filter=False,
                language_detection_segments=3,
            )
    finally:
        # Always release probe model before loading any downstream Whisper / Hinglish model
        _release_whisper_model(probe_model)

    probs: Dict[str, float] = {str(k).lower(): float(v) for k, v in (all_probs or [])}
    top = str(top_lang or "").strip().lower() or "en"
    en_prob = probs.get("en", 1.0 if top == "en" else 0.0)
    indic_prob = probs.get("hi", 0.0) + probs.get("ur", 0.0)
    has_deva_hint = has_devanagari(metadata_hint or "")

    if en_prob >= 0.70 and indic_prob < 0.15 and not has_deva_hint:
        route = "english"
    elif top in ("hi", "ur") or indic_prob >= 0.15 or has_deva_hint:
        route = "hinglish"
    else:
        route = "native"

    result = {
        "route": route,
        "detected_language": top,
        "confidence": round(float(confidence or 0.0), 4),
        "en_prob": round(float(en_prob), 4),
        "indic_prob": round(float(indic_prob), 4),
        "explicit": False,
    }
    print(
        f"[hinglish_captions:lang_probe] route={route} detected={top} "
        f"conf={result['confidence']:.2f} en={result['en_prob']:.2f} hi+ur={result['indic_prob']:.2f}"
    )
    return result


def transcribe_with_cache(
    audio_or_video_path: str,
    video_id: Optional[str] = None,
    preferred_model: str = "base",
    tmp_root: Optional[str] = None,
    language: Optional[str] = "auto",
    force_refresh: bool = False,
    metadata_hint: str = "",
    speech_filter: bool = False,
) -> List[Dict[str, Any]]:
    """
    Cache-first transcription with automatic English / Hinglish / Native routing:
      1. Return output/tmp/<video_id>/transcript.json immediately if cached.
      2. Run detect_spoken_route() using lightweight VAD-filtered probe and free probe VRAM.
      3. Load either optional CLIPHAVOC_HINGLISH_MODEL or verified faster-whisper model,
         transcribe strictly one model at a time (full 0-8 kHz spectrum by default),
         collapse hallucinated repeats, release VRAM, and persist transcript.json.
    """
    vid = video_id or derive_video_id(audio_or_video_path)
    if not force_refresh:
        cached = load_cached_transcript(vid, tmp_root=tmp_root)
        if cached:
            print(
                f"[hinglish_captions:cache] Loaded cached transcript for '{vid}' "
                f"({len(cached)} words) -> skipping Whisper."
            )
            return cached

    det = detect_spoken_route(
        audio_or_video_path,
        explicit_language=language or "auto",
        metadata_hint=metadata_hint,
    )
    route = det["route"]
    hinglish_override = _resolve_hinglish_model_override() if route == "hinglish" else ""
    direct_hinglish = bool(hinglish_override)

    target_pref = hinglish_override if direct_hinglish else preferred_model
    model_name, model_source, download_root, local_only = _resolve_whisper_model_source(target_pref)

    from workflow.media_utils import load_audio_pcm

    audio_pcm = load_audio_pcm(audio_or_video_path, speech_filter=speech_filter)
    transcribe_kwargs: Dict[str, Any] = {
        "word_timestamps": True,
        "vad_filter": True,
        "condition_on_previous_text": False,
    }

    if route == "english":
        transcribe_kwargs["language"] = "en"
    elif route == "hinglish":
        if direct_hinglish:
            # Direct Hinglish CT2 models (e.g. abhayhadez/anchor-hinglish-apex-ct2)
            # emit clean Romanized Hinglish + valid word timestamps when locked to language="en".
            transcribe_kwargs["language"] = "en"
        else:
            # Always lock stock Whisper to Hindi on Hinglish route so code-switched audio never drifts to Urdu script
            transcribe_kwargs["language"] = "hi"
            transcribe_kwargs["initial_prompt"] = "नमस्ते भाई, पुलिस आ गई! GTA 6 gameplay, ruko chalo."
    elif route == "native" and det.get("detected_language"):
        transcribe_kwargs["language"] = det["detected_language"]

    if direct_hinglish:
        model = _instantiate_whisper_model(
            model_source,
            download_root,
            local_only,
            compute_type="default",
        )
    else:
        model = _instantiate_whisper_model(model_source, download_root, local_only)
    try:
        try:
            segs, inf = model.transcribe(audio_pcm, **transcribe_kwargs)
            segments_list = list(segs)
        except Exception as vad_err:
            if transcribe_kwargs.get("vad_filter"):
                fallback_kw = dict(transcribe_kwargs)
                fallback_kw["vad_filter"] = False
                segs, inf = model.transcribe(audio_pcm, **fallback_kw)
                segments_list = list(segs)
            else:
                raise vad_err
    finally:
        _release_whisper_model(model)

    words: List[Dict[str, Any]] = []
    for seg in segments_list:
        if seg.words:
            for w in seg.words:
                txt = (w.word or "").strip()
                if txt:
                    words.append(
                        {
                            "word": txt,
                            "start": round(float(w.start), 3),
                            "end": round(float(w.end), 3),
                        }
                    )
    words = collapse_repeats(words, limit=3)

    detected_lang_final = str(
        det.get("detected_language") or getattr(inf, "language", "") or ("en" if route == "english" else "hi")
    ).lower()
    lang_detection_payload = {
        "route": route,
        "detected_language": detected_lang_final,
        "confidence": det.get("confidence", 0.0),
        "en_prob": det.get("en_prob", 0.0),
        "indic_prob": det.get("indic_prob", 0.0),
        "explicit": bool(det.get("explicit", False)),
        "direct_hinglish_model": direct_hinglish,
    }

    save_cached_transcript(
        vid,
        words,
        tmp_root=tmp_root,
        meta={
            "model": model_name,
            "detected_language": detected_lang_final,
            "direct_hinglish_model": direct_hinglish,
            "source": audio_or_video_path,
        },
        language_detection=lang_detection_payload,
    )
    print(
        f"[hinglish_captions] Transcribed & cached {len(words)} words "
        f"(route={route}, lang={detected_lang_final}) -> output/tmp/{vid}/transcript.json"
    )
    return words


def resolve_transcript_language_route(
    words: Optional[List[Dict[str, Any]]],
    video_id: str,
    tmp_root: Optional[str] = None,
    explicit_language: Optional[str] = "auto",
    region: Optional[str] = None,
    metadata_hint: str = "",
) -> Dict[str, Any]:
    """
    Resolve effective {route, detected_language, direct_hinglish_model} after
    transcript acquisition without reloading Whisper models.
    """
    exp = str(explicit_language or "auto").strip().lower()
    if exp in ("en", "english"):
        return {"route": "english", "detected_language": "en", "direct_hinglish_model": False}
    if exp in ("hi", "hinglish", "hindi"):
        return {
            "route": "hinglish",
            "detected_language": "hi",
            "direct_hinglish_model": bool(_resolve_hinglish_model_override()),
        }
    if exp and exp != "auto":
        return {"route": "native", "detected_language": exp, "direct_hinglish_model": False}

    bundle = load_cached_transcript_bundle(video_id, tmp_root=tmp_root)
    if bundle and isinstance(bundle.get("language_detection"), dict) and bundle["language_detection"].get("route"):
        return dict(bundle["language_detection"])

    if region == "in":
        return {
            "route": "hinglish",
            "detected_language": "hi",
            "direct_hinglish_model": bool(_resolve_hinglish_model_override()),
        }

    has_deva_words = any(
        has_devanagari(str(w.get("word") or w.get("text") or ""))
        for w in (words or [])
    )
    if has_deva_words or has_devanagari(metadata_hint or ""):
        return {
            "route": "hinglish",
            "detected_language": "hi",
            "direct_hinglish_model": bool(_resolve_hinglish_model_override()),
        }

    return {"route": "english", "detected_language": "en", "direct_hinglish_model": False}


# ---------------------------------------------------------------------------
# Stage (a): Devanagari Script Gate & Precomposed Nukta Decomposition
# ---------------------------------------------------------------------------

HAS_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_DEVANAGARI_RUN_RE = re.compile(r"[\u0900-\u097F]+")

# Split precomposed nukta codepoints U+0958..U+095F into base + U+093C
_NUKTA_DECOMPOSE_MAP: Dict[str, str] = {
    "\u0958": "\u0915\u093c",  # क़ -> क + ़
    "\u0959": "\u0916\u093c",  # ख़ -> ख + ़
    "\u095a": "\u0917\u093c",  # ग़ -> ग + ़
    "\u095b": "\u091c\u093c",  # ज़ -> ज + ़
    "\u095c": "\u0921\u093c",  # ड़ -> ड + ़
    "\u095d": "\u0922\u093c",  # ढ़ -> ढ + ़
    "\u095e": "\u092b\u093c",  # फ़ -> फ + ़
    "\u095f": "\u092f\u093c",  # य़ -> य + ़
}


def has_devanagari(text: str) -> bool:
    """Return True if text contains any Devanagari character (U+0900..U+097F)."""
    return bool(text and HAS_DEVANAGARI_RE.search(text))


def split_precomposed_nukta(text: str) -> str:
    """
    Split precomposed Devanagari nukta codepoints (U+0958-U+095F) into
    base consonant + combining nukta (U+093C) before transliteration.
    """
    if not text:
        return text
    # First normalize NFC so any existing base+nukta or half forms are canonical,
    # then explicitly decompose U+0958..U+095F.
    out = unicodedata.normalize("NFC", text)
    for pre, decomposed in _NUKTA_DECOMPOSE_MAP.items():
        if pre in out:
            out = out.replace(pre, decomposed)
    return out


# ---------------------------------------------------------------------------
# Stage (b): Deterministic Hinglish Transliterator
# ---------------------------------------------------------------------------

# Hindi-first words protected from ever converting into English words
KEEP_HINDI: Dict[str, str] = {
    "इन": "in",
    "बस": "bas",
    "ना": "na",
    "पर": "par",
    "तो": "toh",
    "कि": "ki",
    "की": "ki",
    "का": "ka",
    "के": "ke",
    "को": "ko",
    "से": "se",
    "ने": "ne",
    "पे": "pe",
    "में": "mein",
    "मैं": "main",
    "ही": "hi",
    "भी": "bhi",
    "है": "hai",
    "हैं": "hain",
    "हो": "ho",
    "था": "tha",
    "थी": "thi",
    "थे": "the",
    "ये": "yeh",
    "यह": "yeh",
    "वो": "woh",
    "वह": "woh",
    "जो": "jo",
    "क्या": "kya",
    "क्यों": "kyun",
    "क्योंकि": "kyunki",
    "कब": "kab",
    "जब": "jab",
    "तब": "tab",
    "अब": "ab",
    "सब": "sab",
    "कुछ": "kuch",
    "कौन": "kaun",
    "कैसे": "kaise",
    "कैसा": "kaisa",
    "कैसी": "kaisi",
    "और": "aur",
    "या": "ya",
    "लेकिन": "lekin",
    "मगर": "magar",
    "अगर": "agar",
    "मतलब": "matlab",
    "फिर": "phir",
    "हम": "hum",
    "तुम": "tum",
    "आप": "aap",
}

KEEP_HINDI_ROMAN: Set[str] = set(KEEP_HINDI.values()) | {
    "in", "bas", "na", "par", "toh", "ki", "ka", "ke", "ko", "se", "ne", "pe",
    "mein", "main", "hi", "bhi", "hai", "hain", "ho", "tha", "thi", "the",
    "yeh", "woh", "jo", "kya", "kyun", "kyunki", "kab", "jab", "tab", "ab",
    "sab", "kuch", "kaun", "kaise", "kaisa", "kaisi", "aur", "ya", "lekin",
    "magar", "agar", "matlab", "phir", "hum", "tum", "aap",
}

# Devanagari spellings of English gaming, creator, vehicle, weapon, UI & everyday loanwords
# (100% clean-room authored; indexed through _normalize_devanagari_key)
_DEVANAGARI_LOANWORD_MAP: Dict[str, str] = {
    # Existing core GTA / gaming / broadcast terms
    "पुलिस": "police", "पूलिस": "police", "पोलिस": "police",
    "एनपीसी": "npc", "एनपिसी": "npc", "एनपीसीज": "npcs", "एनपिसीज": "npcs",
    "फोन": "phone", "फोन्स": "phones",
    "गेम": "game", "गेम्स": "games", "गेमज": "games",
    "कार": "car", "कार्स": "cars",
    "रिवाइव": "revive", "रिवाईव": "revive",
    "हैकर": "hacker", "हैकर्स": "hackers",
    "डैमेज": "damage", "डेमेज": "damage",
    "रियलिस्टिक": "realistic", "रियलिस्टीक": "realistic", "रियालिस्टिक": "realistic",
    "एम्बुलेंस": "ambulance", "एंबुलेंस": "ambulance", "एम्ब्युलेंस": "ambulance",
    "एम्बुलेंसज": "ambulances", "एम्बुलेंसेस": "ambulances", "एम्बुलेंसेज": "ambulances",
    "लेडीज": "ladies", "लेडीस": "ladies",
    "जेसन": "jason", "जैसन": "jason",
    "लूसिया": "lucia", "लुसिया": "lucia",
    "वाइस": "vice", "वाईस": "vice",
    "सिटी": "city", "सीटी": "city",
    "लियोनिडा": "leonida", "लिओनिडा": "leonida", "लियोनीडा": "leonida",
    "क्लच": "clutch",
    "मिशन": "mission", "मीशन": "mission", "मिशन्स": "missions",
    "स्नीक": "sneak", "स्निक": "sneak",
    "स्ट्रीम": "stream", "स्ट्रीम्स": "streams", "स्ट्रीमर": "streamer", "स्ट्रीमर्स": "streamers",
    "वीडियो": "video", "विडियो": "video", "वीडियोज": "videos",
    "ब्रो": "bro",
    "गाइज": "guys", "गाइस": "guys",
    "सॉरी": "sorry", "सोरी": "sorry",
    "वेट": "wait",
    "स्टॉप": "stop", "स्टोप": "stop",
    "गन": "gun", "गन्स": "guns", "गंस": "guns",
    "किल": "kill", "किल्स": "kills",
    "शॉट": "shot", "शोट": "shot", "शॉट्स": "shots",

    # Gaming, esports & mechanics
    "हेडशॉट": "headshot", "हेडशॉट्स": "headshots",
    "बॉस": "boss", "बॉसफाइट": "bossfight", "बॉसफाइट्स": "bossfights",
    "लेवल": "level", "लेवल्स": "levels",
    "सर्वर": "server", "सर्वर्स": "servers",
    "लैग": "lag",
    "पिंग": "ping",
    "लॉबी": "lobby", "लॉबीज": "lobbies",
    "स्क्वाड": "squad", "स्क्वॉड": "squad", "स्क्वाड्स": "squads",
    "डुओ": "duo", "सोलो": "solo", "ट्रायो": "trio",
    "टीम": "team", "टीम्स": "teams", "टीममेट": "teammate", "टीममेट्स": "teammates",
    "एनिमी": "enemy", "एनीमी": "enemy", "एनिमीज": "enemies",
    "बॉट": "bot", "बॉट्स": "bots",
    "नूब": "noob", "नूब्स": "noobs", "प्रो": "pro", "लेजेंड": "legend", "लेजेंडरी": "legendary",
    "रिस्पॉन": "respawn", "रीस्पॉन": "respawn", "स्पॉन": "spawn",
    "चेकपॉइंट": "checkpoint", "चेकपोइंट": "checkpoint", "चेकपॉइंट्स": "checkpoints",
    "कटसीन": "cutscene", "कटसीन्स": "cutscenes",
    "ट्रेलर": "trailer", "ट्रेलर्स": "trailers",
    "अपडेट": "update", "अपडेट्स": "updates",
    "पैच": "patch",
    "ग्लिच": "glitch", "ग्लिचेस": "glitches",
    "बग": "bug", "बग्स": "bugs",
    "क्रैश": "crash",
    "हैक": "hack", "हैक्स": "hacks", "ऐमबॉट": "aimbot", "वॉलहैक": "wallhack",
    "चीट": "cheat", "चीटर": "cheater", "चीट्स": "cheats",
    "बैन": "ban", "रिपोर्ट": "report",
    "रैंक": "rank", "रैंक्ड": "ranked", "टियर": "tier", "ट्रॉफी": "trophy",
    "मैच": "match", "मैचेस": "matches", "मैचमेकिंग": "matchmaking", "राउंड": "round",
    "लूट": "loot", "ड्रॉप": "drop", "एयरड्रॉप": "airdrop", "क्रेट": "crate",
    "ज़ोन": "zone", "सेफजोन": "safezone", "प्लेज़ोन": "playzone", "स्टॉर्म": "storm", "सर्कल": "circle",
    "हेल्थ": "health", "आर्मर": "armor", "शील्ड": "shield", "वेस्ट": "vest", "हेलमेट": "helmet",
    "मेडकिट": "medkit", "बैंडेज": "bandage",
    "नॉक": "knock", "नॉकआउट": "knockout", "फिनिश": "finish",
    "असिस्ट": "assist", "स्ट्रीक": "streak", "वाइप": "wipe",
    "रश": "rush", "कैंप": "camp", "कैंपर": "camper", "फ्लैंक": "flank", "रोटेट": "rotate",
    "पुश": "push", "होल्ड": "hold", "स्टेल्थ": "stealth", "कवर": "cover", "पीक": "peek",
    "स्प्रे": "spray", "रिकॉइल": "recoil", "रीलोड": "reload", "एमो": "ammo", "मैग": "mag",
    "स्कोप": "scope", "अटैचमेंट": "attachment", "इन्वेंट्री": "inventory", "बैकपैक": "backpack",
    "स्किन": "skin", "स्किन्स": "skins", "इमोट": "emote", "बंडल": "bundle", "कैरेक्टर": "character",
    "क्वेस्ट": "quest", "हाइस्ट": "heist", "हीस्ट": "heist", "बाउंटी": "bounty",
    "वॉन्टेड": "wanted", "स्टार": "star", "स्टार्स": "stars", "स्कोर": "score",
    "कॉइन": "coin", "कॉइन्स": "coins", "डायमंड": "diamond", "डायमंड्स": "diamonds",
    "मैप": "map", "मिनीमैप": "minimap", "राडार": "radar", "रडार": "radar",
    "मल्टीप्लेयर": "multiplayer", "सिंगलप्लेयर": "singleplayer",
    "कंट्रोलर": "controller", "जॉयस्टिक": "joystick", "कीबोर्ड": "keyboard", "माउस": "mouse", "हेडसेट": "headset",
    "विन": "win", "विनर": "winner", "कॉम्बो": "combo", "अल्टीमेट": "ultimate", "एबिलिटी": "ability",
    "कूलडाउन": "cooldown", "स्टैमिना": "stamina", "माना": "mana", "पोर्टल": "portal",
    "डंजन": "dungeon", "रेड": "raid", "एरिना": "arena", "टूर्नामेंट": "tournament",
    "स्क्रिम": "scrim", "स्क्रिम्स": "scrims", "कस्टम": "custom", "रूम": "room",
    "स्पेक्टेट": "spectate", "रीप्ले": "replay", "बैटल": "battle", "रॉयल": "royale",

    # Weapons & combat
    "स्नाइपर": "sniper", "स्नाइपर्स": "snipers",
    "राइफल": "rifle", "शॉटगन": "shotgun", "पिस्टल": "pistol", "रिवॉल्वर": "revolver",
    "लांचर": "launcher", "रॉकेट": "rocket", "मिसाइल": "missile",
    "ग्रेनेड": "grenade", "ग्रेनेड्स": "grenades", "बॉम्ब": "bomb", "बम": "bomb",
    "फ्लैशबैंग": "flashbang", "स्मोक": "smoke", "मोलोटोव": "molotov", "माइन": "mine",
    "ब्लास्ट": "blast", "एक्सप्लोजन": "explosion", "बुलेट": "bullet", "बुलेट्स": "bullets",
    "ट्रिगर": "trigger", "नाइफ": "knife", "स्वॉर्ड": "sword", "कटाना": "katana",
    "हैमर": "hammer", "बैट": "bat", "लेज़र": "laser", "क्रॉसहेयर": "crosshair",
    "साइलेंसर": "silencer", "सप्रेसर": "suppressor", "टैंक": "tank", "टैंक्स": "tanks", "टरेट": "turret",

    # Vehicles & transport
    "बाइक": "bike", "बाइक्स": "bikes", "मोटरसाइकिल": "motorcycle", "स्कूटर": "scooter",
    "ट्रक": "truck", "ट्रक्स": "trucks", "वैन": "van", "जीप": "jeep", "सेडान": "sedan",
    "सुपरकार": "supercar", "टैक्सी": "taxi", "कैब": "cab", "फायरट्रक": "firetruck",
    "ट्रेन": "train", "मेट्रो": "metro", "ट्राम": "tram",
    "हेलीकॉप्टर": "helicopter", "हेलिकॉप्टर": "helicopter", "चॉपर": "chopper",
    "प्लेन": "plane", "एयरप्लेन": "airplane", "जेट": "jet",
    "बोट": "boat", "शिप": "ship", "यॉट": "yacht", "सबमरीन": "submarine",
    "व्हील": "wheel", "टायर": "tire", "ब्रेक": "brake", "हैंडब्रेक": "handbrake",
    "गियर": "gear", "नाइट्रो": "nitro", "बूस्ट": "boost", "ड्रिफ्ट": "drift",
    "गैराज": "garage", "पार्किंग": "parking", "ट्रैफिक": "traffic", "सिग्नल": "signal",
    "हाईवे": "highway", "हाइवे": "highway", "फ्लाईओवर": "flyover", "ब्रिज": "bridge", "टनल": "tunnel",
    "फ्यूल": "fuel", "पेट्रोल": "petrol", "डीजल": "diesel", "इंजन": "engine",
    "स्पीड": "speed", "टर्बो": "turbo", "एक्सीडेंट": "accident",

    # Creator, social media & video production
    "शॉर्ट्स": "shorts", "शॉर्ट": "short",
    "रील": "reel", "रील्स": "reels",
    "वायरल": "viral", "ट्रेंडिंग": "trending",
    "सब्सक्राइब": "subscribe", "सब्सक्राइबर": "subscriber", "सब्सक्राइबर्स": "subscribers",
    "लाइक": "like", "लाइक्स": "likes", "डिसलाइक": "dislike",
    "कमेंट": "comment", "कॉमेंट": "comment", "कमेंट्स": "comments",
    "शेयर": "share", "फॉलो": "follow", "फॉलोअर": "follower", "फॉलोअर्स": "followers",
    "लाइव": "live", "लाइवस्ट्रीम": "livestream",
    "चैट": "chat", "चैट्स": "chats", "सुपरचैट": "superchat", "डोनेशन": "donation",
    "माइक": "mic", "माइक्रोफोन": "microphone",
    "कैमरा": "camera", "कैमरे": "camera", "वेबकैम": "webcam",
    "स्क्रीन": "screen", "स्क्रीनशॉट": "screenshot",
    "रिकॉर्ड": "record", "रिकॉर्डिंग": "recording", "रिकॉर्डर": "recorder",
    "एडिट": "edit", "एडिटर": "editor", "एडिटिंग": "editing",
    "रेंडर": "render", "रेंडरिंग": "rendering",
    "एक्सपोर्ट": "export", "इम्पोर्ट": "import",
    "फ्रेम": "frame", "फ्रेम्स": "frames",
    "ऑडियो": "audio", "ओडियो": "audio", "वॉइस": "voice", "वॉइसओवर": "voiceover",
    "कैप्शन": "caption", "कैप्शन्स": "captions", "सबटाइटल": "subtitle", "सबटाइटल्स": "subtitles",
    "थंबनेल": "thumbnail", "टाइटल": "title", "डिस्क्रिप्शन": "description",
    "टैग": "tag", "टैग्स": "tags", "चैनल": "channel", "प्रोफाइल": "profile", "अकाउंट": "account",
    "स्टूडियो": "studio", "अपलोड": "upload", "डाउनलोड": "download",
    "क्लिप": "clip", "क्लिप्स": "clips", "मोंटाज": "montage", "व्लॉग": "vlog", "पॉडकास्ट": "podcast",
    "कंटेंट": "content", "क्रिएटर": "creator", "ऑडियंस": "audience",
    "व्यू": "view", "व्यूज": "views", "व्यूअर": "viewer", "व्यूअर्स": "viewers",
    "वॉचटाइम": "watchtime", "एल्गोरिदम": "algorithm", "कॉपीराइट": "copyright", "स्ट्राइक": "strike",
    "स्पॉन्सर": "sponsor", "कोलैब": "collab", "गिवअवे": "giveaway",
    "मीम": "meme", "मीम्स": "memes", "प्रैंक": "prank", "रोस्ट": "roast",
    "रिएक्शन": "reaction", "रिव्यू": "review", "चैलेंज": "challenge", "ट्यूटोरियल": "tutorial", "गाइड": "guide",

    # UI, tech & devices
    "मोबाइल": "mobile", "स्मार्टफोन": "smartphone", "आईफोन": "iphone", "एंड्रॉइड": "android",
    "टैबलेट": "tablet", "आईपैड": "ipad", "लैपटॉप": "laptop", "कंप्यूटर": "computer",
    "मॉनिटर": "monitor", "डिस्प्ले": "display", "स्पीकर": "speaker",
    "हेडफोन": "headphone", "हेडफोन्स": "headphones", "ईयरफोन": "earphone", "ईयरफोन्स": "earphones",
    "चार्जर": "charger", "केबल": "cable", "बैटरी": "battery", "पावर": "power",
    "वाईफाई": "wifi", "इंटरनेट": "internet", "नेटवर्क": "network", "राउटर": "router", "डेटा": "data",
    "ऐप": "app", "ऐप्स": "apps", "सॉफ्टवेयर": "software", "हार्डवेयर": "hardware",
    "स्टोरेज": "storage", "मेमोरी": "memory", "फाइल": "file", "फाइल्स": "files", "फोल्डर": "folder",
    "लिंक": "link", "बटन": "button", "मेनू": "menu", "मेन्यू": "menu",
    "ऑप्शन": "option", "ऑप्शन्स": "options", "सेटिंग": "setting", "सेटिंग्स": "settings",
    "नोटिफिकेशन": "notification", "अलर्ट": "alert", "पॉपअप": "popup",
    "लॉगिन": "login", "लॉगआउट": "logout", "पासवर्ड": "password", "कोड": "code",
    "ऑनलाइन": "online", "ऑफलाइन": "offline", "एरर": "error", "फ्रीज": "freeze", "लोडिंग": "loading",
    "इंस्टॉल": "install", "रीस्टार्ट": "restart", "रीसेट": "reset", "सेव": "save", "डिलीट": "delete",
    "कॉपी": "copy", "पेस्ट": "paste", "सर्च": "search", "फिल्टर": "filter", "ज़ूम": "zoom",

    # Places, locations & everyday creator/gaming terms
    "हॉस्पिटल": "hospital", "एयरपोर्ट": "airport", "स्टेशन": "station",
    "होटल": "hotel", "हॉटेल": "hotel", "मोटेल": "motel", "रेस्टोरेंट": "restaurant", "कैफे": "cafe",
    "मॉल": "mall", "मार्केट": "market", "शॉप": "shop", "स्टोर": "store",
    "बैंक": "bank", "ऑफिस": "office", "स्कूल": "school", "कॉलेज": "college", "यूनिवर्सिटी": "university",
    "क्लास": "class", "एग्जाम": "exam", "हॉस्टल": "hostel", "अपार्टमेंट": "apartment", "फ्लैट": "flat",
    "बिल्डिंग": "building", "टावर": "tower", "स्ट्रीट": "street", "रोड": "road",
    "बीच": "beach", "बीचेस": "beaches", "पार्क": "park", "गार्डन": "garden",
    "स्टेडियम": "stadium", "ग्राउंड": "ground", "जिम": "gym", "पूल": "pool", "क्लब": "club", "पार्टी": "party",
    "टिकट": "ticket", "कार्ड": "card", "कैश": "cash", "बिल": "bill", "बजट": "budget",
    "प्राइस": "price", "डिस्काउंट": "discount", "ऑफर": "offer", "ऑर्डर": "order",
    "डिलीवरी": "delivery", "पार्सल": "parcel",
    "बोतल": "bottle", "ग्लास": "glass", "कप": "cup", "प्लेट": "plate",
    "कॉफी": "coffee", "पिज़्ज़ा": "pizza", "बर्गर": "burger", "सैंडविच": "sandwich", "केक": "cake", "चॉकलेट": "chocolate",
    "जैकेट": "jacket", "शर्ट": "shirt", "पैंट": "pant", "जींस": "jeans", "शूज़": "shoes", "बैग": "bag",
    "रिंग": "ring", "बॉक्स": "box", "लॉक": "lock", "विंडो": "window", "फ्लोर": "floor", "रूफ": "roof",
    "टेबल": "table", "चेयर": "chair", "बेड": "bed", "सोफा": "sofa",
    "लाइट": "light", "फैन": "fan", "फ्रिज": "fridge", "टीवी": "tv",
    "मूवी": "movie", "सिनेमा": "cinema", "म्यूजिक": "music", "सॉन्ग": "song", "साउंड": "sound", "वॉल्यूम": "volume",
    "प्रॉब्लम": "problem", "टेंशन": "tension", "प्रेशर": "pressure", "प्लान": "plan", "आइडिया": "idea",
    "स्टाइल": "style", "फैशन": "fashion", "मॉडल": "model", "हीरो": "hero", "विलेन": "villain",
    "ड्यूड": "dude", "मैडम": "madam", "मैम": "maam", "फ्रेंड": "friend", "पार्टनर": "partner",
    "ग्रुप": "group", "फैमिली": "family", "डॉक्टर": "doctor", "नर्स": "nurse",
    "ड्राइवर": "driver", "गार्ड": "guard", "पायलट": "pilot", "कैप्टन": "captain", "एजेंट": "agent", "डिटेक्टिव": "detective",
    "गैंग": "gang", "गैंगस्टर": "gangster", "माफिया": "mafia", "क्रिमिनल": "criminal",
    "रॉबरी": "robbery", "चेज": "chase", "एस्केप": "escape", "सीक्रेट": "secret", "ट्रैप": "trap", "मैजिक": "magic",
    "एनर्जी": "energy", "चांस": "chance", "लक": "luck", "रिस्क": "risk", "रूट": "route",
    "मोमेंट": "moment", "सीन": "scene", "एक्शन": "action", "ड्रामा": "drama", "कॉमेडी": "comedy",
    "स्टोरी": "story", "एंडिंग": "ending", "पार्ट": "part", "एपिसोड": "episode", "सीजन": "season", "सीरीज": "series",
    "स्टार्ट": "start", "रेडी": "ready", "चेक": "check", "थैंक्स": "thanks", "प्लीज": "please", "वेलकम": "welcome",
    "हेलो": "hello", "बाय": "bye", "क्रेजी": "crazy", "इंसेन": "insane", "ऑसम": "awesome", "अमेजिंग": "amazing",
    "परफेक्ट": "perfect", "कूल": "cool", "नाइस": "nice", "सुपर": "super", "मेगा": "mega", "अल्ट्रा": "ultra",
    "फेक": "fake", "रियल": "real", "ओरिजिनल": "original", "क्लासिक": "classic", "नॉर्मल": "normal", "स्पेशल": "special",
    "डबल": "double", "ट्रिपल": "triple", "सिंगल": "single", "फाइनल": "final",
    "नेक्स्ट": "next", "लास्ट": "last", "फर्स्ट": "first", "सेकंड": "second", "थर्ड": "third",
    "टॉप": "top", "बेस्ट": "best", "वर्स्ट": "worst", "ईज़ी": "easy", "हार्ड": "hard", "फास्ट": "fast", "स्लो": "slow",
    "हाई": "high", "फुल": "full", "हाफ": "half", "एक्स्ट्रा": "extra", "फ्री": "free", "पेड": "paid",
    "प्रीमियम": "premium", "वीआईपी": "vip", "मिथिक": "mythic", "रेयर": "rare", "कॉमन": "common",
    "हिट": "hit", "पिन": "pin", "पेज": "page",
}

# English gaming & everyday loanwords whitelist (auto-synced with canonical loanword targets)
ENGLISH_LOANWORDS: Set[str] = set(_DEVANAGARI_LOANWORD_MAP.values())

# Hindi suffix stripping for loanwords
_HINDI_LOANWORD_SUFFIXES: List[Tuple[str, str, bool]] = [
    # (devanagari_suffix, hinglish_suffix, pluralize_stem)
    ("वालों", " walon", False),
    ("वाले", " wale", False),
    ("वाला", " wala", False),
    ("वाली", " wali", False),
    ("ों", "", True),
    ("ें", "", True),
]

# Common spoken Hindi chat-style dictionary (Devanagari -> natural Hinglish)
SPOKEN_HINDI_DICT: Dict[str, str] = {
    "रहा": "raha", "रही": "rahi", "रहे": "rahe",
    "हूँ": "hoon", "हूं": "hoon",
    "भाई": "bhai", "भैया": "bhaiya",
    "यार": "yaar",
    "नहीं": "nahi", "नही": "nahi",
    "मत": "mat",
    "अभी": "abhi",
    "यहाँ": "yahan", "यहां": "yahan",
    "वहाँ": "wahan", "वहां": "wahan",
    "कहाँ": "kahan", "कहां": "kahan",
    "जहाँ": "jahan", "जहां": "jahan",
    "मुझे": "mujhe", "तुझे": "tujhe", "उसे": "use", "इसे": "ise",
    "मुझसे": "mujhse", "तुझसे": "tujhse", "उससे": "usse", "इससे": "isse",
    "बुला": "bula", "बुलाया": "bulaya",
    "लिया": "liya", "दिया": "diya", "किया": "kiya",
    "भाग": "bhag", "भागो": "bhago", "भागा": "bhaga", "भागी": "bhagi",
    "जल्दी": "jaldi",
    "गधा": "gadha", "गधे": "gadhe",
    "पागल": "pagal",
    "देखो": "dekho", "देखा": "dekha", "देख": "dekh",
    "सुनो": "suno", "सुना": "suna", "सुन": "sun",
    "चलो": "chalo", "चला": "chala", "चली": "chali", "चल": "chal",
    "अरे": "arey", "ओए": "oye", "ओये": "oye",
    "आ": "aa", "आया": "aaya", "आयी": "aayi", "आई": "aayi", "आए": "aaye",
    "गया": "gaya", "गई": "gayi", "गयी": "gayi", "गए": "gaye",
    "पकड़": "pakad", "पकड़ो": "pakdo", "पकड़ा": "pakda",
    "रुक": "ruk", "रुको": "ruko", "रुका": "ruka",
    "आजा": "aaja", "आजाओ": "aajao",
    "मार": "maar", "मारो": "maaro", "मारा": "maara", "मर": "mar", "मरा": "mara",
    "डर": "darr", "लग": "lag", "लगा": "laga", "लगी": "lagi",
    "चाहती": "chahti", "चाहता": "chahta", "चाहते": "chahte",
    "भिड़": "bhid", "भिड़ना": "bhidna",
    "लड़की": "ladki", "लड़का": "ladka",
    "गाड़ी": "gaadi", "गाड़ियां": "gaadiyan",
    "दूसरी": "dusri", "दूसरा": "dusra", "दूसरे": "dusre",
    "एक": "ek", "दो": "do", "तीन": "teen", "चार": "chaar", "पाँच": "paanch", "पांच": "paanch",
    "अच्छा": "accha", "अरे": "arey", "सही": "sahi", "गलत": "galat",
    "बहुत": "bahut", "ज़्यादा": "zyada", "ज्यादा": "zyada",
    "छोड़": "chhod", "छोड़ो": "chhodo", "छोड़ा": "chhoda",
    "पता": "pata", "कर": "kar", "करो": "karo", "करना": "karna", "करने": "karne",
    "करेगा": "karega", "करेगी": "karegi", "मरेगा": "marega",
    "ले": "le", "दे": "de", "जा": "ja", "जाओ": "jao",
    "बच": "bach", "बचाओ": "bachao", "बचा": "bacha",
    "मेरा": "mera", "मेरी": "meri", "मेरे": "mere",
    "तेरा": "tera", "तेरी": "teri", "तेरे": "tere",
    "अपना": "apna", "अपनी": "apni", "अपने": "apne",
    "इसको": "isko", "उसको": "usko", "किसको": "kisko",
    "इसने": "isne", "उसने": "usne", "किसने": "kisne",
    "बहनचोद": "bhenchod", "भोसड़ीके": "bhosdike", "चूतिया": "chutiya",
    "साला": "saala", "हरामी": "harami", "गांडू": "gandu",
}

_DEVANAGARI_KEY_FOLD_TABLE = str.maketrans({
    "ऑ": "ओ",
    "ॉ": "ो",
    "ऍ": "ए",
    "ॅ": "े",
    "ँ": "ं",
})


def _normalize_devanagari_key(text: str) -> str:
    """
    Normalize Devanagari lookup keys:
      1. Split precomposed nukta codepoints via split_precomposed_nukta().
      2. Strip optional combining nukta (U+093C).
      3. Fold ऑ->ओ, ॉ->ो, ऍ->ए, ॅ->े, and ँ->ं.
    """
    if not text:
        return ""
    out = split_precomposed_nukta(text)
    out = out.replace("\u093c", "")
    return out.translate(_DEVANAGARI_KEY_FOLD_TABLE)


# Pre-normalize dictionary keys: loanwords via _normalize_devanagari_key, Hindi dicts via split_precomposed_nukta
_LOANWORD_LOOKUP: Dict[str, str] = {
    _normalize_devanagari_key(k): v for k, v in _DEVANAGARI_LOANWORD_MAP.items()
}
_KEEP_HINDI_LOOKUP: Dict[str, str] = {
    split_precomposed_nukta(k): v for k, v in KEEP_HINDI.items()
}
_SPOKEN_HINDI_LOOKUP: Dict[str, str] = {
    split_precomposed_nukta(k): v for k, v in SPOKEN_HINDI_DICT.items()
}

# 3-character Devanagari conjunct ligatures handled prior to single-consonant decomposition
_CONJUNCT_LIGATURES: Tuple[Tuple[str, str], ...] = (
    ("ज्ञ", "gy"),
    ("क्ष", "ksh"),
)

# Devanagari character tables for clean-room transliteration
_INDEP_VOWELS: Dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "i", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ॲ": "a", "ऍ": "e",
}

_MATRAS: Dict[str, str] = {
    "ा": "aa", "ि": "i", "ी": "i", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ॉ": "o", "ॅ": "e",
}

_CONSONANTS: Dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "ळ": "l", "ऩ": "n", "ऱ": "r",
}

_NUKTA_CONSONANTS: Dict[str, str] = {
    "क": "q", "ख": "kh", "ग": "gh", "ज": "z",
    "ड": "d", "ढ": "dh", "फ": "f", "य": "y",
}

_HALANT = "\u094d"
_NUKTA = "\u093c"
_ANUSVARA = "\u0902"
_CHANDRABINDU = "\u0901"
_VISARGA = "\u0903"

_LABIALS = {"प", "फ", "ब", "भ", "म"}


def _pluralize_english(word: str) -> str:
    if word.endswith("s") or word.endswith("x") or word.endswith("z") or word.endswith(("ch", "sh")):
        return word + "es"
    if len(word) >= 2 and word.endswith("y") and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith("e"):
        return word + "s"
    return word + "s"


def _transliterate_devanagari_core(word: str) -> str:
    """
    Clean-room Devanagari -> Romanized Hinglish converter with
    conjunct handling, nukta support, and right-to-left Hindi schwa deletion.
    """
    w = split_precomposed_nukta(word)

    # 1. Exact protected Hindi words
    if w in _KEEP_HINDI_LOOKUP:
        return _KEEP_HINDI_LOOKUP[w]

    # 2. Exact English loanword match (normalized across nukta & chandra variants)
    w_norm = _normalize_devanagari_key(w)
    if w_norm in _LOANWORD_LOOKUP:
        return _LOANWORD_LOOKUP[w_norm]

    # 3. Loanword + Hindi suffix stripping (-वाले, -वाला, -वाली, -वालों, -ों, -ें)
    for suf_dev, suf_rom, should_plural in _HINDI_LOANWORD_SUFFIXES:
        nsuf = _normalize_devanagari_key(suf_dev)
        if w_norm.endswith(nsuf) and len(w_norm) > len(nsuf):
            stem = w_norm[: -len(nsuf)]
            if stem in _LOANWORD_LOOKUP:
                eng = _LOANWORD_LOOKUP[stem]
                return _pluralize_english(eng) if should_plural else f"{eng}{suf_rom}"

    # 4. Common spoken Hindi dictionary
    if w in _SPOKEN_HINDI_LOOKUP:
        return _SPOKEN_HINDI_LOOKUP[w]

    # 5. Parse Devanagari characters into syllable units for R-to-L schwa deletion
    units: List[Dict[str, Any]] = []
    i = 0
    n = len(w)
    while i < n:
        ch = w[i]

        # Independent vowel
        if ch in _INDEP_VOWELS:
            coda = ""
            if i + 1 < n and w[i + 1] in (_ANUSVARA, _CHANDRABINDU, _VISARGA):
                coda = w[i + 1]
                i += 1
            units.append({
                "onset": "",
                "vowel": _INDEP_VOWELS[ch],
                "explicit_vowel": True,
                "is_conjunct": False,
                "coda": coda,
                "next_first_cons": "",
            })
            i += 1
            continue

        # Consonant (possibly part of halant conjunct)
        if ch in _CONSONANTS:
            onset_parts: List[str] = []
            is_conjunct = False
            while i < n and w[i] in _CONSONANTS:
                lig_matched = False
                for lig, lig_rom in _CONJUNCT_LIGATURES:
                    if w.startswith(lig, i):
                        rom_c = lig_rom
                        base_c = lig[-1]
                        is_conjunct = True
                        i += len(lig)
                        lig_matched = True
                        break
                if not lig_matched:
                    base_c = w[i]
                    i += 1
                    if i < n and w[i] == _NUKTA:
                        rom_c = _NUKTA_CONSONANTS.get(base_c, _CONSONANTS[base_c])
                        i += 1
                    else:
                        rom_c = _CONSONANTS[base_c]
                onset_parts.append(rom_c)

                if i < n and w[i] == _HALANT:
                    is_conjunct = True
                    i += 1
                    # If halant is at end of word, no vowel follows
                    if i >= n or w[i] not in _CONSONANTS:
                        units.append({
                            "onset": "".join(onset_parts),
                            "vowel": "",
                            "explicit_vowel": True,
                            "is_conjunct": True,
                            "coda": "",
                            "raw_cons": base_c,
                        })
                        onset_parts = []
                        break
                    # Otherwise continue looping to attach next consonant in conjunct
                    continue
                break

            if not onset_parts:
                continue

            onset_str = "".join(onset_parts)
            vowel = "a"
            explicit_vowel = False
            if i < n and w[i] in _MATRAS:
                vowel = _MATRAS[w[i]]
                explicit_vowel = True
                i += 1

            coda = ""
            if i < n and w[i] in (_ANUSVARA, _CHANDRABINDU, _VISARGA):
                coda = w[i]
                i += 1

            units.append({
                "onset": onset_str,
                "vowel": vowel,
                "explicit_vowel": explicit_vowel,
                "is_conjunct": is_conjunct or (len(onset_parts) > 1),
                "coda": coda,
                "raw_cons": w[i - 1] if i > 0 else "",
            })
            continue

        # Digit or unknown Devanagari symbol
        if "\u0966" <= ch <= "\u096f":
            units.append({
                "onset": str(ord(ch) - 0x0966),
                "vowel": "",
                "explicit_vowel": True,
                "is_conjunct": False,
                "coda": "",
            })
        elif ch not in (_HALANT, _NUKTA, _ANUSVARA, _CHANDRABINDU, _VISARGA):
            units.append({
                "onset": ch,
                "vowel": "",
                "explicit_vowel": True,
                "is_conjunct": False,
                "coda": "",
            })
        i += 1

    if not units:
        return w

    # Right-to-left Hindi schwa deletion
    num_u = len(units)

    # Rule A: Word-final schwa deletion (when num_u >= 2 and no explicit vowel and no coda)
    if num_u >= 2:
        last = units[-1]
        if not last["explicit_vowel"] and not last["coda"]:
            # Preserve final 'a' only on heavy conjuncts where consonant cluster would be unpronounceable
            if not last["is_conjunct"]:
                last["vowel"] = ""

    # Rule B: Medial schwa deletion scanning right-to-left
    for idx in range(num_u - 2, 0, -1):
        cur = units[idx]
        if cur["explicit_vowel"] or cur["coda"] or cur["is_conjunct"]:
            continue
        prev_u = units[idx - 1]
        next_u = units[idx + 1]
        prev_has_vowel = bool(prev_u["vowel"]) and not prev_u["coda"]
        next_has_vowel = bool(next_u["vowel"])
        if prev_has_vowel and next_has_vowel:
            cur["vowel"] = ""

    # Assemble Romanized string
    out_parts: List[str] = []
    for idx, u in enumerate(units):
        out_parts.append(u["onset"])
        out_parts.append(u["vowel"])
        coda = u["coda"]
        if coda == _ANUSVARA:
            # 'm' before labial consonant, else 'n'
            next_onset = units[idx + 1]["onset"] if idx + 1 < num_u else ""
            if next_onset.startswith(("p", "b", "m", "ph", "bh")):
                out_parts.append("m")
            else:
                out_parts.append("n")
        elif coda == _CHANDRABINDU:
            out_parts.append("n")
        elif coda == _VISARGA:
            out_parts.append("h")

    roman = "".join(out_parts)

    # Casual Hinglish trimming:
    # - aa$ -> a for len > 2 (e.g. rahaa -> raha, bhagaa -> bhaga)
    # - ee$ -> i (e.g. ladkee -> ladki)
    # - chch -> cch (e.g. bachcha -> baccha)
    if len(roman) > 2 and roman.endswith("aa"):
        roman = roman[:-1]
    if len(roman) > 2:
        roman = re.sub(r"ee$", "i", roman)
    roman = re.sub(r"chchh?", "cch", roman)

    return roman


def transliterate_token_to_hinglish(token: str) -> str:
    """
    Stages (a) + (b):
    - Script gate: pure Latin/English tokens are left completely untouched.
    - Devanagari segments have precomposed nuktas split, then run through the
      deterministic Hinglish transliterator.
    """
    if not token or not has_devanagari(token):
        return token

    def _replace_match(m: re.Match) -> str:
        return _transliterate_devanagari_core(m.group(0))

    return _DEVANAGARI_RUN_RE.sub(_replace_match, token)


# ---------------------------------------------------------------------------
# Stage (c): Glossary Application (Exact Timestamp Lock)
# ---------------------------------------------------------------------------

DEFAULT_HINGLISH_GLOSSARY: Dict[str, str] = {
    "vice city": "Vice City",
    "white city": "Vice City",
    "vercetti": "Vercetti",
    "leonida": "Leonida",
    "leonardo": "Leonida",
    "lucia": "Lucia",
    "jason": "Jason",
    "los santos": "Los Santos",
    "san andreas": "San Andreas",
    "gta": "GTA",
    "gta 6": "GTA 6",
    "gta vi": "GTA VI",
}


def apply_glossary(
    words: List[Dict[str, Any]],
    glossary_dict: Optional[Dict[str, str]] = None,
    include_defaults: bool = True,
) -> List[Dict[str, Any]]:
    """
    Stage (c): Replace misheard terms/phrases using glossary_dict while preserving
    exact start/end timestamps. Never shifts downstream word timestamps.
    """
    if not words:
        return words

    effective = dict(DEFAULT_HINGLISH_GLOSSARY) if include_defaults else {}
    if glossary_dict:
        effective.update(glossary_dict)

    clean_map = {
        k.strip().lower(): v.strip()
        for k, v in effective.items()
        if k and v and k.strip() and v.strip()
    }
    if not clean_map:
        return words

    phrase_entries = sorted(
        [(k, v) for k, v in clean_map.items() if " " in k],
        key=lambda x: len(x[0].split()),
        reverse=True,
    )
    single_entries = {k: v for k, v in clean_map.items() if " " not in k}

    out = [dict(w) for w in words]

    # 1. Multi-word phrase matches (keeps span start/end locked)
    i = 0
    while i < len(out):
        matched = False
        for phrase, repl in phrase_entries:
            p_tokens = phrase.split()
            k = len(p_tokens)
            if i + k <= len(out):
                win_tokens = [
                    re.sub(r"[^\w]", "", (out[i + j].get("word") or out[i + j].get("text") or "").strip().lower())
                    for j in range(k)
                ]
                if win_tokens == p_tokens:
                    span_start = float(out[i].get("start", 0.0))
                    span_end = float(out[i + k - 1].get("end", span_start + 0.3))
                    style = out[i].get("style", "normal")
                    repl_tokens = repl.split()
                    if len(repl_tokens) == k:
                        # 1-to-1 preservation of every slot's exact start/end!
                        for j, rt in enumerate(repl_tokens):
                            if "word" in out[i + j] or "text" not in out[i + j]:
                                out[i + j]["word"] = rt
                            if "text" in out[i + j]:
                                out[i + j]["text"] = rt
                    else:
                        n_repl = max(1, len(repl_tokens))
                        seg_dur = max(0.05, span_end - span_start) / n_repl
                        new_items = []
                        for j, rt in enumerate(repl_tokens):
                            s_t = span_start if j == 0 else round(span_start + j * seg_dur, 3)
                            e_t = span_end if j == n_repl - 1 else round(span_start + (j + 1) * seg_dur, 3)
                            new_items.append({
                                "word": rt,
                                "text": rt,
                                "start": s_t,
                                "end": e_t,
                                "style": style,
                            })
                        out[i : i + k] = new_items
                    i += len(repl_tokens)
                    matched = True
                    break
        if not matched:
            i += 1

    # 2. Single-word replacements (exact timestamps untouched)
    for w in out:
        raw_val = w.get("word") or w.get("text") or ""
        clean_key = re.sub(r"[^\w]", "", raw_val.strip().lower())
        if clean_key in single_entries:
            repl = single_entries[clean_key]
            m_lead = re.match(r"^([^\w]+)", raw_val)
            m_trail = re.search(r"([^\w]+)$", raw_val)
            lead = m_lead.group(1) if m_lead else ""
            trail = m_trail.group(1) if m_trail else ""
            final_val = f"{lead}{repl}{trail}"
            if "word" in w or "text" not in w:
                w["word"] = final_val
            if "text" in w:
                w["text"] = final_val

    return out


# ---------------------------------------------------------------------------
# Stage (d): Short-Clip AI Spelling Repair + 6 Mandatory Validators
# ---------------------------------------------------------------------------

# Hindi -> English semantic rewrite pairs to reject in validator #3
_SEMANTIC_REWRITE_PAIRS: Dict[str, Set[str]] = {
    "gaadi": {"vehicle", "car", "automobile"},
    "gadi": {"vehicle", "car", "automobile"},
    "bhai": {"brother", "bro", "dude"},
    "bhaiya": {"brother"},
    "ladki": {"girl", "woman", "lady"},
    "ladka": {"boy", "guy", "man"},
    "ghar": {"house", "home"},
    "paani": {"water"},
    "pani": {"water"},
    "paisa": {"money", "cash"},
    "paise": {"money", "cash"},
    "dost": {"friend", "buddy"},
    "kutta": {"dog"},
    "raat": {"night"},
    "din": {"day"},
    "kaam": {"work", "job"},
    "baat": {"talk", "matter", "thing"},
    "log": {"people", "folks"},
    "pagal": {"crazy", "mad", "insane"},
    "gadha": {"donkey", "idiot", "fool"},
    "dekho": {"look", "see", "watch"},
    "dekha": {"saw", "seen"},
    "suno": {"listen", "hear"},
    "chalo": {"go", "come", "walk", "lets"},
    "bhago": {"run", "flee", "escape"},
    "bhag": {"run", "flee"},
    "ruko": {"wait", "stop"},
    "ruk": {"wait", "stop"},
    "pakad": {"catch", "grab", "hold"},
    "pakdo": {"catch", "grab", "hold"},
    "mar": {"die", "hit", "kill", "beat"},
    "maar": {"hit", "kill", "beat", "strike"},
    "maaro": {"hit", "kill", "beat"},
    "darr": {"fear", "scared", "afraid"},
    "jaldi": {"fast", "quick", "quickly", "hurry"},
    "abhi": {"now"},
    "yahan": {"here"},
    "wahan": {"there"},
    "kahan": {"where"},
    "mujhe": {"me"},
    "tujhe": {"you"},
    "mera": {"my", "mine"},
    "tera": {"your", "yours"},
    "kya": {"what"},
    "nahi": {"no", "not"},
    "nahin": {"no", "not"},
    "mat": {"dont", "not"},
    "aur": {"and"},
    "lekin": {"but"},
    "toh": {"so", "then"},
    "kyunki": {"because"},
    "bas": {"stop", "only", "enough", "bus"},
    "in": {"them", "these"},
    "na": {"no", "not"},
    "par": {"but", "on"},
    "bula": {"call"},
    "liya": {"took", "taken"},
    "diya": {"gave", "given"},
    "aaya": {"came"},
    "gaya": {"went", "gone"},
    "gayi": {"went", "gone"},
    "chhod": {"leave", "drop"},
}

_NUMBER_WORDS: Dict[str, str] = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90", "hundred": "100", "thousand": "1000",
    "ek": "1", "do": "2", "teen": "3", "chaar": "4", "paanch": "5",
    "chhe": "6", "saat": "7", "aath": "8", "nau": "9", "das": "10",
}

# Known ASR corrupted Romanizations -> clean English/Hinglish equivalents
_KNOWN_PHONETIC_REPAIRS: Dict[str, str] = {
    "enapisi": "npc",
    "pulisa": "police",
    "jasana": "jason",
    "riyalistika": "realistic",
    "embulemsaj": "ambulances",
    "yaham": "yahan",
    "waham": "wahan",
    "mujhase": "mujhse",
    "tujhase": "tujhse",
    "dusari": "dusri",
    "laraki": "ladki",
}


def _strip_echoed_index_prefix(token: str, expected_idx: int) -> str:
    """
    Validator #5: Strip echoed index prefixes like '0: Ek' or '[3]: Kya'
    without deleting actual spoken numbers like '1.' or '25'.
    """
    if not token:
        return token
    s = token.strip()
    # Pattern 1: explicit bracketed index '[0] Ek' or '[0]: Ek'
    m_br = re.match(r"^\s*\[(\d+)\]\s*[:\-]?\s*(.+)$", s)
    if m_br and int(m_br.group(1)) == expected_idx:
        return m_br.group(2).strip()
    # Pattern 2: '<idx>: <word>' or '<idx> - <word>' (requires ':' or ' - ')
    m_colon = re.match(r"^\s*(\d+)\s*:\s*(.+)$", s)
    if m_colon and int(m_colon.group(1)) == expected_idx:
        return m_colon.group(2).strip()
    m_dash = re.match(r"^\s*(\d+)\s+-\s+(.+)$", s)
    if m_dash and int(m_dash.group(1)) == expected_idx:
        return m_dash.group(2).strip()
    return s


def _phonetic_skeleton(word: str) -> str:
    """Coarse consonant/phonetic skeleton for checking spelling vs semantic rewrite."""
    w = re.sub(r"[^a-z]", "", word.lower())
    w = w.replace("ph", "f").replace("sh", "s").replace("ch", "c").replace("ck", "k")
    w = w.replace("q", "k").replace("w", "v").replace("z", "s")
    # Drop vowels except leading vowel
    if not w:
        return ""
    return w[0] + re.sub(r"[aeiouyh]", "", w[1:])


def _is_semantic_rewrite(orig: str, cand: str) -> bool:
    """
    Validator #3: Detect when LLM replaced a Hindi word with an English translation
    instead of repairing spelling (e.g. 'gaadi' -> 'vehicle', 'bhai' -> 'brother').
    """
    o_clean = re.sub(r"[^\w]", "", orig.lower())
    c_clean = re.sub(r"[^\w]", "", cand.lower())
    if not o_clean or not c_clean or o_clean == c_clean:
        return False

    # Allow spoken number -> digit merges (e.g. 'twenty' -> '25' or 'five' -> '')
    if o_clean in _NUMBER_WORDS and (c_clean.isdigit() or c_clean == ""):
        return False

    # Allow known ASR phonetic repairs
    if _KNOWN_PHONETIC_REPAIRS.get(o_clean) == c_clean:
        return False

    # Protected Hindi words cannot be rewritten into English words
    if o_clean in KEEP_HINDI_ROMAN and c_clean != o_clean:
        if c_clean in _SEMANTIC_REWRITE_PAIRS.get(o_clean, set()) or c_clean not in KEEP_HINDI_ROMAN:
            # Allow minor Hinglish spelling variant like 'to' -> 'toh', 'na' -> 'naa'
            sim = difflib.SequenceMatcher(None, o_clean, c_clean).ratio()
            if sim < 0.70:
                return True

    # Explicit Hindi -> English semantic blocklist
    blocked = _SEMANTIC_REWRITE_PAIRS.get(o_clean)
    if blocked and c_clean in blocked:
        return True

    # If original is a known Hindi word, reject non-phonetic rewrites while still allowing
    # genuine ASR mishearing repairs (e.g. 'boss' -> 'maut' or unlisted English gaming terms).
    if o_clean in _SEMANTIC_REWRITE_PAIRS:
        skel_o = _phonetic_skeleton(o_clean)
        skel_c = _phonetic_skeleton(c_clean)
        char_sim = difflib.SequenceMatcher(None, o_clean, c_clean).ratio()
        skel_sim = difflib.SequenceMatcher(None, skel_o, skel_c).ratio() if (skel_o and skel_c) else 0.0
        if char_sim < 0.55 and skel_sim < 0.55:
            return True

    return False


def _undo_title_case_everything(
    repaired_tokens: List[str],
    orig_tokens: List[str],
) -> List[str]:
    """
    Validator #4: If the LLM capitalized every word in Title Case when the input
    was not Title Case, undo the blanket Title Case.
    """
    multi_alpha_rep = [t for t in repaired_tokens if re.search(r"[A-Za-z]{2,}", t)]
    if len(multi_alpha_rep) < 3:
        return repaired_tokens

    def _is_title_case(tok: str) -> bool:
        letters = re.sub(r"[^A-Za-z]", "", tok)
        return len(letters) >= 2 and letters[0].isupper() and letters[1:].islower()

    rep_title_ratio = sum(1 for t in multi_alpha_rep if _is_title_case(t)) / len(multi_alpha_rep)

    multi_alpha_orig = [t for t in orig_tokens if re.search(r"[A-Za-z]{2,}", t)]
    orig_title_ratio = (
        sum(1 for t in multi_alpha_orig if _is_title_case(t)) / len(multi_alpha_orig)
        if multi_alpha_orig
        else 0.0
    )

    if rep_title_ratio >= 0.80 and orig_title_ratio < 0.55:
        fixed: List[str] = []
        for idx, tok in enumerate(repaired_tokens):
            orig = orig_tokens[idx] if idx < len(orig_tokens) else ""
            if _is_title_case(tok):
                if orig.islower():
                    fixed.append(tok.lower())
                elif orig.isupper():
                    fixed.append(tok.upper())
                else:
                    # Preserve lowercase for typical mid-sentence words
                    fixed.append(tok.lower() if idx > 0 else tok)
            else:
                fixed.append(tok)
        return fixed
    return repaired_tokens


def _align_list_to_original(
    orig_tokens: List[str],
    llm_tokens: List[str],
) -> Optional[List[str]]:
    """
    Validator #6: Re-align an LLM word list back to original word slots if the LLM
    skipped a word. Returns None on severe length mismatch (< 50% or > 150%).
    """
    n_orig = len(orig_tokens)
    n_llm = len(llm_tokens)
    if n_orig == 0:
        return []
    if n_llm == 0 or n_llm < max(1, int(n_orig * 0.50)) or n_llm > int(n_orig * 1.50) + 2:
        return None

    if n_orig == n_llm:
        return list(llm_tokens)

    # Align lowercase normalized forms via SequenceMatcher
    o_norm = [re.sub(r"[^\w]", "", t.lower()) for t in orig_tokens]
    l_norm = [re.sub(r"[^\w]", "", t.lower()) for t in llm_tokens]

    sm = difflib.SequenceMatcher(None, o_norm, l_norm, autojunk=False)
    aligned = list(orig_tokens)

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                aligned[i1 + k] = llm_tokens[j1 + k]
        elif tag == "replace":
            o_len = i2 - i1
            l_len = j2 - j1
            if o_len == l_len:
                for k in range(o_len):
                    aligned[i1 + k] = llm_tokens[j1 + k]
            elif o_len > l_len and l_len == 1 and all(o in _NUMBER_WORDS for o in o_norm[i1:i2]):
                # Merged spoken number (e.g. 'twenty', 'five' -> '25', '')
                aligned[i1] = llm_tokens[j1]
                for k in range(1, o_len):
                    aligned[i1 + k] = ""
            else:
                # Pair best matching prefix and keep original for skipped slots
                common = min(o_len, l_len)
                for k in range(common):
                    sim = difflib.SequenceMatcher(None, o_norm[i1 + k], l_norm[j1 + k]).ratio()
                    if sim >= 0.45 or (o_norm[i1 + k] in _KNOWN_PHONETIC_REPAIRS):
                        aligned[i1 + k] = llm_tokens[j1 + k]
        elif tag == "delete":
            # LLM skipped word(s) in orig[i1:i2]: retain original words!
            pass
        elif tag == "insert":
            # Extra hallucinated words by LLM: ignore so downstream timings never shift!
            pass

    return aligned


def validate_and_apply_ai_repair(
    base_words: List[Dict[str, Any]],
    llm_response: Any,
) -> List[Dict[str, Any]]:
    """
    Apply LLM spelling repair response onto base_words (from Stages a-c) while
    enforcing all 6 mandatory defensive validators:
      1. Exact 1-to-1 start/end timestamp lock (number merges like 'twenty five' -> '25' + '' do not shift downstream).
      2. Reject Devanagari characters in LLM output (keep original word).
      3. Reject semantic English rewrites of Hindi words (e.g. 'gaadi' -> 'vehicle').
      4. Undo blanket Title Case if model capitalizes everything.
      5. Strip echoed index prefixes ('0: Ek' -> 'Ek') without deleting actual spoken numbers ('1.').
      6. Re-align if the model skips a word; fall back cleanly to base_words on bad format or severe length mismatch.
    """
    if not base_words:
        return []

    orig_tokens = [(w.get("word") or w.get("text") or "").strip() for w in base_words]
    n = len(base_words)

    candidate_tokens: Optional[List[str]] = None

    if isinstance(llm_response, dict):
        # Support {"fixes": {"0": "..."}}, {"words": [...]}, or direct {"0": "..."}
        if isinstance(llm_response.get("words"), list):
            raw_list = [str(x) for x in llm_response["words"]]
            candidate_tokens = _align_list_to_original(orig_tokens, raw_list)
        else:
            fixes = llm_response.get("fixes") if isinstance(llm_response.get("fixes"), dict) else llm_response
            if isinstance(fixes, dict):
                candidate_tokens = list(orig_tokens)
                for k_raw, v_raw in fixes.items():
                    k_str = str(k_raw).strip()
                    if k_str.isdigit():
                        idx = int(k_str)
                        if 0 <= idx < n and isinstance(v_raw, (str, int, float)):
                            candidate_tokens[idx] = str(v_raw)
    elif isinstance(llm_response, list):
        raw_list = [str(x) for x in llm_response]
        candidate_tokens = _align_list_to_original(orig_tokens, raw_list)

    if candidate_tokens is None or len(candidate_tokens) != n:
        return [dict(w) for w in base_words]

    # Validator #5 (echoed index prefix strip) & Validator #2 (Devanagari reject) & Validator #3 (semantic rewrite reject)
    validated_tokens: List[str] = []
    for idx in range(n):
        orig = orig_tokens[idx]
        cand = str(candidate_tokens[idx]).strip()

        # Validator #5: Strip echoed index prefix without touching spoken numbers like "1."
        cand = _strip_echoed_index_prefix(cand, idx)

        # Validator #2: Reject Devanagari in LLM output
        if has_devanagari(cand):
            cand = orig

        # Validator #3: Reject semantic English rewrites of Hindi words
        if cand != orig and _is_semantic_rewrite(orig, cand):
            cand = orig

        validated_tokens.append(cand)

    # Validator #4: Undo blanket Title Case Everything
    validated_tokens = _undo_title_case_everything(validated_tokens, orig_tokens)

    # Validator #1: Build output locking exact original start/end timestamps
    # Allow merged spoken numbers (e.g. 'twenty'->'25', 'five'->'') without shifting downstream
    result: List[Dict[str, Any]] = []
    for idx, orig_item in enumerate(base_words):
        tok = validated_tokens[idx]
        if tok == "":
            # If this empty token was a merged second half of a spoken number, extend previous word's end
            if result and orig_tokens[idx].lower().strip(".,!?") in _NUMBER_WORDS:
                result[-1]["end"] = max(
                    float(result[-1]["end"]),
                    float(orig_item.get("end", result[-1]["end"])),
                )
                continue
            # Otherwise keep original token so we don't drop spoken dialogue
            tok = orig_tokens[idx]

        new_item = dict(orig_item)
        new_item["start"] = float(orig_item.get("start", 0.0))
        new_item["end"] = float(orig_item.get("end", new_item["start"] + 0.25))
        if "word" in new_item or "text" not in new_item:
            new_item["word"] = tok
        if "text" in new_item:
            new_item["text"] = tok
        result.append(new_item)

    return result


_AI_REPAIR_CHUNK_SIZE = 70


def ai_repair_clip_captions(
    clip_words: List[Dict[str, Any]],
    game_hint: str = "",
    llm_fn: Optional[Callable[[str, str], Any]] = None,
    no_ai: bool = False,
    route: str = "hinglish",
) -> List[Dict[str, Any]]:
    """
    Stage (d): Run chunked short-clip AI spelling repair (60-80 words per chunk)
    via llm_router (temperature=0.0), guarded by defensive validators.
    Uses English prompt when route='english', Hinglish prompt otherwise.
    Falls back cleanly per chunk on timeout, bad JSON, or severe length mismatch.
    """
    if not clip_words:
        return []

    eff_route = (route or "hinglish").strip().lower()

    # Deterministic cleanup of known ASR phonetic corruptions even when AI is off
    pre_cleaned: List[Dict[str, Any]] = []
    for w in clip_words:
        item = dict(w)
        raw_tok = (item.get("word") or item.get("text") or "").strip()
        clean_low = re.sub(r"[^\w]", "", raw_tok.lower())
        if eff_route == "hinglish" and clean_low in _KNOWN_PHONETIC_REPAIRS:
            repl = _KNOWN_PHONETIC_REPAIRS[clean_low]
            m_lead = re.match(r"^([^\w]+)", raw_tok)
            m_trail = re.search(r"([^\w]+)$", raw_tok)
            repaired = f"{m_lead.group(1) if m_lead else ''}{repl}{m_trail.group(1) if m_trail else ''}"
            if "word" in item or "text" not in item:
                item["word"] = repaired
            if "text" in item:
                item["text"] = repaired
        pre_cleaned.append(item)

    if no_ai or eff_route == "native":
        return pre_cleaned

    if eff_route == "english":
        system_prompt = (
            "You are an English gaming caption spelling fixer. "
            "Fix ONLY obvious ASR transcription typos, contractions, and English gaming term misspellings "
            "(e.g. 'white city'->'Vice City', 'enapisi'->'NPC', 'lacy'->'Lacy'). "
            "STRICT RULES:\n"
            "1. Keep captions 100% natural spoken English — NEVER paraphrase, rewrite, or add extra words.\n"
            "2. Do NOT capitalize every word in Title Case.\n"
            "3. Return strict JSON: {\"fixes\": {\"<idx>\": \"<corrected_word>\"}} containing ONLY indices needing spelling repair.\n"
            "4. If merging a spoken two-word number like 'twenty' 'five', map first idx to '25' and second idx to ''."
        )
    else:
        system_prompt = (
            "You are a Hinglish gaming caption spelling fixer. "
            "Fix ONLY obvious ASR phonetic typos and English gaming loanword misspellings "
            "(e.g. 'enapisi'->'npc', 'pulisa'->'police', 'jasana'->'jason', 'riyalistika'->'realistic', 'embulemsaj'->'ambulances'). "
            "STRICT RULES:\n"
            "1. NEVER translate Hindi words to English (keep 'gaadi', 'bhai', 'kya', 'nahi', 'bas', 'in', 'na', 'par' in Hinglish).\n"
            "2. NEVER output Devanagari script; use Latin alphabet only.\n"
            "3. Do NOT capitalize every word in Title Case.\n"
            "4. Return strict JSON: {\"fixes\": {\"<idx>\": \"<corrected_word>\"}} containing ONLY indices that need spelling repair.\n"
            "5. If merging a spoken two-word number like 'twenty' 'five', map first idx to '25' and second idx to ''."
        )
    hint_block = f"Game Context: {game_hint}\n" if game_hint else ""

    repaired_all: List[Dict[str, Any]] = []
    for offset in range(0, len(pre_cleaned), _AI_REPAIR_CHUNK_SIZE):
        chunk = pre_cleaned[offset : offset + _AI_REPAIR_CHUNK_SIZE]
        indexed_lines = [
            f"{i}: {(w.get('word') or w.get('text') or '').strip()}"
            for i, w in enumerate(chunk)
        ]
        user_prompt = (
            f"{hint_block}"
            f"Indexed clip words ({len(chunk)} tokens):\n"
            + "\n".join(indexed_lines)
            + "\n\nReturn JSON {\"fixes\": {...}}:"
        )
        try:
            if llm_fn is not None:
                resp = llm_fn(user_prompt, system_prompt)
            else:
                from workflow.core.llm_router import complete_json
                resp = complete_json(
                    user_prompt,
                    system_prompt=system_prompt,
                    task="fast_json",
                    temperature=0.0,
                )
            repaired_chunk = validate_and_apply_ai_repair(chunk, resp)
            repaired_all.extend(repaired_chunk)
        except Exception as exc:
            print(f"[hinglish_captions:ai_repair] Chunk fallback to deterministic stages (a)-(c) ({exc}).")
            repaired_all.extend(chunk)

    return repaired_all


# ---------------------------------------------------------------------------
# Stage (e): Hard Sanitizer, Dead-Air Trim & Sentence-End Snapping
# ---------------------------------------------------------------------------

_BRACKET_TAG_RE = re.compile(r"\[(?:music|applause|laughter|cheering|noise|silence|inaudible|screaming|__+|\s*_+[^\]]*|[^\]]*music[^\]]*)\]", re.IGNORECASE)
_PIPE_RE = re.compile(r"\|+")
_SPEAKER_CHEVRON_RE = re.compile(r"(?:>>+|<<+)")
_NON_HINGLISH_CHAR_RE = re.compile(r"[^\u0020-\u007E\u0900-\u097F]")
_MULTI_SPACE_RE = re.compile(r"\s+")

ENGLISH_HANGING_CONNECTORS: Set[str] = {
    "and", "but", "so", "because", "or",
}

HANGING_CONNECTORS: Set[str] = {
    "aur", "matlab", "toh", "lekin", "ki",
    "and", "but", "so", "because", "kyunki", "agar", "ya", "or", "phir", "magar",
}


def _fold_latin_diacritics(text: str) -> str:
    """
    Fold accented Latin letters via NFKD ('Pokémon' -> 'Pokemon', 'café' -> 'cafe')
    while keeping Devanagari characters and vowel signs untouched.
    """
    if not text:
        return text
    parts: List[str] = []
    pos = 0
    for m in _DEVANAGARI_RUN_RE.finditer(text):
        if m.start() > pos:
            nfkd = unicodedata.normalize("NFKD", text[pos : m.start()])
            parts.append("".join(ch for ch in nfkd if not unicodedata.combining(ch)))
        parts.append(m.group(0))
        pos = m.end()
    if pos < len(text):
        nfkd = unicodedata.normalize("NFKD", text[pos:])
        parts.append("".join(ch for ch in nfkd if not unicodedata.combining(ch)))
    return "".join(parts)


def sanitize_caption_text(text: str, route: str = "hinglish") -> str:
    """
    Stage (e) text sanitizer: strip all '|' pipes, '[Music]', '[Applause]',
    YouTube speaker chevrons ('>>'), fold accented Latin letters via NFKD
    (preserving Devanagari when present), drop stray non-Latin/non-Devanagari artifacts
    (unless route='native'), and collapse extra spaces cleanly before writing .manifest.json.
    """
    if not text:
        return ""
    cleaned = _PIPE_RE.sub("", text)
    cleaned = _SPEAKER_CHEVRON_RE.sub("", cleaned)
    cleaned = _BRACKET_TAG_RE.sub("", cleaned)
    if (route or "hinglish").strip().lower() != "native":
        cleaned = _fold_latin_diacritics(cleaned)
        cleaned = _NON_HINGLISH_CHAR_RE.sub("", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def collapse_repeats(
    words: List[Dict[str, Any]],
    limit: int = 3,
) -> List[Dict[str, Any]]:
    """
    Cap consecutive identical caption tokens at `limit` (default 3) so Whisper
    hallucination loops ('chal chal chal chal chal...') are trimmed while preserving
    natural Hindi emphasis ('bhaag bhaag bhaag').
    """
    if not words:
        return []
    eff_limit = max(1, int(limit))
    out: List[Dict[str, Any]] = []
    prev_key = ""
    run_len = 0
    for w in words:
        tok = str(w.get("word") if w.get("word") is not None else w.get("text") or "").strip()
        key = re.sub(r"[^\w]", "", tok.lower(), flags=re.UNICODE) or tok.lower()
        if key and key == prev_key:
            run_len += 1
        else:
            prev_key = key
            run_len = 1
        if run_len <= eff_limit:
            out.append(dict(w))
    return out


def sanitize_caption_words(words: List[Dict[str, Any]], route: str = "hinglish") -> List[Dict[str, Any]]:
    """Apply hard sanitizer across a word list, dropping empty tokens cleanly."""
    out: List[Dict[str, Any]] = []
    for w in words:
        raw = w.get("word") if "word" in w else w.get("text", "")
        cleaned = sanitize_caption_text(str(raw or ""), route=route)
        if not cleaned:
            continue
        item = dict(w)
        if "word" in item or "text" not in item:
            item["word"] = cleaned
        if "text" in item:
            item["text"] = cleaned
        out.append(item)
    return out


def trim_leading_dead_air(
    words: List[Dict[str, Any]],
    max_leading_dead_air: float = 2.5,
    lead_buffer_sec: float = 0.25,
) -> Tuple[List[Dict[str, Any]], float]:
    """
    If the first spoken word starts after > max_leading_dead_air seconds (2.5s),
    compute trim_offset_sec and shift word timestamps down so speech begins promptly.
    Returns (adjusted_words, trim_offset_sec).
    """
    if not words:
        return [], 0.0
    sorted_words = sorted(words, key=lambda x: float(x.get("start", 0.0)))
    first_start = float(sorted_words[0].get("start", 0.0))
    if first_start <= max_leading_dead_air:
        return [dict(w) for w in sorted_words], 0.0

    trim_offset = round(max(0.0, first_start - lead_buffer_sec), 3)
    shifted: List[Dict[str, Any]] = []
    for w in sorted_words:
        item = dict(w)
        s = max(0.0, round(float(w.get("start", 0.0)) - trim_offset, 3))
        e = max(s + 0.05, round(float(w.get("end", s + 0.25)) - trim_offset, 3))
        item["start"] = s
        item["end"] = e
        shifted.append(item)
    return shifted, trim_offset


def _is_connector_word(tok: str, route: str = "hinglish") -> bool:
    clean = re.sub(r"[^\w]", "", tok.lower())
    if (route or "hinglish").strip().lower() == "english":
        return clean in ENGLISH_HANGING_CONNECTORS
    return clean in HANGING_CONNECTORS


def _ends_sentence(tok: str) -> bool:
    return bool(re.search(r"[.!?]$", tok.strip()))


def snap_clean_end(
    words: List[Dict[str, Any]],
    target_end_sec: float,
    max_extend: float = 8.0,
    route: str = "hinglish",
) -> float:
    """
    Snap clip end-time to a complete sentence boundary so clips never end mid-thought
    or on hanging connectors ('aur', 'matlab', 'toh', 'lekin', 'ki', 'and', 'but', 'so', etc.).

    Searches forward up to target_end_sec + max_extend for a sentence ending or clean pause
    after a non-connector word; if none exists forward, steps backward to the nearest
    clean non-connector boundary.
    """
    if not words:
        return float(target_end_sec)

    sorted_words = sorted(words, key=lambda x: float(x.get("start", 0.0)))
    max_end = float(target_end_sec) + float(max_extend)

    # Locate index of last word whose start <= target_end_sec
    last_idx = -1
    for i, w in enumerate(sorted_words):
        if float(w.get("start", 0.0)) <= target_end_sec:
            last_idx = i
        else:
            break

    if last_idx < 0:
        return float(target_end_sec)

    cur_tok = (sorted_words[last_idx].get("word") or sorted_words[last_idx].get("text") or "").strip()
    cur_end = float(sorted_words[last_idx].get("end", target_end_sec))

    # Check if already at a clean sentence boundary or clean non-connector pause
    next_gap = (
        float(sorted_words[last_idx + 1].get("start", cur_end)) - cur_end
        if last_idx + 1 < len(sorted_words)
        else 1.0
    )
    if not _is_connector_word(cur_tok, route=route) and (_ends_sentence(cur_tok) or next_gap >= 0.45):
        return round(max(float(target_end_sec), min(max_end, cur_end + 0.15)), 3)

    # 1. Search forward within [last_idx, max_end] for sentence terminator or clean pause
    for j in range(last_idx, len(sorted_words)):
        w = sorted_words[j]
        w_end = float(w.get("end", 0.0))
        if w_end > max_end:
            break
        tok = (w.get("word") or w.get("text") or "").strip()
        if _is_connector_word(tok, route=route):
            continue
        gap_after = (
            float(sorted_words[j + 1].get("start", w_end)) - w_end
            if j + 1 < len(sorted_words)
            else 1.0
        )
        if _ends_sentence(tok) or gap_after >= 0.40:
            return round(min(max_end, w_end + 0.15), 3)

    # 2. If forward search hit max_extend without a sentence end, check last non-connector inside max_end
    for j in range(len(sorted_words) - 1, last_idx, -1):
        w = sorted_words[j]
        w_end = float(w.get("end", 0.0))
        if w_end <= max_end:
            tok = (w.get("word") or w.get("text") or "").strip()
            if not _is_connector_word(tok, route=route):
                return round(min(max_end, w_end + 0.15), 3)

    # 3. Step backward from last_idx so we NEVER cut on a hanging connector
    for j in range(last_idx, -1, -1):
        w = sorted_words[j]
        tok = (w.get("word") or w.get("text") or "").strip()
        if not _is_connector_word(tok, route=route):
            w_end = float(w.get("end", target_end_sec))
            return round(w_end + 0.15, 3)

    return float(target_end_sec)


# ---------------------------------------------------------------------------
# Unified Route-Aware Caption Entry Point
# ---------------------------------------------------------------------------

def process_hinglish_captions(
    words: List[Dict[str, Any]],
    glossary_dict: Optional[Dict[str, str]] = None,
    game_hint: str = "",
    use_ai_repair: bool = False,
    llm_fn: Optional[Callable[[str, str], Any]] = None,
    uppercase: bool = False,
    route: str = "hinglish",
    skip_translit: bool = False,
) -> List[Dict[str, Any]]:
    """
    Execute the complete route-aware caption pipeline on [{word, start, end}]:
      - route='hinglish': Stages (a) Devanagari gate -> (b) transliteration (skipped when skip_translit=True)
        -> (c) glossary -> (d) Hinglish AI repair -> (e) sanitizer.
      - route='english': skip (a)-(b) Devanagari/Hindi rules -> English glossary -> English AI repair -> sanitizer.
      - route='native': skip (a)-(b) & Hindi defaults -> custom glossary -> Unicode-preserving sanitizer.
    """
    if not words:
        return []

    eff_route = (route or "hinglish").strip().lower()
    if eff_route == "auto":
        eff_route = "hinglish"

    # Stages (a) + (b): run on every token for standard Hinglish, or strictly on
    # stray Devanagari tokens when direct-Hinglish CT2 mode sets skip_translit=True.
    if eff_route == "hinglish":
        stage_ab: List[Dict[str, Any]] = []
        for w in words:
            item = copy.deepcopy(w)
            raw = str(item.get("word") or item.get("text") or "").strip()
            if not skip_translit or has_devanagari(raw):
                conv = transliterate_token_to_hinglish(raw)
                if "word" in item or "text" not in item:
                    item["word"] = conv
                if "text" in item:
                    item["text"] = conv
            stage_ab.append(item)
    else:
        stage_ab = [copy.deepcopy(w) for w in words]

    stage_ab = collapse_repeats(stage_ab, limit=3)

    # Stage (c): English/Hinglish glossary vs native user-only glossary
    if eff_route == "english":
        eng_glossary = {
            k: v
            for k, v in (glossary_dict or {}).items()
            if k and v and not has_devanagari(k) and not has_devanagari(v)
        }
        stage_c = apply_glossary(stage_ab, eng_glossary, include_defaults=True)
    elif eff_route == "native":
        stage_c = apply_glossary(stage_ab, glossary_dict, include_defaults=False) if glossary_dict else stage_ab
    else:
        stage_c = apply_glossary(stage_ab, glossary_dict, include_defaults=True)

    # Stage (d): Route-aware short-clip AI spelling repair
    if use_ai_repair:
        stage_d = ai_repair_clip_captions(
            stage_c,
            game_hint=game_hint,
            llm_fn=llm_fn,
            no_ai=False,
            route=eff_route,
        )
    else:
        stage_d = stage_c

    # Stage (e): Hard sanitizer + post-sanitize consecutive repeat collapse
    stage_e = collapse_repeats(sanitize_caption_words(stage_d, route=eff_route), limit=3)

    if uppercase:
        for item in stage_e:
            if "word" in item:
                item["word"] = item["word"].upper()
            if "text" in item:
                item["text"] = item["text"].upper()

    return stage_e


# ---------------------------------------------------------------------------
# Permanent User Glossary Store (profiles/glossary.json)
# ---------------------------------------------------------------------------

DEFAULT_GLOSSARY_PATH = os.path.join(_REPO_ROOT, "profiles", "glossary.json")


def load_permanent_glossary(path: Optional[str] = None) -> Dict[str, str]:
    """Load permanent custom Hinglish glossary corrections from profiles/glossary.json."""
    target = path or DEFAULT_GLOSSARY_PATH
    if not os.path.isfile(target):
        return {}
    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw_map = data.get("glossary", data) if isinstance(data, dict) else {}
        if not isinstance(raw_map, dict):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in raw_map.items()
            if str(k).strip() and str(v).strip()
        }
    except Exception:
        return {}


def add_permanent_glossary_entry(
    wrong: str,
    right: str,
    path: Optional[str] = None,
) -> Dict[str, str]:
    """Append or update a `{wrong: right}` entry cleanly in profiles/glossary.json."""
    w_clean = str(wrong or "").strip()
    r_clean = str(right or "").strip()
    if not w_clean or not r_clean:
        raise ValueError("Both 'wrong' and 'right' non-empty strings are required.")

    target = path or DEFAULT_GLOSSARY_PATH
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    current = load_permanent_glossary(target)
    current[w_clean.lower()] = r_clean

    tmp_path = f"{target}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"glossary": current}, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, target)
    return current


def format_srt_timestamp(seconds: float) -> str:
    """Format fractional seconds into standard SubRip timestamp `HH:MM:SS,mmm`."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    sec = total_s % 60
    minute = (total_s // 60) % 60
    hour = total_s // 3600
    return f"{hour:02d}:{minute:02d}:{sec:02d},{ms:03d}"


def export_srt(
    words: List[Dict[str, Any]],
    output_path: str,
    max_words_per_cue: int = 5,
    max_cue_duration: float = 2.8,
    max_gap_sec: float = 0.65,
) -> str:
    """
    Export timed caption words (`word` or `text`, `start`, `end`) to an editable UTF-8 `.srt` file
    for Adobe Premiere Pro / After Effects / Resolve. Returns `output_path`.
    """
    normalized: List[Dict[str, Any]] = []
    for item in words or []:
        if not isinstance(item, dict):
            continue
        raw_txt = item.get("word") if item.get("word") is not None else item.get("text")
        txt = re.sub(r"\s+", " ", str(raw_txt or "").replace("|", " ")).strip()
        if not txt:
            continue
        try:
            start = max(0.0, float(item.get("start", 0.0)))
            end = float(item.get("end", start + 0.25))
        except Exception as exc:
            logger.debug("Skipping caption token with invalid timestamps (%r): %s", item, exc)
            continue
        if end <= start:
            end = start + 0.08
        normalized.append({"text": txt, "start": start, "end": end})

    cues: List[Dict[str, Any]] = []
    cur_tokens: List[str] = []
    cur_start = 0.0
    cur_end = 0.0
    prev_cue_end = 0.0

    def _flush() -> None:
        nonlocal cur_tokens, cur_start, cur_end, prev_cue_end
        if not cur_tokens:
            return
        s_val = max(prev_cue_end, cur_start)
        e_val = max(s_val + 0.08, cur_end)
        cues.append({"start": s_val, "end": e_val, "text": " ".join(cur_tokens)})
        prev_cue_end = e_val
        cur_tokens = []

    for tok in normalized:
        if not cur_tokens:
            cur_tokens = [tok["text"]]
            cur_start = tok["start"]
            cur_end = tok["end"]
        else:
            gap = tok["start"] - cur_end
            span = tok["end"] - cur_start
            ends_sentence = cur_tokens[-1].endswith((".", "!", "?", "..."))
            if (
                len(cur_tokens) >= max(1, int(max_words_per_cue))
                or gap > max_gap_sec
                or span > max_cue_duration
                or ends_sentence
            ):
                _flush()
                cur_tokens = [tok["text"]]
                cur_start = tok["start"]
                cur_end = tok["end"]
            else:
                cur_tokens.append(tok["text"])
                cur_end = max(cur_end, tok["end"])
    _flush()

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    blocks: List[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n"
            f"{format_srt_timestamp(cue['start'])} --> {format_srt_timestamp(cue['end'])}\n"
            f"{cue['text']}\n"
        )
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(blocks))
    return output_path
