"""
Shared Media Utilities for Video Processing, Audio Decoding, and Hardware Acceleration.
- Dynamic FFmpeg and FFprobe discovery.
- Automated NVIDIA CUDA/cuDNN DLL registration for Windows.
- Whisper model loader with GPU CUDA float16 and CPU int8 fallback.
- Direct FFmpeg-to-NumPy 16kHz mono PCM extractor (bypassing PyAV errors).
- Media probing and profile loading.
"""

import os
import sys
import re
import json
import glob
import shutil
import subprocess
from typing import Dict, Any, Optional, Tuple
import numpy as np

# ---------------------------------------------------------------------------
# 1. Binary Discovery & ASS Utilities
# ---------------------------------------------------------------------------

def hex_to_ass_color(hex_str: str, default: str = "&H00FFFFFF&") -> str:
    """Convert #RRGGBB to ASS &HBBGGRR&."""
    if not hex_str:
        return default
    clean = hex_str.strip().lstrip("#")
    if len(clean) == 6:
        r, g, b = clean[0:2], clean[2:4], clean[4:6]
        return f"&H{b}{g}{r}&"
    return default

def format_ass_time(seconds: float) -> str:
    """Convert seconds to H:MM:SS.cs for ASS subtitles."""
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

PROFANITY_MAP = {
    # English
    "fuck": "fu*k",
    "fucking": "f*cking",
    "fucked": "fu*ked",
    "fucker": "fu*ker",
    "fuckers": "fu*kers",
    "shit": "sh*t",
    "shits": "sh*ts",
    "shitty": "sh*tty",
    "bitch": "bi*ch",
    "bitches": "bi*ches",
    "ass": "a*s",
    "asshole": "a*shole",
    "assholes": "a*sholes",
    "dick": "di*k",
    "dicks": "di*ks",
    "pussy": "pu*sy",
    "pussies": "pu*sies",
    "cunt": "cu*t",
    "cunts": "cu*ts",
    "bastard": "ba*tard",
    "bastards": "ba*tards",
    "nigga": "n*gga",
    "niggas": "n*ggas",
    "nigger": "n*gger",
    "motherfucker": "m*therfu*ker",
    "motherfucking": "m*therf*cking",

    # Hindi / Hinglish
    "bhenchod": "bh*nchod",
    "behenchod": "bh*nchod",
    "bhanchod": "bh*nchod",
    "bhenchodd": "bh*nchod",
    "bhenchods": "bh*nchod",
    "bc": "b*c",
    "madarchod": "ma*archod",
    "madarchodd": "ma*archod",
    "maarchod": "ma*archod",
    "mc": "m*c",
    "chutiya": "ch*tiya",
    "chootiya": "ch*tiya",
    "chutiye": "ch*tiye",
    "chootiye": "ch*tiye",
    "chutiyo": "ch*tiyo",
    "chut": "ch*t",
    "choot": "ch*t",
    "gaand": "g*nd",
    "gand": "g*nd",
    "gandu": "g*ndu",
    "gaandu": "g*ndu",
    "lauda": "la*da",
    "lawda": "la*da",
    "loda": "la*da",
    "laude": "la*de",
    "lawde": "la*de",
    "lode": "la*de",
    "bhosdike": "bhos*ike",
    "bhosadike": "bhos*ike",
    "bhosrike": "bhos*ike",
    "bhosarike": "bhos*ike",
    "bhosda": "bhos*a",
    "bhosada": "bhos*a",
    "saala": "sa*la",
    "sala": "sa*la",
    "harami": "ha*ami",
    "haraami": "ha*ami",
    "randi": "ra*ndi",
    "raand": "ra*nd",
    "rand": "ra*nd",
    "lund": "l*nd",
    "tatte": "ta*te",
    "tatta": "ta*ta"
}

_HINDI_CHAR_RE = re.compile(r"[\u0900-\u097F]+")

