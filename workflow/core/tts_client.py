"""
workflow/core/tts_client.py

Voiceover Client & Human Voice Cloning Engine:
  1. Qwen3-TTS isolated subprocess cloning (batch-synthesizes all story beats in one GPU pass,
     releases 100% VRAM, then aligns word timestamps with local Whisper + normalizes to -14 LUFS).
  2. Local Kokoro-FastAPI captioned speech service (http://127.0.0.1:8880/dev/captioned_speech).
  3. Clean dry-run fallback generating silent PCM WAV placeholders with proportional word timings.
"""

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.core.fast_ingest import apply_glossary, select_safe_whisper_model
from workflow.media_utils import FFMPEG_BIN, get_whisper_model, load_audio_pcm, probe_media

DEFAULT_KOKORO_URL = os.getenv("KOKORO_TTS_URL", "http://127.0.0.1:8880/dev/captioned_speech")
DEFAULT_QWEN_PYTHON_CANDIDATES = (
    os.getenv("QWEN_TTS_PYTHON", ""),
    r"C:\tools\qwen-tts-env\.venv\Scripts\python.exe",
    r"D:\tools\qwen-tts-env\.venv\Scripts\python.exe",
)


def resolve_qwen_python() -> str:
    """Return configured or auto-discovered Qwen3-TTS Python executable path."""
    for cand in DEFAULT_QWEN_PYTHON_CANDIDATES:
        if cand and os.path.isfile(cand):
            return cand
    return r"D:\tools\qwen-tts-env\.venv\Scripts\python.exe"


DEFAULT_QWEN_PYTHON = resolve_qwen_python()
DEFAULT_VOICE_REF = os.path.join(_REPO_ROOT, "assets", "voices", "narrator.wav")
DEFAULT_VOICE_REF_TEXT = os.path.join(_REPO_ROOT, "assets", "voices", "narrator.txt")

QWEN_MODEL_MAP = {
    "1.7b": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
    "0.6b": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
}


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
    speed: float = 1.0,
) -> Tuple[str, float, List[Dict[str, Any]]]:
    """
    Dry-run fallback generator:
    Estimates duration from word count (~145 wpm), calculates proportional word timestamps,
    and writes a valid silent WAV file.
    """
    words = [w.strip() for w in text.split() if w.strip()]
    num_words = max(1, len(words))

    base_wpm = 145.0 * max(0.5, speed)
    est_dur = max(1.5, round((num_words / base_wpm) * 60.0, 2))

    step = est_dur / num_words
    word_timestamps: List[Dict[str, Any]] = []

    for i, w in enumerate(words):
        w_start = round(i * step, 2)
        w_end = round(min(est_dur, (i + 1) * step), 2)
        word_timestamps.append(
            {
                "word": w.upper(),
                "start": w_start,
                "end": max(w_start + 0.12, w_end),
            }
        )

    _generate_silent_wav(output_wav_path, est_dur)
    print(f"[tts_client:dry_run] Generated placeholder WAV ({est_dur:.2f}s, {num_words} words) -> {output_wav_path}")
    return output_wav_path, est_dur, word_timestamps


