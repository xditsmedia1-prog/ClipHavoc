#!/usr/bin/env python3
"""
scripts/hinglish_bakeoff.py

Standalone Hinglish STT Bake-Off Benchmark for ClipHavoc.

Compares local and optional cloud speech-to-text pipelines on real gaming audio:
  1. Baseline: Systran faster-whisper (small/base) + 5-layer hinglish_captions.py pipeline
  2. Oriserve Direct Hinglish (Local CTranslate2): e.g. abhayhadez/anchor-hinglish-apex-ct2
     or Hub84/faster-whisper-hinglish-prime, tested with BOTH language="hi" AND language="en"
     plus vad_filter=True to measure Romanized Hinglish behavior and word-timestamp drift
  3. Optional Gemini 3.5 Transcribe (--include-gemini when GEMINI_API_KEY is set):
     uses VERBATIM + wordTimestamp=True (custom_vocabulary omitted because the Gemini API
     disallows combining custom vocabulary biasing with word-level timestamps)

Measures:
  - Runtime (wall-clock seconds)
  - Peak GPU VRAM (sampled via nvidia-smi in MB)
  - Silent-gap hallucination count (waveform RMS silence intervals + phantom artifacts)
  - Word-timestamp coverage & drift (valid timestamps %, active speech coverage %, drift vs baseline)
  - Exact Hinglish transcript output

Also prints the architecture evaluation for adapting workflow/core/hinglish_captions.py
to pluggable Hugging Face CTranslate2 repos and bypassing layers (a)-(b).
"""

import argparse
import gc
import glob
import json
import logging
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from typing import Any, Dict, List, Optional, Tuple

import dotenv
import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"))
if not os.environ.get("HF_HOME") and os.path.isdir(r"D:\ai-cache\huggingface"):
    os.environ["HF_HOME"] = r"D:\ai-cache\huggingface"

from workflow.core.hinglish_captions import (
    _is_cuda_whisper_ready,
    apply_glossary,
    load_permanent_glossary,
    process_hinglish_captions,
    sanitize_caption_text,
    verify_whisper_model_cache,
)
from workflow.media_utils import load_audio_pcm, probe_media, register_nvidia_dlls

logger = logging.getLogger("hinglish_bakeoff")

STOCK_WHISPER_SIZES = {
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large-v1",
    "large-v2",
    "large-v3",
    "large",
    "turbo",
    "distil-large-v3",
}

DEFAULT_ORISERVE_MODEL = "abhayhadez/anchor-hinglish-apex-ct2"

PHANTOM_PHRASES = (
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "like and subscribe",
    "subtitles by",
    "[music]",
    "[applause]",
    "[laughter]",
)


class _VramMonitor:
    """Poll `nvidia-smi` memory.used during inference to capture real CUDA peak VRAM."""

    def __init__(self, interval_sec: float = 0.05) -> None:
        self.interval_sec = interval_sec
        self.baseline_mb: Optional[float] = self._query_mb()
        self.peak_mb: Optional[float] = self.baseline_mb
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _query_mb() -> Optional[float]:
        if not shutil.which("nvidia-smi"):
            return None
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if res.returncode == 0 and res.stdout.strip():
                vals = [float(line.strip()) for line in res.stdout.strip().splitlines() if line.strip()]
                if vals:
                    return vals[0]
        except Exception as exc:
            logger.debug("nvidia-smi query failed: %s", exc)
        return None

    def __enter__(self) -> "_VramMonitor":
        if self.baseline_mb is not None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            val = self._query_mb()
            if val is not None and (self.peak_mb is None or val > self.peak_mb):
                self.peak_mb = val
            self._stop.wait(self.interval_sec)

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        final = self._query_mb()
        if final is not None and (self.peak_mb is None or final > self.peak_mb):
            self.peak_mb = final

    @property
    def delta_mb(self) -> Optional[float]:
        if self.peak_mb is None or self.baseline_mb is None:
            return None
        return max(0.0, self.peak_mb - self.baseline_mb)


def _discover_default_inputs(repo_root: str) -> Tuple[List[str], List[str]]:
    """
    Look for Mythpat Reel 1 & Reel 2 audio/video slices first; if absent, fall back cleanly
    to any existing local Mythpat/gaming clip in `output/`.
    """
    notes: List[str] = []
    exts = (".wav", ".mp3", ".m4a", ".webm", ".mp4", ".mkv")

    reel_matches: List[str] = []
    for pat in (
        os.path.join(repo_root, "output", "**", "*mythpat*reel*1*"),
        os.path.join(repo_root, "output", "**", "*mythpat*reel*2*"),
        os.path.join(repo_root, "output", "**", "*reel*1*"),
        os.path.join(repo_root, "output", "**", "*reel*2*"),
    ):
        for hit in sorted(glob.glob(pat, recursive=True)):
            if os.path.isfile(hit) and hit.lower().endswith(exts) and hit not in reel_matches:
                reel_matches.append(hit)

    if reel_matches:
        return reel_matches, notes

    notes.append("Mythpat Reel 1 & Reel 2 slices not present under output/; using available local Mythpat clip(s).")
    fallbacks: List[str] = []
    mythpat_default = os.path.join(repo_root, "output", "shorts", "mythpat_reel4_gadha_sneak.mp4")
    if os.path.isfile(mythpat_default):
        fallbacks.append(mythpat_default)
    for hit in sorted(glob.glob(os.path.join(repo_root, "output", "**", "*mythpat*"), recursive=True)):
        if os.path.isfile(hit) and hit.lower().endswith(exts) and hit not in fallbacks:
            fallbacks.append(hit)
    if not fallbacks:
        for hit in sorted(glob.glob(os.path.join(repo_root, "output", "shorts", "*.mp4"))):
            if os.path.isfile(hit):
                fallbacks.append(hit)
                break
    return fallbacks, notes