def devanagari_to_hinglish(text: str) -> str:
    """
    Transliterate Devanagari script to clean, natural Romanized Hinglish (Latin alphabet)
    using the 5-layer deterministic Hinglish engine (no naive phonetic converter).
    Leaves pure Latin/English tokens untouched.
    """
    if not text or not _HINDI_CHAR_RE.search(text):
        return text

    from workflow.core.hinglish_captions import (
        sanitize_caption_text,
        transliterate_token_to_hinglish,
    )

    tokens = text.split()
    if len(tokens) <= 1:
        return sanitize_caption_text(transliterate_token_to_hinglish(text))
    converted = [transliterate_token_to_hinglish(tok) for tok in tokens]
    return sanitize_caption_text(" ".join(converted))

def mask_profanity(word: str) -> str:
    """
    Mask common curse words with light asterisks (fu*k, sh*t, bh*nchod, ch*tiya, etc.)
    to bypass Instagram/YouTube OCR without muting or beeping the raw audio.
    """
    if not word:
        return word

    clean = re.sub(r"[^\w]", "", word).lower()
    if clean in PROFANITY_MAP:
        masked = PROFANITY_MAP[clean]
        if word.isupper():
            masked = masked.upper()
        # Preserve trailing & leading punctuation
        m_lead = re.match(r"^([^\w]+)", word)
        lead = m_lead.group(1) if m_lead else ""
        m_trail = re.search(r"([^\w]+)$", word)
        trail = m_trail.group(1) if m_trail else ""
        return lead + masked + trail

    # Subword check for combined compound words
    for k, v in PROFANITY_MAP.items():
        if len(k) >= 4 and k in clean:
            clean_sub = clean.replace(k, v)
            if word.isupper():
                clean_sub = clean_sub.upper()
            m_lead = re.match(r"^([^\w]+)", word)
            lead = m_lead.group(1) if m_lead else ""
            m_trail = re.search(r"([^\w]+)$", word)
            trail = m_trail.group(1) if m_trail else ""
            return lead + clean_sub + trail

    return word

def find_binary(binary_name: str) -> str:
    """Dynamically locate an executable on PATH or common Windows install locations."""
    found = shutil.which(binary_name)
    if found:
        return os.path.abspath(found)

    exe_name = f"{binary_name}.exe" if sys.platform == "win32" and not binary_name.endswith(".exe") else binary_name
    found = shutil.which(exe_name)
    if found:
        return os.path.abspath(found)

    # Common Windows fallbacks
    common_paths = [
        r"C:\ProgramData\chocolatey\bin",
        r"C:\ffmpeg\bin",
        r"C:\tools\ffmpeg\bin",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links"),
        os.path.expandvars(r"%USERPROFILE%\scoop\shims"),
    ]
    for directory in common_paths:
        target = os.path.join(directory, exe_name)
        if os.path.isfile(target):
            return os.path.abspath(target)

    # Fallback to bare name so errors indicate missing binary
    return binary_name

FFMPEG_BIN = find_binary("ffmpeg")
FFPROBE_BIN = find_binary("ffprobe")

# ---------------------------------------------------------------------------
# 2. NVIDIA CUDA & cuDNN DLL Registration
# ---------------------------------------------------------------------------

_DLL_DIRECTORIES_REGISTERED = False

def register_nvidia_dlls() -> list:
    """
    Auto-detect and register NVIDIA/Torch DLL directories in Windows CPython.
    Fixes cublas64_*.dll and cudnn64_*.dll not found errors when running ctranslate2 / faster-whisper.
    """
    global _DLL_DIRECTORIES_REGISTERED
    registered = []
    if sys.platform != "win32":
        return registered

    if _DLL_DIRECTORIES_REGISTERED:
        return registered

    search_dirs = []
    for p in sys.path:
        if "site-packages" in p.lower():
            nvidia_bins = glob.glob(os.path.join(p, "nvidia", "*", "bin"))
            torch_lib = os.path.join(p, "torch", "lib")
            search_dirs.extend(nvidia_bins)
            if os.path.isdir(torch_lib):
                search_dirs.append(torch_lib)

    for d in search_dirs:
        if os.path.isdir(d):
            try:
                os.add_dll_directory(d)
                registered.append(d)
            except Exception:
                pass
            # Prepend to PATH as secondary guarantee for child processes
            if d not in os.environ.get("PATH", ""):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")

    _DLL_DIRECTORIES_REGISTERED = True
    return registered