def normalize_audio_lufs(
    input_wav_path: str,
    output_wav_path: str,
    target_lufs: float = -14.0,
    sample_rate: int = 24000,
) -> str:
    """
    Normalize narration audio loudness cleanly to target LUFS (default: -14 LUFS)
    via FFmpeg loudnorm so voiceover cuts cleanly through ducked game SFX.
    """
    os.makedirs(os.path.dirname(os.path.abspath(output_wav_path)), exist_ok=True)
    cmd = [
        FFMPEG_BIN,
        "-y",
        "-i",
        input_wav_path,
        "-af",
        f"loudnorm=I={target_lufs}:LRA=7:TP=-1.5",
        "-ar",
        str(sample_rate),
        "-ac",
        "1",
        output_wav_path,
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return output_wav_path
    except Exception as exc:
        print(f"[tts_client:normalize_warning] loudnorm failed ({exc}); copying original.")
        import shutil
        shutil.copy2(input_wav_path, output_wav_path)
        return output_wav_path


def align_beat_words_whisper(
    wav_path: str,
    reference_line: str,
) -> List[Dict[str, Any]]:
    """
    Run local faster-whisper on a synthesized beat WAV to extract precise,
    sample-accurate word timestamps for the cloned voice.
    """
    model_size = select_safe_whisper_model()
    try:
        whisper_model = get_whisper_model(model_size)
        audio_pcm = load_audio_pcm(wav_path)
        segments, _ = whisper_model.transcribe(
            audio_pcm,
            word_timestamps=True,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        words: List[Dict[str, Any]] = []
        for seg in segments:
            if seg.words:
                for w in seg.words:
                    clean_w = w.word.strip()
                    if clean_w:
                        words.append(
                            {
                                "word": clean_w,
                                "start": round(float(w.start), 3),
                                "end": round(float(w.end), 3),
                            }
                        )
        if words:
            return words
    except Exception as exc:
        print(f"[tts_client:align_warning] Whisper alignment failed ({exc}); falling back to proportional timing.")

    # Fallback to proportional timestamps based on actual audio duration
    probe = probe_media(wav_path)
    dur = float(probe.get("duration", 2.0))
    tokens = [t.strip() for t in reference_line.split() if t.strip()]
    step = dur / max(1, len(tokens))
    return [
        {
            "word": t,
            "start": round(i * step, 2),
            "end": round((i + 1) * step, 2),
        }
        for i, t in enumerate(tokens)
    ]


def synthesize_story_beats(
    beats: List[Dict[str, Any]],
    out_dir: str,
    engine: str = "qwen3",
    ref_audio: Optional[str] = None,
    ref_text: Optional[str] = None,
    qwen_model: str = "1.7b",
    language: str = "English",
    voice: str = "af_heart",
    force_dry_run: bool = False,
    glossary_dict: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """
    Synthesize all story beats in one batch pass.

    For engine='qwen3':
      1. Launches qwen_clone_worker.py in an isolated subprocess with external venv Python.
      2. Synthesizes all beats in a single GPU pass (Qwen3-TTS loads only once per job).
      3. Subprocess exits and frees 100% of GPU VRAM.
      4. Aligns word-level timestamps with local Whisper.
      5. Normalizes loudness to ~ -14 LUFS via FFmpeg loudnorm.
    """
    os.makedirs(out_dir, exist_ok=True)
    if not beats:
        return []

    eff_engine = engine.lower().strip()
    if force_dry_run or eff_engine == "dry_run":
        print(f"[tts_client] Synthesizing {len(beats)} beats using dry-run engine.")
        results = []
        for idx, beat in enumerate(beats):
            b_id = beat.get("id", f"beat_{idx}")
            b_line = beat.get("line") or beat.get("text") or ""
            out_wav = os.path.join(out_dir, f"{b_id}.wav")
            wav_path, dur_sec, words = _generate_dry_run_voiceover(b_line, out_wav)
            if glossary_dict:
                words = apply_glossary(words, glossary_dict)
            item = dict(beat)
            item["ttsAudio"] = wav_path
            item["ttsDurationSec"] = dur_sec
            item["words"] = words
            results.append(item)
        return results

    if eff_engine == "qwen3":
        # Resolve reference audio: user provided or assets/voices/narrator.wav
        actual_ref_audio = ref_audio
        if not actual_ref_audio or not os.path.isfile(actual_ref_audio):
            if os.path.isfile(DEFAULT_VOICE_REF):
                actual_ref_audio = DEFAULT_VOICE_REF
                print(f"[tts_client:qwen3] Using default reference voice: {actual_ref_audio}")
            else:
                print(
                    "[tts_client:qwen3] No reference audio provided or found on disk. "
                    "Falling back to Kokoro/dry-run engine."
                )
                return synthesize_story_beats(
                    beats=beats,
                    out_dir=out_dir,
                    engine="kokoro",
                    voice=voice,
                    force_dry_run=force_dry_run,
                    glossary_dict=glossary_dict,
                )

        actual_ref_text = ref_text
        if not actual_ref_text and os.path.isfile(DEFAULT_VOICE_REF_TEXT):
            actual_ref_text = DEFAULT_VOICE_REF_TEXT

        # Map model name
        model_key = qwen_model.lower().strip()
        model_id = QWEN_MODEL_MAP.get(model_key, "Qwen/Qwen3-TTS-12Hz-1.7B-Base")

        # Write beats input JSON
        beats_json_path = os.path.join(out_dir, "beats_input.json")
        with open(beats_json_path, "w", encoding="utf-8") as f:
            json.dump(beats, f, indent=2)

        # Locate external venv Python
        qwen_python = resolve_qwen_python()
        if not os.path.isfile(qwen_python):
            print(f"[tts_client:qwen3:warning] Qwen Python not found ({qwen_python}). Trying system python.")
            qwen_python = sys.executable

        worker_script = os.path.join(os.path.dirname(__file__), "qwen_clone_worker.py")
        cmd = [
            qwen_python,
            worker_script,
            "--beats-json", beats_json_path,
            "--out-dir", out_dir,
            "--ref-audio", actual_ref_audio,
            "--model", model_id,
            "--language", language,
        ]
        if actual_ref_text:
            cmd.extend(["--ref-text", actual_ref_text])

        print(f"[tts_client:qwen3] Launching isolated voice clone worker: {cmd[0]} {cmd[1]}")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
            print(f"[tts_client:qwen3] Worker completed successfully. Output snippet:\n{proc.stdout[-300:].strip()}")
        except Exception as exc:
            print(f"[tts_client:qwen3:error] Voice cloning worker failed ({exc}). Falling back to Kokoro.")
            return synthesize_story_beats(
                beats=beats,
                out_dir=out_dir,
                engine="kokoro",
                voice=voice,
                force_dry_run=force_dry_run,
                glossary_dict=glossary_dict,
            )

        # Parse generated summary
        summary_path = os.path.join(out_dir, "qwen_synthesis_summary.json")
        synthesized_data: List[Dict[str, Any]] = []
        if os.path.isfile(summary_path):
            with open(summary_path, "r", encoding="utf-8") as f:
                synthesized_data = json.load(f)

        results: List[Dict[str, Any]] = []
        for idx, beat in enumerate(beats):
            b_id = beat.get("id", f"beat_{idx}")
            b_line = beat.get("line") or beat.get("text") or ""
            raw_wav = os.path.join(out_dir, f"{b_id}_raw.wav")
            norm_wav = os.path.join(out_dir, f"{b_id}.wav")

            if not os.path.isfile(raw_wav):
                # Search in summary
                matched = next((s for s in synthesized_data if s.get("id") == b_id), None)
                if matched and os.path.isfile(matched.get("wav_path", "")):
                    raw_wav = matched["wav_path"]

            if os.path.isfile(raw_wav):
                # 1. Loudness normalization to -14 LUFS
                normalize_audio_lufs(raw_wav, norm_wav, target_lufs=-14.0)
                probe = probe_media(norm_wav)
                dur_sec = float(probe.get("duration", 2.0))

                # 2. Whisper word-level alignment
                print(f"[tts_client:qwen3] Aligning word timestamps for {b_id} via Whisper...")
                words = align_beat_words_whisper(norm_wav, b_line)

                # 3. Apply glossary
                if glossary_dict:
                    words = apply_glossary(words, glossary_dict)

                item = dict(beat)
                item["ttsAudio"] = norm_wav
                item["ttsDurationSec"] = dur_sec
                item["words"] = words
                results.append(item)
            else:
                print(f"[tts_client:qwen3:warning] Raw WAV missing for {b_id}. Generating dry-run.")
                wav_path, dur_sec, words = _generate_dry_run_voiceover(b_line, norm_wav)
                item = dict(beat)
                item["ttsAudio"] = wav_path
                item["ttsDurationSec"] = dur_sec
                item["words"] = words
                results.append(item)

        return results

    # engine == "kokoro" fallback
    results = []
    for idx, beat in enumerate(beats):
        b_id = beat.get("id", f"beat_{idx}")
        b_line = beat.get("line") or beat.get("text") or ""
        out_wav = os.path.join(out_dir, f"{b_id}.wav")
        wav_path, dur_sec, words = generate_voiceover(
            text=b_line,
            output_wav_path=out_wav,
            voice=voice,
        )
        if glossary_dict:
            words = apply_glossary(words, glossary_dict)
        item = dict(beat)
        item["ttsAudio"] = wav_path
        item["ttsDurationSec"] = dur_sec
        item["words"] = words
        results.append(item)
    return results


def generate_voiceover(
    text: str,
    output_wav_path: Optional[str] = None,
    voice: str = "af_heart",
    speed: float = 1.0,
    service_url: Optional[str] = None,
    force_dry_run: bool = False,
) -> Tuple[str, float, List[Dict[str, Any]]]:
    """
    Generates single-line speech audio with word-level timestamps.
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

    if force_dry_run:
        return _generate_dry_run_voiceover(clean_text, output_wav_path, speed=speed)

    endpoint = service_url or DEFAULT_KOKORO_URL

    # Attempt Kokoro-FastAPI service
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
                with open(output_wav_path, "wb") as f:
                    f.write(data_bytes)
                probe = probe_media(output_wav_path)
                dur = float(probe.get("duration", 2.0))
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

    return _generate_dry_run_voiceover(clean_text, output_wav_path, speed=speed)
