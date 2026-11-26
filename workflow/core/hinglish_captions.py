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
import hashlib
import json
import os
import re
import sys
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


# ---------------------------------------------------------------------------
# Cache-First Transcript & Whisper Cache Verification
# ---------------------------------------------------------------------------

_DEFAULT_TMP_ROOT = os.path.join(_REPO_ROOT, "output", "tmp")

# CTranslate2 / faster-whisper required files
_WHISPER_REQUIRED_FILES = ("config.json", "model.bin")
_WHISPER_TOKENIZER_CANDIDATES = ("tokenizer.json", "vocabulary.json", "vocabulary.txt")


def _get_hf_hub_cache_dirs() -> List[str]:
    dirs: List[str] = []
    for var in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        val = os.getenv(var)
        if val and val not in dirs:
            dirs.append(val)
    hf_home = os.getenv("HF_HOME")
    if hf_home:
        hub = os.path.join(hf_home, "hub")
        if hub not in dirs:
            dirs.append(hub)
    default_hub = os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")
    if default_hub not in dirs:
        dirs.append(default_hub)
    return dirs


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


def verify_whisper_model_cache(
    model_size: str = "base",
    cache_dir: Optional[str] = None,
) -> Tuple[bool, Optional[str], str]:
    """
    Verify all required faster-whisper model files exist and are non-truncated
    in the HuggingFace cache directory before instantiating WhisperModel.

    Returns (is_valid, snapshot_path_or_none, reason).
    """
    if os.path.isdir(model_size):
        ok = _check_snapshot_dir(model_size)
        return (
            ok,
            model_size if ok else None,
            "Verified local model directory." if ok else f"Incomplete model files in {model_size}.",
        )

    hub_dirs = [cache_dir] if cache_dir else _get_hf_hub_cache_dirs()
    repo_folder = f"models--Systran--faster-whisper-{model_size}"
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
            except Exception:
                pass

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
    Whisper model, stepping down cleanly rather than hanging on half-downloaded models.
    Raises FileNotFoundError if no complete cached model exists.
    """
    fallback_order = [preferred_size, "small", "base", "tiny"]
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


def load_cached_transcript(
    video_id_or_source: str,
    tmp_root: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Load cached word-level transcript if present and non-empty."""
    path = get_transcript_cache_path(video_id_or_source, tmp_root=tmp_root)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        words = payload.get("words") if isinstance(payload, dict) else payload
        if isinstance(words, list) and len(words) > 0:
            return words
    except Exception:
        return None
    return None


