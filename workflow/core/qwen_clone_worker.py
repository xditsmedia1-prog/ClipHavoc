#!/usr/bin/env python3
"""
Isolated Qwen3-TTS Voice Cloning Subprocess Worker.

Executed in a separate Python process (using C:\\tools\\qwen-tts-env\\.venv)
so that 100% of GPU VRAM is completely released upon completion before local
Whisper alignment runs on an 8 GB VRAM GPU.

Loads Qwen3-TTS once per job, builds the voice clone prompt once from ref_audio,
and batch-synthesizes all story beat lines.
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

# Ensure HF_HOME and TORCH_HOME point to D: if not already set
if "HF_HOME" not in os.environ and os.path.exists(r"D:\ai-cache\huggingface"):
    os.environ["HF_HOME"] = r"D:\ai-cache\huggingface"
if "TORCH_HOME" not in os.environ and os.path.exists(r"D:\ai-cache\torch"):
    os.environ["TORCH_HOME"] = r"D:\ai-cache\torch"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Qwen3-TTS Voice Clone Subprocess Worker")
    parser.add_argument(
        "--beats-json",
        dest="beats_json",
        required=True,
        help="Path to JSON file containing list of beats with 'id' and 'line'.",
    )
    parser.add_argument(
        "--out-dir",
        dest="out_dir",
        required=True,
        help="Target output directory for synthesized beat WAV files.",
    )
    parser.add_argument(
        "--ref-audio",
        dest="ref_audio",
        required=True,
        help="Reference audio WAV file to clone voice from.",
    )
    parser.add_argument(
        "--ref-text",
        dest="ref_text",
        default=None,
        help="Optional reference transcript text or path to transcript text file.",
    )
    parser.add_argument(
        "--model",
        dest="model",
        default="Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        help="HuggingFace model ID (Qwen/Qwen3-TTS-12Hz-1.7B-Base or Qwen/Qwen3-TTS-12Hz-0.6B-Base).",
    )
    parser.add_argument(
        "--language",
        dest="language",
        default="English",
        help="Target spoken language (default: 'English').",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if not os.path.isfile(args.beats_json):
        print(f"[qwen_worker:error] Beats JSON not found: {args.beats_json}", file=sys.stderr)
        return 1

    if not os.path.isfile(args.ref_audio):
        print(f"[qwen_worker:error] Reference audio not found: {args.ref_audio}", file=sys.stderr)
        return 1

    os.makedirs(args.out_dir, exist_ok=True)

    with open(args.beats_json, "r", encoding="utf-8") as f:
        beats: List[Dict[str, Any]] = json.load(f)

    if not beats:
        print("[qwen_worker:error] Beats list is empty.", file=sys.stderr)
        return 1

    # Resolve reference text if provided
    ref_text: Optional[str] = None
    if args.ref_text and args.ref_text.strip():
        raw_val = args.ref_text.strip()
        if os.path.isfile(raw_val):
            try:
                with open(raw_val, "r", encoding="utf-8") as tf:
                    ref_text = tf.read().strip()
            except Exception as e:
                print(f"[qwen_worker:warning] Could not read ref text file ({e}); using raw string.")
                ref_text = raw_val
        else:
            ref_text = raw_val

    x_vector_only = not bool(ref_text and ref_text.strip())

    print(f"[qwen_worker] Initializing PyTorch and Qwen3-TTS model: {args.model}")
    print(f"[qwen_worker] Reference audio: {args.ref_audio}")
    print(f"[qwen_worker] x_vector_only_mode: {x_vector_only} (has ref_text: {bool(ref_text)})")

    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

    # Load model with sdpa attention (safe on Windows)
    model = Qwen3TTSModel.from_pretrained(
        args.model,
        device_map=device,
        dtype=dtype,
        attn_implementation="sdpa",
    )
    print(f"[qwen_worker] Model loaded on {device} ({dtype}).")

    # Create voice clone prompt ONCE per job
    print("[qwen_worker] Extracting speaker embedding / voice clone prompt...")
    clone_prompt = model.create_voice_clone_prompt(
        ref_audio=args.ref_audio,
        ref_text=ref_text,
        x_vector_only_mode=x_vector_only,
    )
    print("[qwen_worker] Voice clone prompt created successfully.")

    lines = [b.get("line") or b.get("text") or "" for b in beats]
    languages = [args.language] * len(lines)

    print(f"[qwen_worker] Batch-synthesizing {len(lines)} story beats...")
    wavs, sample_rate = model.generate_voice_clone(
        text=lines,
        language=languages,
        voice_clone_prompt=clone_prompt,
    )

    results: List[Dict[str, Any]] = []
    for idx, (beat, wav_data) in enumerate(zip(beats, wavs)):
        b_id = beat.get("id", f"beat_{idx}")
        out_wav = os.path.join(args.out_dir, f"{b_id}_raw.wav")
        sf.write(out_wav, wav_data, sample_rate)
        dur_sec = float(len(wav_data)) / float(sample_rate)

        results.append(
            {
                "id": b_id,
                "role": beat.get("role", "step"),
                "line": beat.get("line", ""),
                "wav_path": out_wav,
                "duration_sec": round(dur_sec, 3),
                "sample_rate": sample_rate,
            }
        )
        print(f"[qwen_worker] Beat {b_id}: {dur_sec:.2f}s -> {out_wav}")

    summary_file = os.path.join(args.out_dir, "qwen_synthesis_summary.json")
    with open(summary_file, "w", encoding="utf-8") as sf_out:
        json.dump(results, sf_out, indent=2)

    print(f"[qwen_worker] Synthesis complete. Summary written to: {summary_file}")
    # Print JSON line for parent process consumption
    print("QWEN_WORKER_RESULT:" + json.dumps(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
