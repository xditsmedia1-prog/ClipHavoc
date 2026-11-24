"""
workflow/core/tts_client.py

Voiceover Client with Local Kokoro-FastAPI & Dry-Run Fallback:
1. Queries local Kokoro-FastAPI (http://127.0.0.1:8880/dev/captioned_speech).
2. Supports configurable local Python TTS hook (e.g. Qwen3-TTS).
3. Provides a clean dry-run fallback that estimates word-level timestamps and
   generates a valid silent PCM WAV placeholder, enabling faceless_guide to run
   end-to-end from CLI before Phase 4 TTS setup.
"""

import os
import sys
import json
import wave
import time
import base64
import urllib.request
import urllib.error
from typing import Tuple, List, Dict, Any, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import probe_media


DEFAULT_KOKORO_URL = os.getenv("KOKORO_TTS_URL", "http://127.0.0.1:8880/dev/captioned_speech")


def _generate_silent_wav(output_path: str, duration_sec: float, sample_rate: int = 24000) -> None:
    """Generate a clean, valid mono 16-bit PCM silent WAV file."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    num_samples = int(sample_rate * duration_sec)
    with wave.open(output_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * num_samples)


def _generate_dry_run_voiceover(
    text: str,
    output_wav_path: str,
    speed: float = 1.0
) -> Tuple[str, float, List[Dict[str, Any]]]:
    """
    Dry-run fallback generator:
    Estimates duration from word count (~145 wpm), calculates proportional word timestamps,
    and writes a valid silent WAV file.
    """
    words = [w.strip() for w in text.split() if w.strip()]
    num_words = max(1, len(words))

    # ~145 words per minute base rate, adjusted by speed
    base_wpm = 145.0 * max(0.5, speed)
    est_dur = max(1.5, round((num_words / base_wpm) * 60.0, 2))

    step = est_dur / num_words
    word_timestamps: List[Dict[str, Any]] = []

    for i, w in enumerate(words):
        w_start = round(i * step, 2)
        w_end = round(min(est_dur, (i + 1) * step), 2)
        word_timestamps.append({
            "word": w.upper(),
            "start": w_start,
            "end": max(w_start + 0.12, w_end)
        })

    _generate_silent_wav(output_wav_path, est_dur)
    print(f"[tts_client:dry_run] Generated silent placeholder WAV ({est_dur:.2f}s, {num_words} words) -> {output_wav_path}")
    return output_wav_path, est_dur, word_timestamps


def generate_voiceover(
    text: str,
    output_wav_path: Optional[str] = None,
    voice: str = "af_heart",
    speed: float = 1.0,
    service_url: Optional[str] = None
) -> Tuple[str, float, List[Dict[str, Any]]]:
    """
    Generates speech audio with word-level timestamps.
    Returns: (wav_path, duration_sec, word_timestamps)
    """
    clean_text = text.strip()
    if not clean_text:
        raise ValueError("Cannot generate voiceover for empty text")

    if output_wav_path is None:
        temp_dir = os.path.join(_REPO_ROOT, "output", "_tts_temp")
        os.makedirs(temp_dir, exist_ok=True)
        stem = f"tts_{int(time.time()*1000)}"
        output_wav_path = os.path.join(temp_dir, f"{stem}.wav")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(output_wav_path)), exist_ok=True)

    endpoint = service_url or DEFAULT_KOKORO_URL

    # 1. Attempt Kokoro-FastAPI service
    try:
        payload = json.dumps({
            "text": clean_text,
            "voice": voice,
            "speed": speed
        }).encode("utf-8")

        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json"}
        )

        with urllib.request.urlopen(req, timeout=8) as resp:
            content_type = resp.headers.get("Content-Type", "")
            data_bytes = resp.read()

            if "application/json" in content_type:
                res_json = json.loads(data_bytes.decode("utf-8"))
                audio_b64 = res_json.get("audio_base64")
                if audio_b64:
                    with open(output_wav_path, "wb") as f:
                        f.write(base64.b64decode(audio_b64))
                dur = float(res_json.get("duration", 0.0))
                words = res_json.get("words", [])
                if dur <= 0:
                    probe = probe_media(output_wav_path)
                    dur = probe.get("duration", 2.0)
                print(f"[tts_client] Kokoro-FastAPI generated speech: {output_wav_path} ({dur:.2f}s, {len(words)} words)")
                return output_wav_path, dur, words

            elif "audio" in content_type or data_bytes.startswith(b"RIFF"):
                # Raw WAV response
                with open(output_wav_path, "wb") as f:
                    f.write(data_bytes)
                probe = probe_media(output_wav_path)
                dur = float(probe.get("duration", 2.0))
                # Generate uniform word timestamps across duration
                tokens = clean_text.split()
                step = dur / max(1, len(tokens))
                words = [
                    {"word": t.upper(), "start": round(i * step, 2), "end": round((i + 1) * step, 2)}
                    for i, t in enumerate(tokens)
                ]
                print(f"[tts_client] Kokoro-FastAPI returned raw WAV: {output_wav_path} ({dur:.2f}s)")
                return output_wav_path, dur, words

    except Exception as e:
        print(f"[tts_client:notice] TTS service offline ({endpoint}: {e}). Engaging dry-run fallback.")

    # 2. Dry-Run Fallback
    return _generate_dry_run_voiceover(clean_text, output_wav_path, speed=speed)