# Auto-register on import
register_nvidia_dlls()

# ---------------------------------------------------------------------------
# 3. Whisper Model Factory
# ---------------------------------------------------------------------------

def get_whisper_model(model_size: str = "base", prefer_gpu: bool = True):
    """
    Initialize faster-whisper WhisperModel.
    Uses verified HF cache when available; downloads into HF_HOME on fresh machines
    unless CLIPHAVOC_OFFLINE=1 is set.
    """
    from faster_whisper import WhisperModel
    from workflow.core.hinglish_captions import (
        _is_cuda_whisper_ready,
        get_hf_download_root,
        is_cliphavoc_offline,
        resolve_cached_whisper_model,
    )

    register_nvidia_dlls()
    download_root: Optional[str] = None
    local_only = True
    try:
        _, model_source = resolve_cached_whisper_model(model_size)
    except FileNotFoundError:
        if is_cliphavoc_offline():
            raise
        model_source = model_size or "base"
        download_root = get_hf_download_root()
        os.makedirs(download_root, exist_ok=True)
        local_only = False
        print(
            f"[media_utils] Whisper '{model_source}' not cached locally; "
            f"downloading into HF cache ({download_root})..."
        )

    extra_kw: Dict[str, Any] = {"local_files_only": local_only}
    if download_root:
        extra_kw["download_root"] = download_root

    if prefer_gpu and _is_cuda_whisper_ready():
        try:
            model = WhisperModel(model_source, device="cuda", compute_type="float16", **extra_kw)
            return model
        except Exception as e:
            print(f"[media_utils] CUDA Whisper initialization failed ({e}). Falling back to CPU int8.")

    model = WhisperModel(model_source, device="cpu", compute_type="int8", **extra_kw)
    return model

# ---------------------------------------------------------------------------
# 4. PCM Audio Extraction (Zero PyAV Dependency)
# ---------------------------------------------------------------------------

def load_audio_pcm(
    file_or_url: str,
    sample_rate: int = 16000,
    start_sec: Optional[float] = None,
    duration_sec: Optional[float] = None,
    speech_filter: bool = False
) -> np.ndarray:
    """
    Extract 16kHz mono s16le PCM audio directly from any video/audio file or stream URL
    into a 1D NumPy float32 array normalized to [-1.0, 1.0].
    
    If speech_filter=True, applies a bandpass speech filter (highpass=f=120,lowpass=f=4500,afftdn)
    specifically to isolate dialogue for speech-to-text models like faster-whisper.
    """
    cmd = [FFMPEG_BIN, "-y", "-v", "error"]
    if start_sec is not None and start_sec > 0:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", file_or_url])
    if duration_sec is not None and duration_sec > 0:
        cmd.extend(["-t", f"{duration_sec:.3f}"])
    if speech_filter:
        cmd.extend(["-af", "highpass=f=120,lowpass=f=4500,afftdn"])
    cmd.extend([
        "-vn",
        "-acodec", "pcm_s16le",
        "-ar", str(sample_rate),
        "-ac", "1",
        "-f", "s16le",
        "-"
    ])

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=10**7
    )
    raw_bytes, stderr = proc.communicate()

    if proc.returncode != 0 and len(raw_bytes) == 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg PCM extraction failed (code {proc.returncode}): {err_msg}")

    if len(raw_bytes) == 0:
        return np.zeros(0, dtype=np.float32)

    # Convert 16-bit signed PCM buffer to float32 [-1.0, 1.0]
    pcm16 = np.frombuffer(raw_bytes, dtype=np.int16)
    audio_float = pcm16.astype(np.float32) / 32768.0
    return audio_float

# ---------------------------------------------------------------------------
# 5. Media Probing
# ---------------------------------------------------------------------------