def _detect_silent_gaps_and_active_speech(
    pcm: np.ndarray,
    sample_rate: int = 16000,
    frame_ms: int = 25,
    min_gap_sec: float = 0.50,
) -> Tuple[List[Tuple[float, float]], float]:
    """
    Compute waveform RMS silence intervals directly from 16kHz PCM so hallucination counts
    are independent of any STT model's internal VAD.
    """
    if len(pcm) == 0:
        return [], 0.0

    hop = max(1, int(sample_rate * frame_ms / 1000))
    frame_sec = hop / float(sample_rate)
    n_frames = max(1, len(pcm) // hop)
    trimmed = pcm[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(trimmed.astype(np.float64) ** 2, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms)

    p85 = float(np.percentile(db, 85)) if len(db) else -20.0
    silence_thresh_db = max(-48.0, min(-34.0, p85 - 22.0))
    is_silent = db < silence_thresh_db

    silent_gaps: List[Tuple[float, float]] = []
    gap_start_idx: Optional[int] = None
    for idx, silent in enumerate(is_silent):
        if silent and gap_start_idx is None:
            gap_start_idx = idx
        elif not silent and gap_start_idx is not None:
            g0 = gap_start_idx * frame_sec
            g1 = idx * frame_sec
            if (g1 - g0) >= min_gap_sec:
                silent_gaps.append((g0, g1))
            gap_start_idx = None
    if gap_start_idx is not None:
        g0 = gap_start_idx * frame_sec
        g1 = len(is_silent) * frame_sec
        if (g1 - g0) >= min_gap_sec:
            silent_gaps.append((g0, g1))

    active_speech_sec = float(np.sum(~is_silent)) * frame_sec
    return silent_gaps, active_speech_sec


def _merge_intervals(intervals: List[Tuple[float, float]]) -> float:
    if not intervals:
        return 0.0
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals)
    total = 0.0
    cur_s, cur_e = ordered[0]
    for s, e in ordered[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def _compute_metrics(
    words: List[Dict[str, Any]],
    audio_dur: float,
    silent_gaps: List[Tuple[float, float]],
    active_speech_sec: float,
    baseline_words: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute silent-gap hallucinations, word-timestamp coverage, and drift vs baseline."""
    valid_count = 0
    zero_dur_count = 0
    prev_start = -1.0
    word_intervals: List[Tuple[float, float]] = []
    hallucinations = 0
    edge_tol = 0.15

    tokens_lower: List[str] = []
    for w in words:
        s = float(w.get("start", 0.0))
        e = float(w.get("end", 0.0))
        tok = str(w.get("word") if w.get("word") is not None else w.get("text") or "").strip()
        tokens_lower.append(tok.lower())

        if e <= s + 1e-4:
            zero_dur_count += 1
        if 0.0 <= s < e <= (audio_dur + 0.35) and s >= (prev_start - 0.05):
            valid_count += 1
        prev_start = max(prev_start, s)

        cs = max(0.0, s)
        ce = min(audio_dur, e)
        if ce > cs:
            word_intervals.append((cs, ce))

        mid = 0.5 * (s + e)
        for g0, g1 in silent_gaps:
            if (g1 - g0) >= 0.50 and (g0 + edge_tol) <= mid <= (g1 - edge_tol):
                hallucinations += 1
                break

    joined_lower = " ".join(tokens_lower)
    for phantom in PHANTOM_PHRASES:
        if phantom in joined_lower:
            hallucinations += 1

    # Repetition loop check (>= 4 identical consecutive tokens)
    run_len = 1
    for i in range(1, len(tokens_lower)):
        if tokens_lower[i] and tokens_lower[i] == tokens_lower[i - 1]:
            run_len += 1
            if run_len == 4:
                hallucinations += 1
        else:
            run_len = 1

    total_words = len(words)
    valid_ts_pct = (100.0 * valid_count / total_words) if total_words else 0.0
    covered_sec = _merge_intervals(word_intervals)
    speech_cov_pct = min(100.0, (100.0 * covered_sec / max(0.2, active_speech_sec))) if total_words else 0.0

    # Estimate boundary/progression drift vs baseline (start delta + end delta + proportional mid shift)
    drift_str = "ref"
    if baseline_words is not None:
        if words and baseline_words:
            start_diff_ms = (float(words[0]["start"]) - float(baseline_words[0]["start"])) * 1000.0
            end_diff_ms = (float(words[-1]["end"]) - float(baseline_words[-1]["end"])) * 1000.0
            m = min(len(words), len(baseline_words))
            # Compare quantized timeline midpoints across equal quantiles
            quant_diffs = []
            for k in range(min(10, m)):
                i_cur = int(round(k * (len(words) - 1) / max(1, min(10, m) - 1))) if len(words) > 1 else 0
                i_ref = int(round(k * (len(baseline_words) - 1) / max(1, min(10, m) - 1))) if len(baseline_words) > 1 else 0
                mid_cur = 0.5 * (float(words[i_cur]["start"]) + float(words[i_cur]["end"]))
                mid_ref = 0.5 * (float(baseline_words[i_ref]["start"]) + float(baseline_words[i_ref]["end"]))
                quant_diffs.append(abs(mid_cur - mid_ref) * 1000.0)
            med_shift_ms = statistics.median(quant_diffs) if quant_diffs else 0.0
            drift_str = f"s{start_diff_ms:+.0f}ms / e{end_diff_ms:+.0f}ms (med {med_shift_ms:.0f}ms)"
        else:
            drift_str = "n/a (empty)"

    return {
        "word_count": total_words,
        "valid_ts_pct": round(valid_ts_pct, 1),
        "speech_cov_pct": round(speech_cov_pct, 1),
        "zero_dur_tokens": zero_dur_count,
        "hallucination_count": hallucinations,
        "drift": drift_str,
        "devanagari_chars": len(re.findall(r"[\u0900-\u097F]", " ".join(
            str(w.get("word") if w.get("word") is not None else w.get("text") or "") for w in words
        ))),
    }


def _resolve_model_target(model_spec: str) -> Tuple[str, bool]:
    """
    Resolve either an offline cached stock Systran model snapshot, an explicit local CT2 dir,
    or a Hugging Face repo ID (owner/repo). Returns (target_or_path, local_only_hint).
    """
    if os.path.isdir(model_spec):
        return model_spec, True
    if model_spec in STOCK_WHISPER_SIZES:
        ok, snap_path, _ = verify_whisper_model_cache(model_spec)
        if ok and snap_path:
            return snap_path, True
        return model_spec, False
    return model_spec, False


def _select_compute_type(
    model_target: str,
    device: str,
    is_stock_whisper: bool,
    compute_type_override: Optional[str] = None,
) -> str:
    if device != "cuda":
        return "int8"
    if compute_type_override:
        return compute_type_override
    if not is_stock_whisper:
        return "default"
    return "float16"


def _run_faster_whisper_track(
    label: str,
    model_spec: str,
    audio_pcm: np.ndarray,
    audio_dur: float,
    silent_gaps: List[Tuple[float, float]],
    active_speech_sec: float,
    device: str,
    language: str,
    baseline_words: Optional[List[Dict[str, Any]]] = None,
    postprocess: str = "passthrough",
    use_ai_repair: bool = False,
    vad_filter: bool = True,
    compute_type_override: Optional[str] = None,
) -> Dict[str, Any]:
    from faster_whisper import WhisperModel

    resolved_target, local_only = _resolve_model_target(model_spec)
    is_stock = model_spec in STOCK_WHISPER_SIZES
    compute_type = _select_compute_type(
        resolved_target,
        device,
        is_stock_whisper=is_stock,
        compute_type_override=compute_type_override,
    )
    glossary = load_permanent_glossary()

    with _VramMonitor() as vm:
        t_load0 = time.perf_counter()
        try:
            model = WhisperModel(
                resolved_target,
                device=device,
                compute_type=compute_type,
                local_files_only=local_only,
            )
        except Exception:
            if local_only:
                model = WhisperModel(resolved_target, device=device, compute_type=compute_type, local_files_only=False)
            else:
                raise
        load_elapsed = time.perf_counter() - t_load0

        t0 = time.perf_counter()
        try:
            tx_kwargs: Dict[str, Any] = {
                "language": language,
                "word_timestamps": True,
                "vad_filter": vad_filter,
                "condition_on_previous_text": False,
                "beam_size": 5,
            }
            if postprocess == "baseline" and language == "hi":
                tx_kwargs["initial_prompt"] = "नमस्ते भाई, पुलिस आ गई! GTA 6 gameplay, ruko chalo."

            segs, info = model.transcribe(audio_pcm, **tx_kwargs)
            raw_words: List[Dict[str, Any]] = []
            for seg in segs:
                if getattr(seg, "words", None):
                    for w in seg.words:
                        tok = str(w.word or "").strip()
                        if tok:
                            raw_words.append(
                                {
                                    "word": tok,
                                    "start": round(float(w.start), 3),
                                    "end": round(float(w.end), 3),
                                    "probability": round(float(getattr(w, "probability", 1.0)), 3),
                                }
                            )
                elif getattr(seg, "text", "").strip():
                    raw_words.append(
                        {
                            "word": seg.text.strip(),
                            "start": round(float(seg.start), 3),
                            "end": round(float(seg.end), 3),
                            "probability": 1.0,
                        }
                    )

            if postprocess == "baseline":
                final_words = process_hinglish_captions(
                    raw_words,
                    glossary_dict=glossary,
                    use_ai_repair=use_ai_repair,
                )
            else:
                # Direct Hinglish passthrough: bypass layers (a)-(b), run glossary + sanitizer only
                glossed = apply_glossary(raw_words, glossary_dict=glossary)
                final_words = []
                for w in glossed:
                    clean_tok = sanitize_caption_text(str(w.get("word") or ""))
                    if clean_tok:
                        item = dict(w)
                        item["word"] = clean_tok
                        final_words.append(item)
            elapsed = time.perf_counter() - t0
        finally:
            del model
            gc.collect()

    metrics = _compute_metrics(final_words, audio_dur, silent_gaps, active_speech_sec, baseline_words=baseline_words)
    raw_text = " ".join(str(w.get("word") or "") for w in raw_words).strip()
    final_text = " ".join(str(w.get("word") or "") for w in final_words).strip()

    return {
        "track": label,
        "model": model_spec,
        "language": language,
        "detected_lang": f"{getattr(info, 'language', language)} ({getattr(info, 'language_probability', 0.0):.2f})",
        "compute_type": compute_type,
        "load_sec": round(load_elapsed, 2),
        "runtime_sec": round(elapsed, 2),
        "peak_vram_mb": round(vm.peak_mb, 1) if vm.peak_mb is not None else None,
        "delta_vram_mb": round(vm.delta_mb, 1) if vm.delta_mb is not None else None,
        "raw_text": raw_text,
        "text": final_text,
        "words": final_words,
        **metrics,
    }


def _run_tara_track(
    model_spec: str,
    audio_pcm: np.ndarray,
    audio_dur: float,
    silent_gaps: List[Tuple[float, float]],
    active_speech_sec: float,
    device: str,
    baseline_words: Optional[List[Dict[str, Any]]] = None,
    use_ai_repair: bool = False,
) -> Dict[str, Any]:
    """
    Benchmark Trelis/tara (Apache-2.0) either from a local converted CTranslate2
    directory or via Hugging Face Transformers ASR pipeline.
    """
    if os.path.isdir(model_spec) and os.path.isfile(os.path.join(model_spec, "model.bin")):
        return _run_faster_whisper_track(
            label="Trelis Tara (Apache-2.0, CT2)",
            model_spec=model_spec,
            audio_pcm=audio_pcm,
            audio_dur=audio_dur,
            silent_gaps=silent_gaps,
            active_speech_sec=active_speech_sec,
            device=device,
            language="hi",
            baseline_words=baseline_words,
            postprocess="baseline",
            use_ai_repair=use_ai_repair,
            vad_filter=True,
            compute_type_override="int8_float16" if device == "cuda" else "int8",
        )

    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor, pipeline

    glossary = load_permanent_glossary()
    torch_dtype = torch.float16 if device == "cuda" and torch.cuda.is_available() else torch.float32
    dev_arg: Any = 0 if (device == "cuda" and torch.cuda.is_available()) else -1

    with _VramMonitor() as vm:
        t_load0 = time.perf_counter()
        processor = AutoProcessor.from_pretrained(model_spec)
        model = AutoModelForSpeechSeq2Seq.from_pretrained(
            model_spec,
            torch_dtype=torch_dtype,
            low_cpu_mem_usage=True,
        )
        if dev_arg == 0:
            model = model.to("cuda")
        asr_pipe = pipeline(
            "automatic-speech-recognition",
            model=model,
            tokenizer=processor.tokenizer,
            feature_extractor=processor.feature_extractor,
            torch_dtype=torch_dtype,
            device=dev_arg,
        )
        load_elapsed = time.perf_counter() - t_load0

        t0 = time.perf_counter()
        try:
            try:
                out = asr_pipe(
                    {"array": audio_pcm, "sampling_rate": 16000},
                    return_timestamps="word",
                    generate_kwargs={"language": "hi", "task": "transcribe"},
                )
            except Exception:
                out = asr_pipe(
                    {"array": audio_pcm, "sampling_rate": 16000},
                    return_timestamps=True,
                    generate_kwargs={"language": "hi", "task": "transcribe"},
                )

            raw_words: List[Dict[str, Any]] = []
            chunks = out.get("chunks") or []
            for ch in chunks:
                txt = str(ch.get("text") or "").strip()
                ts = ch.get("timestamp") or (0.0, audio_dur)
                s_val = float(ts[0] if ts and ts[0] is not None else 0.0)
                e_val = float(ts[1] if ts and len(ts) > 1 and ts[1] is not None else min(audio_dur, s_val + 0.35))
                sub_tokens = txt.split()
                if not sub_tokens:
                    continue
                if len(sub_tokens) == 1:
                    raw_words.append({"word": sub_tokens[0], "start": round(s_val, 3), "end": round(max(s_val + 0.05, e_val), 3)})
                else:
                    step = max(0.08, (e_val - s_val) / len(sub_tokens))
                    for idx, st in enumerate(sub_tokens):
                        ws = s_val + idx * step
                        we = min(e_val, ws + step) if e_val > ws else ws + step
                        raw_words.append({"word": st, "start": round(ws, 3), "end": round(max(ws + 0.05, we), 3)})

            if not raw_words and out.get("text"):
                toks = str(out["text"]).strip().split()
                step = audio_dur / max(1, len(toks))
                for idx, st in enumerate(toks):
                    ws = idx * step
                    raw_words.append({"word": st, "start": round(ws, 3), "end": round(ws + step, 3)})

            final_words = process_hinglish_captions(
                raw_words,
                glossary_dict=glossary,
                use_ai_repair=use_ai_repair,
                route="hinglish",
            )
            elapsed = time.perf_counter() - t0
        finally:
            del asr_pipe, model
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    metrics = _compute_metrics(final_words, audio_dur, silent_gaps, active_speech_sec, baseline_words=baseline_words)
    return {
        "track": "Trelis Tara (Apache-2.0)",
        "model": model_spec,
        "language": "hi",
        "detected_lang": "hi (tara)",
        "compute_type": str(torch_dtype).replace("torch.", ""),
        "load_sec": round(load_elapsed, 2),
        "runtime_sec": round(elapsed, 2),
        "peak_vram_mb": round(vm.peak_mb, 1) if vm.peak_mb is not None else None,
        "delta_vram_mb": round(vm.delta_mb, 1) if vm.delta_mb is not None else None,
        "raw_text": " ".join(str(w.get("word") or "") for w in raw_words).strip(),
        "text": " ".join(str(w.get("word") or "") for w in final_words).strip(),
        "words": final_words,
        **metrics,
    }


def _parse_gemini_offset(val: Any) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val or "0").strip()
    if s.endswith("s"):
        s = s[:-1]
    try:
        return float(s)
    except ValueError:
        return 0.0


def _run_gemini_transcribe_track(
    wav_path: str,
    api_key: str,
    audio_dur: float,
    silent_gaps: List[Tuple[float, float]],
    active_speech_sec: float,
    baseline_words: Optional[List[Dict[str, Any]]] = None,
    model_name: str = "gemini-3.5-transcribe",
) -> Dict[str, Any]:
    """
    Upload 16kHz mono WAV via Gemini Files API and run `gemini-3.5-transcribe` with
    VERBATIM mode + `wordTimestamp: True` (no `custom_vocabulary`, which is mutually exclusive
    with word-level timestamps in Gemini Transcribe).
    """
    t0 = time.perf_counter()
    file_size = os.path.getsize(wav_path)
    file_name: Optional[str] = None
    try:
        # 1. Start resumable upload session
        start_req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/upload/v1beta/files",
            data=json.dumps({"file": {"display_name": os.path.basename(wav_path)}}).encode("utf-8"),
            headers={
                "x-goog-api-key": api_key,
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(file_size),
                "X-Goog-Upload-Header-Content-Type": "audio/wav",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(start_req, timeout=30) as resp:
            upload_url = resp.headers.get("X-Goog-Upload-URL") or resp.headers.get("x-goog-upload-url")
        if not upload_url:
            raise RuntimeError("Gemini Files API did not return X-Goog-Upload-URL")

        with open(wav_path, "rb") as f:
            audio_bytes = f.read()

        up_req = urllib.request.Request(
            upload_url,
            data=audio_bytes,
            headers={
                "Content-Length": str(len(audio_bytes)),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            method="POST",
        )
        with urllib.request.urlopen(up_req, timeout=60) as resp:
            up_data = json.loads(resp.read().decode("utf-8"))
        file_obj = up_data.get("file") or up_data
        file_uri = file_obj.get("uri")
        file_name = file_obj.get("name")

        # 2. Poll until ACTIVE if needed
        deadline = time.time() + 45.0
        while file_obj.get("state") == "PROCESSING" and time.time() < deadline and file_name:
            time.sleep(1.0)
            chk_req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/{file_name}",
                headers={"x-goog-api-key": api_key},
                method="GET",
            )
            with urllib.request.urlopen(chk_req, timeout=20) as resp:
                file_obj = json.loads(resp.read().decode("utf-8"))

        # 3. Call gemini-3.5-transcribe with VERBATIM + wordTimestamp=True
        # Note: custom_vocabulary cannot be combined with wordTimestamp=True (API returns 400).
        payload = {
            "contents": [
                {
                    "parts": [
                        {"fileData": {"fileUri": file_uri, "mimeType": "audio/wav"}},
                    ]
                }
            ],
            "generationConfig": {
                "audioTranscriptionConfig": {
                    "wordTimestamp": True,
                    "mode": "VERBATIM",
                }
            },
        }
        gen_req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(gen_req, timeout=90) as resp:
            gen_data = json.loads(resp.read().decode("utf-8"))

        words: List[Dict[str, Any]] = []
        text_chunks: List[str] = []
        for cand in gen_data.get("candidates") or []:
            parts = ((cand.get("content") or {}).get("parts")) or []
            for part in parts:
                if part.get("text"):
                    text_chunks.append(str(part["text"]))
                atx = part.get("audioTranscription") or {}
                if atx.get("text") and not text_chunks:
                    text_chunks.append(str(atx["text"]))
                for w in atx.get("words") or []:
                    tok = str(w.get("word") or "").strip()
                    if tok:
                        words.append(
                            {
                                "word": tok,
                                "start": round(_parse_gemini_offset(w.get("startOffset")), 3),
                                "end": round(_parse_gemini_offset(w.get("endOffset")), 3),
                            }
                        )

        elapsed = time.perf_counter() - t0
        full_text = " ".join(text_chunks).strip() or " ".join(w["word"] for w in words).strip()
        metrics = _compute_metrics(words, audio_dur, silent_gaps, active_speech_sec, baseline_words=baseline_words)
        return {
            "track": "Gemini 3.5 Transcribe (Cloud)",
            "model": model_name,
            "language": "auto (VERBATIM, wordTimestamp=True, no custom_vocabulary)",
            "detected_lang": "cloud",
            "compute_type": "cloud-api",
            "runtime_sec": round(elapsed, 2),
            "peak_vram_mb": None,
            "delta_vram_mb": None,
            "raw_text": full_text,
            "text": full_text,
            "words": words,
            **metrics,
        }
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        return {
            "track": "Gemini 3.5 Transcribe (Cloud)",
            "model": model_name,
            "language": "auto",
            "runtime_sec": round(time.perf_counter() - t0, 2),
            "peak_vram_mb": None,
            "delta_vram_mb": None,
            "hallucination_count": "-",
            "valid_ts_pct": "-",
            "speech_cov_pct": "-",
            "drift": "-",
            "error": f"HTTP {exc.code}: {body}",
            "text": f"[ERROR HTTP {exc.code}] {body}",
            "words": [],
        }
    finally:
        if file_name:
            try:
                del_req = urllib.request.Request(
                    f"https://generativelanguage.googleapis.com/v1beta/{file_name}",
                    headers={"x-goog-api-key": api_key},
                    method="DELETE",
                )
                urllib.request.urlopen(del_req, timeout=15).close()
            except Exception as exc:
                logger.debug("Gemini temporary uploaded file delete failed: %s", exc)


def _write_pcm_wav(pcm: np.ndarray, out_wav: str, sample_rate: int = 16000) -> None:
    clipped = np.clip(pcm, -1.0, 1.0)
    int16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(int16.tobytes())


def _md_escape(text: str, max_len: int = 180) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip().replace("|", "\\|")
    if max_len > 0 and len(s) > max_len:
        return s[: max_len - 3] + "..."
    return s


def _build_markdown_report(
    clip_path: str,
    audio_dur: float,
    active_speech_sec: float,
    silent_gaps: List[Tuple[float, float]],
    rows: List[Dict[str, Any]],
    notes: List[str],
) -> str:
    lines: List[str] = [
        f"### Hinglish STT Bake-Off: `{os.path.basename(clip_path)}`",
        "",
        f"- **Source:** `{clip_path}`",
        f"- **Audio Window:** `{audio_dur:.2f}s` | **Active Speech (RMS):** `{active_speech_sec:.2f}s` | **Measured Silent Gaps (>=0.50s):** `{len(silent_gaps)}`",
    ]
    for n in notes:
        lines.append(f"- **Note:** {n}")
    lines.extend(
        [
            "",
            "| Track | Model / Mode | Lang (`vad_filter=True`) | Runtime | Peak / Delta VRAM | Silent-Gap Hallucinations | Word TS Valid / Coverage | Drift vs Baseline | Exact Hinglish Text |",
            "| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- | :--- |",
        ]
    )
    for r in rows:
        vram = f"{r['peak_vram_mb']} MB (+{r['delta_vram_mb']} MB)" if r.get("peak_vram_mb") is not None else "n/a (CPU/Cloud)"
        cov = (
            f"{r['valid_ts_pct']}% valid / {r['speech_cov_pct']}% speech ({r.get('word_count', 0)}w)"
            if isinstance(r.get("valid_ts_pct"), (int, float))
            else str(r.get("valid_ts_pct", "-"))
        )
        rt_str = f"{r['runtime_sec']}s (load {r['load_sec']}s)" if "load_sec" in r else f"{r['runtime_sec']}s"
        lines.append(
            f"| {r['track']} | `{r['model']}` (`{r.get('compute_type', '-')}`) | `{r['language']}` | "
            f"{rt_str} | {vram} | {r.get('hallucination_count', '-')} | "
            f"{cov} | {r.get('drift', '-')} | {_md_escape(r.get('text', ''), max_len=240)} |"
        )

    lines.extend(["", "#### Full Verbatim Outputs", ""])
    for r in rows:
        lines.append(f"**{r['track']}** (`{r['model']}`, `language={r['language']}`, Devanagari chars={r.get('devanagari_chars', 0)}):")
        lines.append(f"> {r.get('text') or '(empty)'}")
        lines.append("")

    lines.extend(
        [
            "#### Architecture Evaluation: Adapting `workflow/core/hinglish_captions.py`",
            "",
            "1. **Pluggable Hugging Face CTranslate2 Repos:** `verify_whisper_model_cache(model_size)` currently assumes stock Systran naming (`models--Systran--faster-whisper-{model_size}`). To support pluggable Hugging Face CT2 models cleanly:",
            "   - Accept `owner/repo` IDs alongside short aliases by mapping `/` -> `--` (`models--{owner}--{repo}`) when resolving Hugging Face cache snapshots.",
            "   - Inspect `config.json` / model metadata (e.g., `int8` / `int8_float16` quantized CT2 exports such as `abhayhadez/anchor-hinglish-apex-ct2`) rather than forcing `float16`, and support optional download on explicit opt-in instead of rejecting valid cached `owner/repo` snapshots.",
            "2. **Bypassing Layers (a)–(b) for Direct Latin Hinglish Models:**",
            "   - Oriserve `Whisper-Hindi2Hinglish` fine-tunes emit Romanized Hinglish tokens directly when prompted with `language='hi'`, whereas `hinglish_captions.py` Stages (a)–(b) are optimized to transliterate Devanagari tokens and repair Devanagari-induced artifacts (`ENAPISI`, `PULISA`).",
            "   - Add a `direct_hinglish: bool = False` (or script-check) mode to `process_hinglish_captions()`: keep Stage (c) `apply_glossary()`, Stage (d) conservative AI spelling repair (with the same 6 validators), and Stage (e) hard sanitizer + `snap_clean_end()` + `trim_leading_dead_air()`, while gating Stage (a)–(b) only onto stray tokens containing Devanagari (`\\u0900-\\u097F`).",
            "3. **Gemini 3.5 Transcribe Trade-off:** Enabling `wordTimestamp=True` (`mode='VERBATIM'`) provides word offsets but **cannot be combined with `custom_vocabulary` biasing** in the same request, requiring downstream Stage (c) `apply_glossary()` to enforce gaming terms (`BGMI`, `Mythpat`, `Clutch`) afterward.",
        ]
    )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark Baseline vs Oriserve Hindi2Hinglish vs Gemini 3.5 Transcribe")
    parser.add_argument("--input", "-i", nargs="+", default=None, help="Local audio/video clip path(s)")
    parser.add_argument("--baseline-model", default="small", help="Stock faster-whisper size (default: small, falls back to base if needed)")
    parser.add_argument(
        "--oriserve-model",
        default=DEFAULT_ORISERVE_MODEL,
        help=f"Oriserve CTranslate2 Hugging Face repo or local dir (default: {DEFAULT_ORISERVE_MODEL})",
    )
    parser.add_argument("--large-model", default="large-v3", help="Stock large Whisper size for int8_float16 track (default: large-v3)")
    parser.add_argument("--skip-large-v3", action="store_true", help="Skip the large-v3 (int8_float16, lang=hi, speech_filter=False) track")
    parser.add_argument("--skip-oriserve", action="store_true", help="Skip downloading/running the Oriserve CTranslate2 model")
    parser.add_argument("--include-tara", action="store_true", help="Also benchmark Trelis/tara (Apache-2.0) when requested")
    parser.add_argument("--tara-model", default="Trelis/tara", help="Trelis/tara Hugging Face repo or local converted CT2 dir (default: Trelis/tara)")
    parser.add_argument("--include-gemini", action="store_true", help="Also benchmark gemini-3.5-transcribe (requires GEMINI_API_KEY)")
    parser.add_argument("--with-ai-repair", action="store_true", help="Enable Stage (d) LLM spelling repair in Baseline track")
    parser.add_argument("--max-sec", type=float, default=60.0, help="Max duration in seconds to benchmark per clip (default: 60)")
    parser.add_argument("--json-out", default="", help="Optional JSON report path")
    args = parser.parse_args(argv)

    register_nvidia_dlls()
    device = "cuda" if _is_cuda_whisper_ready() else "cpu"
    print(f"[bakeoff] Device={device.upper()} | HF_HOME={os.environ.get('HF_HOME', '(default)')}")

    notes: List[str] = []
    if args.input:
        inputs = args.input
    else:
        inputs, disc_notes = _discover_default_inputs(_REPO_ROOT)
        notes.extend(disc_notes)

    if not inputs:
        print("[bakeoff] ERROR: No local audio/video inputs found. Pass --input <clip.mp4|audio.wav>.", file=sys.stderr)
        return 1

    baseline_model = args.baseline_model
    ok_base, _, _ = verify_whisper_model_cache(baseline_model)
    if not ok_base and baseline_model == "small":
        ok_b, _, _ = verify_whisper_model_cache("base")
        if ok_b:
            notes.append("Baseline 'small' not cached locally; fell back to cached 'base'.")
            baseline_model = "base"

    all_reports: List[Dict[str, Any]] = []
    markdown_blocks: List[str] = []

    for clip_path in inputs:
        if not os.path.isfile(clip_path):
            print(f"[bakeoff] WARNING: Missing input {clip_path}, skipping.")
            continue

        info = probe_media(clip_path)
        dur = min(float(info.get("duration") or args.max_sec), float(args.max_sec))
        pcm = load_audio_pcm(clip_path, sample_rate=16000, start_sec=0.0, duration_sec=dur, speech_filter=False)
        actual_dur = len(pcm) / 16000.0
        silent_gaps, active_speech_sec = _detect_silent_gaps_and_active_speech(pcm, sample_rate=16000)

        rows: List[Dict[str, Any]] = []

        # 1. Baseline faster-whisper + 5-layer hinglish_captions
        base_res = _run_faster_whisper_track(
            label="Baseline (5-layer Hinglish)",
            model_spec=baseline_model,
            audio_pcm=pcm,
            audio_dur=actual_dur,
            silent_gaps=silent_gaps,
            active_speech_sec=active_speech_sec,
            device=device,
            language="hi",
            baseline_words=None,
            postprocess="baseline",
            use_ai_repair=args.with_ai_repair,
            vad_filter=True,
        )
        rows.append(base_res)
        baseline_words = base_res.get("words") or []

        # 2. large-v3 (int8_float16, lang=hi, speech_filter=False)
        if not args.skip_large_v3:
            try:
                large_res = _run_faster_whisper_track(
                    label="large-v3 (int8_float16, lang=hi, speech_filter=False)",
                    model_spec=args.large_model,
                    audio_pcm=pcm,
                    audio_dur=actual_dur,
                    silent_gaps=silent_gaps,
                    active_speech_sec=active_speech_sec,
                    device=device,
                    language="hi",
                    baseline_words=baseline_words,
                    postprocess="baseline",
                    use_ai_repair=args.with_ai_repair,
                    vad_filter=True,
                    compute_type_override="int8_float16" if device == "cuda" else "int8",
                )
            except Exception as exc:
                large_res = {
                    "track": "large-v3 (int8_float16, lang=hi, speech_filter=False)",
                    "model": args.large_model,
                    "language": "hi",
                    "compute_type": "err",
                    "runtime_sec": 0.0,
                    "peak_vram_mb": None,
                    "delta_vram_mb": None,
                    "hallucination_count": "-",
                    "valid_ts_pct": "-",
                    "speech_cov_pct": "-",
                    "drift": "-",
                    "text": f"[ERROR] {exc}",
                    "words": [],
                }
            rows.append(large_res)

        # 3. Oriserve Direct Hinglish / Fast Draft (language="hi" AND language="en")
        if not args.skip_oriserve and args.oriserve_model:
            for lang in ("hi", "en"):
                try:
                    ori_res = _run_faster_whisper_track(
                        label=f"Oriserve CT2 Fast Draft (lang={lang})",
                        model_spec=args.oriserve_model,
                        audio_pcm=pcm,
                        audio_dur=actual_dur,
                        silent_gaps=silent_gaps,
                        active_speech_sec=active_speech_sec,
                        device=device,
                        language=lang,
                        baseline_words=baseline_words,
                        postprocess="passthrough",
                        vad_filter=True,
                    )
                except Exception as exc:
                    ori_res = {
                        "track": f"Oriserve CT2 Fast Draft (lang={lang})",
                        "model": args.oriserve_model,
                        "language": lang,
                        "compute_type": "err",
                        "runtime_sec": 0.0,
                        "peak_vram_mb": None,
                        "delta_vram_mb": None,
                        "hallucination_count": "-",
                        "valid_ts_pct": "-",
                        "speech_cov_pct": "-",
                        "drift": "-",
                        "text": f"[ERROR] {exc}",
                        "words": [],
                    }
                rows.append(ori_res)

        # 4. Optional Trelis/tara (Apache-2.0)
        if args.include_tara:
            try:
                tara_res = _run_tara_track(
                    model_spec=args.tara_model,
                    audio_pcm=pcm,
                    audio_dur=actual_dur,
                    silent_gaps=silent_gaps,
                    active_speech_sec=active_speech_sec,
                    device=device,
                    baseline_words=baseline_words,
                    use_ai_repair=args.with_ai_repair,
                )
            except Exception as exc:
                tara_res = {
                    "track": "Trelis Tara (Apache-2.0)",
                    "model": args.tara_model,
                    "language": "hi",
                    "compute_type": "err",
                    "runtime_sec": 0.0,
                    "peak_vram_mb": None,
                    "delta_vram_mb": None,
                    "hallucination_count": "-",
                    "valid_ts_pct": "-",
                    "speech_cov_pct": "-",
                    "drift": "-",
                    "text": f"[ERROR] {exc}",
                    "words": [],
                }
            rows.append(tara_res)

        # 5. Optional Gemini 3.5 Transcribe
        if args.include_gemini:
            api_key = os.getenv("GEMINI_API_KEY", "").strip()
            if not api_key:
                rows.append(
                    {
                        "track": "Gemini 3.5 Transcribe (Cloud)",
                        "model": "gemini-3.5-transcribe",
                        "language": "auto",
                        "compute_type": "cloud-api",
                        "runtime_sec": 0.0,
                        "peak_vram_mb": None,
                        "delta_vram_mb": None,
                        "hallucination_count": "-",
                        "valid_ts_pct": "-",
                        "speech_cov_pct": "-",
                        "drift": "-",
                        "text": "[SKIPPED] GEMINI_API_KEY not set.",
                        "words": [],
                    }
                )
            else:
                with tempfile.TemporaryDirectory() as td:
                    wav_path = os.path.join(td, "bakeoff_sample.wav")
                    _write_pcm_wav(pcm, wav_path, sample_rate=16000)
                    gem_res = _run_gemini_transcribe_track(
                        wav_path=wav_path,
                        api_key=api_key,
                        audio_dur=actual_dur,
                        silent_gaps=silent_gaps,
                        active_speech_sec=active_speech_sec,
                        baseline_words=baseline_words,
                    )
                    rows.append(gem_res)

        md = _build_markdown_report(clip_path, actual_dur, active_speech_sec, silent_gaps, rows, notes)
        markdown_blocks.append(md)
        all_reports.append(
            {
                "clip_path": clip_path,
                "duration_sec": round(actual_dur, 3),
                "active_speech_sec": round(active_speech_sec, 3),
                "silent_gaps": [[round(a, 3), round(b, 3)] for a, b in silent_gaps],
                "results": [{k: v for k, v in r.items() if k != "words"} for r in rows],
            }
        )

    final_md = "\n\n---\n\n".join(markdown_blocks)
    print(final_md)

    if args.json_out:
        out_dir = os.path.dirname(os.path.abspath(args.json_out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(all_reports, f, indent=2, ensure_ascii=False)
        print(f"\n[bakeoff] Wrote JSON summary -> {args.json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