def save_cached_transcript(
    video_id_or_source: str,
    words: List[Dict[str, Any]],
    tmp_root: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> str:
    """Persist raw word-level transcript.json inside output/tmp/<video_id>/."""
    path = get_transcript_cache_path(video_id_or_source, tmp_root=tmp_root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = {
        "video_id": derive_video_id(video_id_or_source)
        if not re.fullmatch(r"[A-Za-z0-9_\-]{3,64}", str(video_id_or_source))
        else str(video_id_or_source),
        "word_count": len(words),
        "meta": meta or {},
        "words": words,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    return path


def _is_cuda_whisper_ready() -> bool:
    """Return True only when CUDA runtime & cublas64_12.dll are actually loadable."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception:
        return False

    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.WinDLL("cublas64_12.dll")
        except Exception:
            return False
    return True


def transcribe_with_cache(
    audio_or_video_path: str,
    video_id: Optional[str] = None,
    preferred_model: str = "base",
    tmp_root: Optional[str] = None,
    language: Optional[str] = None,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """
    Cache-first transcription:
    1. Return output/tmp/<video_id>/transcript.json immediately if cached.
    2. Otherwise verify Whisper cache integrity (no silent partial-download hangs),
       load local faster-whisper snapshot with local_files_only=True, transcribe,
       and persist transcript.json.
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

    model_name, snap_path = resolve_cached_whisper_model(preferred_model)

    from faster_whisper import WhisperModel
    from workflow.media_utils import load_audio_pcm, register_nvidia_dlls

    register_nvidia_dlls()
    audio_pcm = load_audio_pcm(audio_or_video_path, speech_filter=True)
    transcribe_kwargs: Dict[str, Any] = {
        "word_timestamps": True,
        "vad_filter": True,
        "condition_on_previous_text": False,
    }
    if language and language.lower() in ("hi", "en"):
        transcribe_kwargs["language"] = language.lower()
        if language.lower() == "hi":
            transcribe_kwargs["initial_prompt"] = "नमस्ते भाई, पुलिस आ गई! GTA 6 gameplay, ruko chalo."

    def _run_whisper_pass(device: str, compute_type: str):
        model = WhisperModel(
            snap_path,
            device=device,
            compute_type=compute_type,
            local_files_only=True,
        )
        try:
            segs, inf = model.transcribe(audio_pcm, **transcribe_kwargs)
            return list(segs), inf
        except Exception as vad_err:
            if transcribe_kwargs.get("vad_filter"):
                fallback_kw = dict(transcribe_kwargs)
                fallback_kw["vad_filter"] = False
                segs, inf = model.transcribe(audio_pcm, **fallback_kw)
                return list(segs), inf
            raise vad_err

    if _is_cuda_whisper_ready():
        try:
            segments_list, info = _run_whisper_pass("cuda", "float16")
        except Exception as exc:
            print(f"[hinglish_captions] CUDA Whisper transcription failed ({exc}); falling back to CPU int8.")
            segments_list, info = _run_whisper_pass("cpu", "int8")
    else:
        segments_list, info = _run_whisper_pass("cpu", "int8")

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

    save_cached_transcript(
        vid,
        words,
        tmp_root=tmp_root,
        meta={
            "model": model_name,
            "detected_language": getattr(info, "language", None),
            "source": audio_or_video_path,
        },
    )
    print(f"[hinglish_captions] Transcribed & cached {len(words)} words -> output/tmp/{vid}/transcript.json")
    return words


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

# English gaming & everyday loanwords whitelist (canonical lowercase)
ENGLISH_LOANWORDS: Set[str] = {
    "police", "npc", "phone", "game", "car", "revive", "hacker", "damage",
    "realistic", "ambulance", "ladies", "jason", "lucia", "vice", "city",
    "leonida", "clutch", "mission", "sneak", "stream", "video", "bro",
    "guys", "sorry", "wait", "stop", "gun", "kill", "shot",
}

# Devanagari spellings of English gaming & everyday loanwords -> canonical English
_DEVANAGARI_LOANWORD_MAP: Dict[str, str] = {
    # police
    "पुलिस": "police", "पूलिस": "police", "पोलिस": "police",
    # npc
    "एनपीसी": "npc", "एनपिसी": "npc", "एनपीसीज": "npcs", "एनपीसीज़": "npcs",
    "एनपिसीज": "npcs", "एनपिसीज़": "npcs",
    # phone
    "फोन": "phone", "फ़ोन": "phone", "फोन्स": "phones", "फ़ोन्स": "phones",
    # game
    "गेम": "game", "गेम्स": "games", "गेमज": "games",
    # car
    "कार": "car", "कार्स": "cars",
    # revive
    "रिवाइव": "revive", "रिवाईव": "revive",
    # hacker
    "हैकर": "hacker", "हैकर्स": "hackers",
    # damage
    "डैमेज": "damage", "डेमेज": "damage",
    # realistic
    "रियलिस्टिक": "realistic", "रियलिस्टीक": "realistic", "रियालिस्टिक": "realistic",
    # ambulance
    "एम्बुलेंस": "ambulance", "एंबुलेंस": "ambulance", "एम्ब्युलेंस": "ambulance",
    "एम्बुलेंसज": "ambulances", "एंबुलेंसज": "ambulances",
    "एम्बुलेंसेस": "ambulances", "एंबुलेंसेस": "ambulances",
    "एम्बुलेंसेज": "ambulances", "एंबुलेंसेज़": "ambulances",
    "एम्बुलेंसेज़": "ambulances",
    # ladies
    "लेडीज": "ladies", "लेडीज़": "ladies", "लेडीस": "ladies",
    # jason / lucia / vice / city / leonida
    "जेसन": "jason", "जैसन": "jason",
    "लूसिया": "lucia", "लुसिया": "lucia",
    "वाइस": "vice", "वाईस": "vice",
    "सिटी": "city", "सीटी": "city",
    "लियोनिडा": "leonida", "लिओनिडा": "leonida", "लियोनीडा": "leonida",
    # clutch / mission / sneak / stream / video
    "क्लच": "clutch",
    "मिशन": "mission", "मीशन": "mission", "मिशन्स": "missions",
    "स्नीक": "sneak", "स्निक": "sneak",
    "स्ट्रीम": "stream", "स्ट्रीम्स": "streams",
    "वीडियो": "video", "विडियो": "video", "वीडियोज": "videos",
    # bro / guys / sorry / wait / stop / gun / kill / shot
    "ब्रो": "bro",
    "गाइज": "guys", "गाइज़": "guys", "गाइस": "guys",
    "सॉरी": "sorry", "सोरी": "sorry",
    "वेट": "wait",
    "स्टॉप": "stop", "स्टोप": "stop",
    "गन": "gun", "गन्स": "guns", "गंस": "guns",
    "किल": "kill", "किल्स": "kills",
    "शॉट": "shot", "शोट": "shot", "शॉट्स": "shots",
}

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

# Pre-normalize dictionary keys with nukta decomposition
_LOANWORD_LOOKUP: Dict[str, str] = {
    split_precomposed_nukta(k): v for k, v in _DEVANAGARI_LOANWORD_MAP.items()
}
_KEEP_HINDI_LOOKUP: Dict[str, str] = {
    split_precomposed_nukta(k): v for k, v in KEEP_HINDI.items()
}
_SPOKEN_HINDI_LOOKUP: Dict[str, str] = {
    split_precomposed_nukta(k): v for k, v in SPOKEN_HINDI_DICT.items()
}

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

    # 2. Exact English loanword match
    if w in _LOANWORD_LOOKUP:
        return _LOANWORD_LOOKUP[w]

    # 3. Loanword + Hindi suffix stripping (-वाले, -वाला, -वाली, -वालों, -ों, -ें)
    for suf_dev, suf_rom, should_plural in _HINDI_LOANWORD_SUFFIXES:
        nsuf = split_precomposed_nukta(suf_dev)
        if w.endswith(nsuf) and len(w) > len(nsuf):
            stem = w[: -len(nsuf)]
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
    if len(roman) > 2 and roman.endswith("aa"):
        roman = roman[:-1]
    if len(roman) > 2 and roman.endswith("ee"):
        roman = roman[:-1] + "i"

    # Common casual suffix cleanup: internal "aa" before single trailing consonant -> keep or trim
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
) -> List[Dict[str, Any]]:
    """
    Stage (c): Replace misheard terms/phrases using glossary_dict while preserving
    exact start/end timestamps. Never shifts downstream word timestamps.
    """
    if not words:
        return words

    effective = dict(DEFAULT_HINGLISH_GLOSSARY)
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

    # If original is a known Hindi word or candidate is not phonetically close, reject hallucinated rewrites
    skel_o = _phonetic_skeleton(o_clean)
    skel_c = _phonetic_skeleton(c_clean)
    char_sim = difflib.SequenceMatcher(None, o_clean, c_clean).ratio()
    skel_sim = difflib.SequenceMatcher(None, skel_o, skel_c).ratio() if (skel_o and skel_c) else 0.0

    if o_clean in _SEMANTIC_REWRITE_PAIRS:
        if char_sim < 0.55 and skel_sim < 0.55:
            return True
    elif c_clean not in ENGLISH_LOANWORDS and char_sim < 0.45 and skel_sim < 0.50:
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


def ai_repair_clip_captions(
    clip_words: List[Dict[str, Any]],
    game_hint: str = "",
    llm_fn: Optional[Callable[[str, str], Any]] = None,
    no_ai: bool = False,
) -> List[Dict[str, Any]]:
    """
    Stage (d): Run short-clip AI spelling repair ONLY on the final 20-60s clip word list
    (~80-150 words) via llm_router, guarded by all 6 Python validators.
    Falls back cleanly to clip_words on timeout, bad JSON, or severe length mismatch.
    """
    if not clip_words:
        return []

    # Deterministic cleanup of known ASR phonetic corruptions even when AI is off
    pre_cleaned: List[Dict[str, Any]] = []
    for w in clip_words:
        item = dict(w)
        raw_tok = (item.get("word") or item.get("text") or "").strip()
        clean_low = re.sub(r"[^\w]", "", raw_tok.lower())
        if clean_low in _KNOWN_PHONETIC_REPAIRS:
            repl = _KNOWN_PHONETIC_REPAIRS[clean_low]
            m_lead = re.match(r"^([^\w]+)", raw_tok)
            m_trail = re.search(r"([^\w]+)$", raw_tok)
            repaired = f"{m_lead.group(1) if m_lead else ''}{repl}{m_trail.group(1) if m_trail else ''}"
            if "word" in item or "text" not in item:
                item["word"] = repaired
            if "text" in item:
                item["text"] = repaired
        pre_cleaned.append(item)

    if no_ai:
        return pre_cleaned

    # Only run on short clips (<= 220 words); longer transcripts shouldn't enter stage (d)
    target_slice = pre_cleaned[:220]
    indexed_lines = [
        f"{i}: {(w.get('word') or w.get('text') or '').strip()}"
        for i, w in enumerate(target_slice)
    ]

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
    user_prompt = (
        f"{hint_block}"
        f"Indexed clip words ({len(target_slice)} tokens):\n"
        + "\n".join(indexed_lines)
        + "\n\nReturn JSON {\"fixes\": {...}}:"
    )

    try:
        if llm_fn is not None:
            resp = llm_fn(user_prompt, system_prompt)
        else:
            from workflow.core.llm_router import complete_json
            resp = complete_json(user_prompt, system_prompt=system_prompt, task="fast_json")
        repaired_head = validate_and_apply_ai_repair(target_slice, resp)
        if len(pre_cleaned) > 220:
            return repaired_head + pre_cleaned[220:]
        return repaired_head
    except Exception as exc:
        print(f"[hinglish_captions:ai_repair] Fallback to deterministic stages (a)-(c) ({exc}).")
        return pre_cleaned


# ---------------------------------------------------------------------------
# Stage (e): Hard Sanitizer, Dead-Air Trim & Sentence-End Snapping
# ---------------------------------------------------------------------------

_BRACKET_TAG_RE = re.compile(r"\[(?:music|applause|laughter|cheering|noise|silence|inaudible|screaming|__+|\s*_+[^\]]*|[^\]]*music[^\]]*)\]", re.IGNORECASE)
_PIPE_RE = re.compile(r"\|+")
_SPEAKER_CHEVRON_RE = re.compile(r"(?:>>+|<<+)")
_NON_HINGLISH_CHAR_RE = re.compile(r"[^\u0020-\u007E\u0900-\u097F]")
_MULTI_SPACE_RE = re.compile(r"\s+")

HANGING_CONNECTORS: Set[str] = {
    "aur", "matlab", "toh", "lekin", "ki",
    "and", "but", "so", "because", "kyunki", "agar", "ya", "or", "phir", "magar",
}


def sanitize_caption_text(text: str) -> str:
    """
    Stage (e) text sanitizer: strip all '|' pipes, '[Music]', '[Applause]',
    YouTube speaker chevrons ('>>'), stray non-Latin/non-Devanagari ASR artifacts,
    and collapse extra spaces cleanly before writing .manifest.json.
    """
    if not text:
        return ""
    cleaned = _PIPE_RE.sub("", text)
    cleaned = _SPEAKER_CHEVRON_RE.sub("", cleaned)
    cleaned = _BRACKET_TAG_RE.sub("", cleaned)
    cleaned = _NON_HINGLISH_CHAR_RE.sub("", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def sanitize_caption_words(words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Apply hard sanitizer across a word list, dropping empty tokens cleanly."""
    out: List[Dict[str, Any]] = []
    for w in words:
        raw = w.get("word") if "word" in w else w.get("text", "")
        cleaned = sanitize_caption_text(str(raw or ""))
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


def _is_connector_word(tok: str) -> bool:
    clean = re.sub(r"[^\w]", "", tok.lower())
    return clean in HANGING_CONNECTORS


def _ends_sentence(tok: str) -> bool:
    return bool(re.search(r"[.!?]$", tok.strip()))


def snap_clean_end(
    words: List[Dict[str, Any]],
    target_end_sec: float,
    max_extend: float = 8.0,
) -> float:
    """
    Snap clip end-time to a complete sentence boundary so clips never end mid-thought
    or on hanging connectors ('aur', 'matlab', 'toh', 'lekin', 'ki', 'and', 'but', 'so').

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
    if not _is_connector_word(cur_tok) and (_ends_sentence(cur_tok) or next_gap >= 0.45):
        return round(max(float(target_end_sec), min(max_end, cur_end + 0.15)), 3)

    # 1. Search forward within [last_idx, max_end] for sentence terminator or clean pause
    for j in range(last_idx, len(sorted_words)):
        w = sorted_words[j]
        w_end = float(w.get("end", 0.0))
        if w_end > max_end:
            break
        tok = (w.get("word") or w.get("text") or "").strip()
        if _is_connector_word(tok):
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
            if not _is_connector_word(tok):
                return round(min(max_end, w_end + 0.15), 3)

    # 3. Step backward from last_idx so we NEVER cut on a hanging connector
    for j in range(last_idx, -1, -1):
        w = sorted_words[j]
        tok = (w.get("word") or w.get("text") or "").strip()
        if not _is_connector_word(tok):
            w_end = float(w.get("end", target_end_sec))
            return round(w_end + 0.15, 3)

    return float(target_end_sec)


# ---------------------------------------------------------------------------
# Unified 5-Stage Entry Point
# ---------------------------------------------------------------------------

def process_hinglish_captions(
    words: List[Dict[str, Any]],
    glossary_dict: Optional[Dict[str, str]] = None,
    game_hint: str = "",
    use_ai_repair: bool = False,
    llm_fn: Optional[Callable[[str, str], Any]] = None,
    uppercase: bool = False,
) -> List[Dict[str, Any]]:
    """
    Execute the complete 5-stage Hinglish caption pipeline on [{word, start, end}]:
      (a) Devanagari script gate & precomposed nukta splitting
      (b) Deterministic Hinglish transliteration
      (c) apply_glossary preserving exact timestamps
      (d) Optional short-clip AI spelling repair with 6 validators
      (e) Hard sanitizer (strip '|', '[Music]', '[Applause]', extra spaces)
    """
    if not words:
        return []

    # Stages (a) + (b)
    stage_ab: List[Dict[str, Any]] = []
    for w in words:
        item = copy.deepcopy(w)
        raw = str(item.get("word") or item.get("text") or "").strip()
        conv = transliterate_token_to_hinglish(raw)
        if "word" in item or "text" not in item:
            item["word"] = conv
        if "text" in item:
            item["text"] = conv
        stage_ab.append(item)

    # Stage (c)
    stage_c = apply_glossary(stage_ab, glossary_dict)

    # Stage (d)
    if use_ai_repair:
        stage_d = ai_repair_clip_captions(stage_c, game_hint=game_hint, llm_fn=llm_fn, no_ai=False)
    else:
        stage_d = stage_c

    # Stage (e)
    stage_e = sanitize_caption_words(stage_d)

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