def probe_media(file_or_url: str) -> Dict[str, Any]:
    """
    Probe media container, video, and audio streams using ffprobe.
    Returns structured information including duration, resolution, fps, and PTS offsets.
    """
    cmd = [
        FFPROBE_BIN,
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        file_or_url
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {file_or_url}: {res.stderr}")

    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    streams = data.get("streams", [])

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    fps = 30.0
    if video_stream and "r_frame_rate" in video_stream:
        try:
            num, den = video_stream["r_frame_rate"].split("/")
            fps = float(num) / float(den) if float(den) > 0 else 30.0
        except Exception:
            fps = 30.0

    duration = float(fmt.get("duration", 0.0) or 0.0)
    if duration == 0.0 and video_stream:
        duration = float(video_stream.get("duration", 0.0) or 0.0)

    width = int(video_stream.get("width", 0)) if video_stream else 0
    height = int(video_stream.get("height", 0)) if video_stream else 0

    video_start_pts = float(video_stream.get("start_time", 0.0) or 0.0) if video_stream else 0.0
    audio_start_pts = float(audio_stream.get("start_time", 0.0) or 0.0) if audio_stream else 0.0

    return {
        "duration": duration,
        "width": width,
        "height": height,
        "fps": fps,
        "video_codec": video_stream.get("codec_name") if video_stream else None,
        "audio_codec": audio_stream.get("codec_name") if audio_stream else None,
        "audio_channels": int(audio_stream.get("channels", 0)) if audio_stream else 0,
        "audio_sample_rate": int(audio_stream.get("sample_rate", 0)) if audio_stream else 0,
        "video_start_pts": video_start_pts,
        "audio_start_pts": audio_start_pts,
        "av_sync_offset_ms": round((video_start_pts - audio_start_pts) * 1000.0, 2),
    }

# ---------------------------------------------------------------------------
# 6. Profile, Style & Credit Loaders
# ---------------------------------------------------------------------------

def load_style(style_name_or_path: str, styles_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    Load a visual style configuration from profiles/styles/ or direct path.
    Supported styles: 'viral_split_topcam', 'viral_box_hook'.
    """
    styles_dir = styles_dir or os.path.join(_REPO_ROOT, "profiles", "styles")
    if os.path.isfile(style_name_or_path):
        with open(style_name_or_path, "r", encoding="utf-8") as f:
            return json.load(f)

    clean_name = style_name_or_path if style_name_or_path.endswith(".json") else f"{style_name_or_path}.json"
    candidate = os.path.join(styles_dir, clean_name)
    if os.path.isfile(candidate):
        with open(candidate, "r", encoding="utf-8") as f:
            return json.load(f)

    fallback = os.path.join(styles_dir, "viral_split_topcam.json")
    if os.path.isfile(fallback):
        print(f"[media_utils] Warning: Style '{style_name_or_path}' not found. Falling back to {fallback}")
        with open(fallback, "r", encoding="utf-8") as f:
            return json.load(f)

    raise FileNotFoundError(f"Style '{style_name_or_path}' not found in '{styles_dir}' and no fallback available.")

def load_credit(credit_name_or_path: str = "none", credits_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    Load creator credit / campaign branding configuration from profiles/credits/ or direct path.
    Supported credits: 'none', 'kai_cenat', or custom file.
    """
    credits_dir = credits_dir or os.path.join(_REPO_ROOT, "profiles", "credits")
    if not credit_name_or_path or credit_name_or_path.lower() in ("none", "clean"):
        candidate = os.path.join(credits_dir, "none.json")
        if os.path.isfile(candidate):
            with open(candidate, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"credit_name": "none", "enabled": False}

    if os.path.isfile(credit_name_or_path):
        with open(credit_name_or_path, "r", encoding="utf-8") as f:
            return json.load(f)

    clean_name = credit_name_or_path if credit_name_or_path.endswith(".json") else f"{credit_name_or_path}.json"
    candidate = os.path.join(credits_dir, clean_name)
    if os.path.isfile(candidate):
        with open(candidate, "r", encoding="utf-8") as f:
            return json.load(f)

    fallback = os.path.join(credits_dir, "none.json")
    if os.path.isfile(fallback):
        print(f"[media_utils] Notice: Credit '{credit_name_or_path}' not found. Defaulting to clean export (no credit).")
        with open(fallback, "r", encoding="utf-8") as f:
            return json.load(f)

    return {"credit_name": "none", "enabled": False}

def load_profile(profile_name_or_path: str, profiles_dir: Optional[str] = None) -> Dict[str, Any]:
    """
    Backwards-compatible profile loader. Supports styles, credits, or legacy profiles.
    """
    profiles_dir = profiles_dir or os.path.join(_REPO_ROOT, "profiles")
    # 1. Direct path check
    if os.path.isfile(profile_name_or_path):
        with open(profile_name_or_path, "r", encoding="utf-8") as f:
            return json.load(f)

    # 2. Check in styles/
    style_candidate = os.path.join(profiles_dir, "styles", f"{profile_name_or_path}.json" if not profile_name_or_path.endswith(".json") else profile_name_or_path)
    if os.path.isfile(style_candidate):
        with open(style_candidate, "r", encoding="utf-8") as f:
            return json.load(f)

    # 3. Check in profiles_dir root
    clean_name = profile_name_or_path if profile_name_or_path.endswith(".json") else f"{profile_name_or_path}.json"
    candidate = os.path.join(profiles_dir, clean_name)
    if os.path.isfile(candidate):
        with open(candidate, "r", encoding="utf-8") as f:
            return json.load(f)

    # 4. Fallback to viral_split_topcam
    return load_style(profile_name_or_path)

# ---------------------------------------------------------------------------
# 7. YouTube Stream & Split-HLS DVR Ingestion
# ---------------------------------------------------------------------------

def extract_youtube_id(url_or_string: str) -> Optional[str]:
    """Extract 11-character YouTube video ID from URL or text."""
    if not isinstance(url_or_string, str):
        return None
    import re
    match = re.search(r"(?:v=|\/|youtu\.be\/|live\/)([0-9A-Za-z_-]{11})", url_or_string)
    return match.group(1) if match else None

def is_youtube_url(url_or_string: str) -> bool:
    """Return True if the string is a YouTube watch or live URL."""
    if not isinstance(url_or_string, str):
        return False
    return (
        url_or_string.startswith("http://") or url_or_string.startswith("https://")
    ) and any(d in url_or_string for d in ("youtube.com", "youtu.be", "googlevideo.com"))

def download_youtube_audio(
    url: str,
    output_dir: Optional[str] = None,
    cookies_path: Optional[str] = None,
    target_filename: Optional[str] = None,
    force_fresh: bool = False,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None
) -> str:
    """
    Audio-first stream ingestion:
    Downloads audio-only first via yt-dlp -f bestaudio for fast Whisper transcription
    and viral moment scoring. When start_sec and end_sec are provided, downloads only
    that slice using --download-sections, saving massive bandwidth on long streams.
    """
    output_dir = output_dir or os.path.join(_REPO_ROOT, "output", "candidates")
    cookies_path = cookies_path or os.path.join(_REPO_ROOT, "cookies.txt")
    os.makedirs(output_dir, exist_ok=True)
    video_id = extract_youtube_id(url) or "audio_stream"

    has_section = start_sec is not None and end_sec is not None

    if target_filename:
        out_base = os.path.join(output_dir, target_filename)
    elif has_section:
        out_base = os.path.join(output_dir, f"audio_{video_id}_{int(start_sec)}_{int(end_sec)}")
    else:
        out_base = os.path.join(output_dir, f"audio_{video_id}")

    # Check for existing audio file
    for ext in (".m4a", ".webm", ".opus", ".mp3", ".aac"):
        candidate_file = f"{out_base}{ext}" if not out_base.endswith(ext) else out_base
        if not force_fresh and os.path.isfile(candidate_file) and os.path.getsize(candidate_file) > 1024 * 50:
            print(f"[media_utils:audio_first] Reusing cached audio: {candidate_file}")
            return candidate_file

    out_pattern = f"{out_base}.%(ext)s" if not any(out_base.endswith(ext) for ext in (".m4a", ".webm", ".opus", ".mp3", ".aac")) else out_base

    print(f"[media_utils:audio_first] Downloading audio-only via yt-dlp -f bestaudio for {url}...")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bestaudio",
        "-o", out_pattern,
    ]
    if has_section:
        sec_start = max(0.0, float(start_sec) - 2.5)
        sec_end = float(end_sec) + 2.5
        cmd.extend(["--download-sections", f"*{sec_start:.2f}-{sec_end:.2f}", "--force-keyframes-at-cuts"])
    cmd.append(url)
    if os.path.isfile(cookies_path):
        cmd.extend(["--cookies", cookies_path])

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"[media_utils:audio_first] Retrying with generic audio format fallback: {proc.stderr.strip()[:200]}")
        cmd_fallback = [
            sys.executable, "-m", "yt_dlp",
            "-f", "ba/b",
            "-o", out_pattern,
        ]
        if has_section:
            sec_start = max(0.0, float(start_sec) - 2.5)
            sec_end = float(end_sec) + 2.5
            cmd_fallback.extend(["--download-sections", f"*{sec_start:.2f}-{sec_end:.2f}", "--force-keyframes-at-cuts"])
        cmd_fallback.append(url)
        if os.path.isfile(cookies_path):
            cmd_fallback.extend(["--cookies", cookies_path])
        proc = subprocess.run(cmd_fallback, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"yt-dlp audio download failed: {proc.stderr.strip()}")

    for ext in (".m4a", ".webm", ".opus", ".mp3", ".aac"):
        candidate_file = f"{out_base}{ext}" if not out_base.endswith(ext) else out_base
        if os.path.isfile(candidate_file):
            print(f"[media_utils:audio_first] Audio downloaded successfully: {candidate_file} ({os.path.getsize(candidate_file)/(1024*1024):.2f} MB)")
            return candidate_file

    for fname in os.listdir(output_dir):
        if fname.startswith(f"audio_{video_id}"):
            res_path = os.path.join(output_dir, fname)
            print(f"[media_utils:audio_first] Found downloaded audio: {res_path}")
            return res_path

    raise RuntimeError(f"Could not locate downloaded audio file for {url} in {output_dir}")

def download_youtube_video_slice(
    url: str,
    start_sec: float,
    end_sec: float,
    output_path: str,
    cookies_path: Optional[str] = None,
    temp_dir: Optional[str] = None
) -> str:
    """
    Once winning clip start/end timestamps are selected, download ONLY those video slices
    using yt-dlp --download-sections "*<start>-<end>" --force-keyframes-at-cuts padded by +/- 2.5 seconds,
    then trim cleanly to exact timestamps with FFmpeg so cuts never freeze or drift.
    """
    cookies_path = cookies_path or os.path.join(_REPO_ROOT, "cookies.txt")
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    if temp_dir is None:
        temp_dir = os.path.join(os.path.dirname(os.path.abspath(output_path)), "_temp_slices")
    os.makedirs(temp_dir, exist_ok=True)

    video_id = extract_youtube_id(url) or "slice"
    dur = float(end_sec) - float(start_sec)
    if dur <= 0:
        raise ValueError(f"Invalid clip boundaries: start={start_sec}, end={end_sec}")

    # Pad by +/- 2.5 seconds
    pad_start = max(0.0, float(start_sec) - 2.5)
    pad_end = float(end_sec) + 2.5

    temp_slice = os.path.join(temp_dir, f"raw_slice_{video_id}_{int(start_sec)}_{int(end_sec)}.mp4")

    print(f"[media_utils:slice] Downloading section *{pad_start:.2f}-{pad_end:.2f} (padded +/-2.5s) for {url}...")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--download-sections", f"*{pad_start:.2f}-{pad_end:.2f}",
        "--force-keyframes-at-cuts",
        "-f", "bestvideo[height<=1080]+bestaudio/best[height<=1080]/b",
        "--merge-output-format", "mp4",
        "-o", temp_slice,
        url
    ]
    if os.path.isfile(cookies_path):
        cmd.extend(["--cookies", cookies_path])

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        cmd_fb = [
            sys.executable, "-m", "yt_dlp",
            "--download-sections", f"*{pad_start:.2f}-{pad_end:.2f}",
            "--force-keyframes-at-cuts",
            "-f", "b/best",
            "--merge-output-format", "mp4",
            "-o", temp_slice,
            url
        ]
        if os.path.isfile(cookies_path):
            cmd_fb.extend(["--cookies", cookies_path])
        proc = subprocess.run(cmd_fb, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"yt-dlp slice download failed: {proc.stderr.strip()}")

    if not os.path.isfile(temp_slice):
        raise RuntimeError(f"Downloaded slice file not found: {temp_slice}")

    # Trim cleanly to exact timestamps with FFmpeg so cuts never freeze or drift
    offset_in_slice = float(start_sec) - pad_start
    print(f"[media_utils:slice] Trimming slice with FFmpeg: offset {offset_in_slice:.3f}s, dur {dur:.3f}s -> {output_path}...")

    trim_cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-ss", f"{offset_in_slice:.3f}",
        "-i", temp_slice,
        "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k",
        "-avoid_negative_ts", "make_zero",
        output_path
    ]
    res = subprocess.run(trim_cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg slice trim failed: {res.stderr.strip()}")

    try:
        if os.path.isfile(temp_slice):
            os.remove(temp_slice)
    except Exception:
        pass

    info = probe_media(output_path)
    print(f"[media_utils:slice] Exact slice trimmed cleanly: {output_path} ({info['duration']:.2f}s, {info['width']}x{info['height']})")
    return output_path

def capture_youtube_stream(
    url: str,
    output_dir: Optional[str] = None,
    capture_seconds: int = 1800,
    cookies_path: Optional[str] = None,
    force_fresh: bool = False
) -> Tuple[str, str]:
    """
    Ingest and capture a YouTube live stream buffer or VOD peak heatmap slice using yt-dlp + FFmpeg.
    - On completed VODs: probes YouTube 'Most Replayed' heatmap curve and extracts [-25s, +25s] around peak spike.
    - On live streams: downloads 30-min (1800s default) DVR buffer using `-live_start_index -{segments}`.
    - Resolves formats using `bv*[height<=1080]+ba/b` without cookies.
    - Retries with cookies.txt only if YouTube demands authentication.
    - Handles 1-URL (muxed) or 2-URL (separate video + audio .m3u8) outputs.
    - Muxes 2-URL streams with FFmpeg (-i <video> -i <audio> -map 0:v:0 -map 1:a:0 -c copy).
    - Returns (captured_local_mp4_path, original_youtube_url).
    """
    output_dir = output_dir or os.path.join(_REPO_ROOT, "output", "candidates")
    cookies_path = cookies_path or os.path.join(_REPO_ROOT, "cookies.txt")
    os.makedirs(output_dir, exist_ok=True)
    video_id = extract_youtube_id(url) or "stream"

    # Check for heatmap on completed VODs (smart window sourcing)
    heatmap_peak_time: Optional[float] = None
    try:
        probe_cmd = [sys.executable, "-m", "yt_dlp", "--dump-json", "--skip-download", url]
        probe_res = subprocess.run(probe_cmd, capture_output=True, text=True, timeout=20)
        if probe_res.returncode == 0:
            meta_json = json.loads(probe_res.stdout)
            heatmap = meta_json.get("heatmap")
            if heatmap and isinstance(heatmap, list) and len(heatmap) > 0:
                best_pt = max(heatmap, key=lambda x: x.get("value", 0.0))
                p_start = float(best_pt.get("start_time", 0.0))
                p_end = float(best_pt.get("end_time", p_start + 1.0))
                heatmap_peak_time = (p_start + p_end) / 2.0
                print(f"[media_utils] Detected YouTube 'Most Replayed' heatmap peak at {heatmap_peak_time:.1f}s")
    except Exception:
        pass

    if heatmap_peak_time is not None:
        slice_start = max(0.0, heatmap_peak_time - 25.0)
        target_dur = 50.0
        output_mp4 = os.path.join(output_dir, f"capture_{video_id}_heatmap_peak_{int(slice_start)}s.mp4")
    else:
        slice_start = None
        target_dur = float(capture_seconds)
        output_mp4 = os.path.join(output_dir, f"capture_{video_id}_{capture_seconds}s.mp4")

    # 1. Check existing cached capture
    if not force_fresh and os.path.isfile(output_mp4) and os.path.getsize(output_mp4) > 1024 * 1024:
        try:
            info = probe_media(output_mp4)
            if info["duration"] >= (target_dur * 0.70):
                print(f"[media_utils] Reusing cached capture: {output_mp4} ({info['duration']:.1f}s, {info['width']}x{info['height']})")
                return output_mp4, url
        except Exception:
            pass

    print(f"[media_utils] Resolving stream formats for {url} via yt-dlp (bv*[height<=1080]+ba/b)...")
    ytdlp_cmd = [
        sys.executable, "-m", "yt_dlp",
        "-g",
        "-f", "bv*[height<=1080]+ba/b",
        url
    ]
    proc = subprocess.run(ytdlp_cmd, capture_output=True, text=True)

    # 2. Check if cookies are required
    if proc.returncode != 0 and any(kw in proc.stderr.lower() for kw in ("sign in", "bot", "confirm", "login", "cookies")):
        if os.path.isfile(cookies_path):
            print(f"[media_utils] Authentication required. Retrying with cookies from {cookies_path}...")
            proc = subprocess.run(ytdlp_cmd + ["--cookies", cookies_path], capture_output=True, text=True)

    # 3. Fallback to generic best if bv* selector failed
    if proc.returncode != 0 or not proc.stdout.strip():
        print("[media_utils] Format selector fallback: trying 'b/best' format...")
        proc = subprocess.run([sys.executable, "-m", "yt_dlp", "-g", "-f", "b/best", url], capture_output=True, text=True)
        if proc.returncode != 0 or not proc.stdout.strip():
            raise RuntimeError(f"yt-dlp failed to resolve stream URLs for {url}: {proc.stderr.strip()}")

    urls = [line.strip() for line in proc.stdout.strip().splitlines() if line.strip().startswith("http")]
    if not urls:
        raise RuntimeError(f"No valid HTTP stream URLs resolved by yt-dlp for {url}")

    # 4. Determine segment offset for fast live HLS DVR downloading
    segments = max(8, int(target_dur / 4.5) + 4)
    ffmpeg_cmd = [FFMPEG_BIN, "-y", "-v", "warning"]

    if slice_start is not None:
        ffmpeg_cmd.extend(["-ss", f"{slice_start:.3f}"])

    if len(urls) >= 2:
        v_url, a_url = urls[0], urls[1]
        is_hls = ("m3u8" in v_url or "hls_playlist" in v_url)
        print(f"[media_utils] Detected Split-HLS video + audio streams (HLS DVR: {is_hls}).")

        if is_hls and slice_start is None:
            ffmpeg_cmd.extend(["-live_start_index", f"-{segments}"])
        ffmpeg_cmd.extend(["-i", v_url])

        if is_hls and slice_start is None:
            ffmpeg_cmd.extend(["-live_start_index", f"-{segments}"])
        ffmpeg_cmd.extend(["-i", a_url])

        ffmpeg_cmd.extend([
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c", "copy",
            "-t", str(target_dur),
            output_mp4
        ])
    else:
        stream_url = urls[0]
        is_hls = ("m3u8" in stream_url or "hls_playlist" in stream_url)
        print(f"[media_utils] Detected single muxed stream (HLS DVR: {is_hls}).")

        if is_hls and slice_start is None:
            ffmpeg_cmd.extend(["-live_start_index", f"-{segments}"])
        ffmpeg_cmd.extend(["-i", stream_url])
        ffmpeg_cmd.extend([
            "-c", "copy",
            "-t", str(target_dur),
            output_mp4
        ])

    print(f"[media_utils] Capturing {target_dur}s buffer via FFmpeg (Split-HLS copy)...")
    res = subprocess.run(ffmpeg_cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg stream capture failed (code {res.returncode}): {res.stderr.strip()}")

    # 5. Validate captured file
    info = probe_media(output_mp4)
    print(f"[media_utils] Stream buffer captured successfully: {output_mp4}")
    print(f"             Duration: {info['duration']:.1f}s | Resolution: {info['width']}x{info['height']} | FPS: {info['fps']:.1f} | A/V Offset: {info['av_sync_offset_ms']}ms")
    return output_mp4, url

