"""
workflow/audio_master.py

Pure-FFmpeg Broadcast Mastering & Lossless Remux:
1. Extracts rendered audio track to temporary 48 kHz stereo PCM WAV.
2. Measures integrated loudness (loudnorm) and ambient noise floor (10th percentile of 20ms RMS frames).
3. Builds clean linear 6-step filter chain:
   - Pre-gain to -20.0 LUFS
   - Rumble cut (highpass=f=80)
   - Conditional denoise (afftdn=nr=10:nf={floor}:tn=1 if floor > -60 dB)
   - Gentle vocal control (acompressor=threshold=-24dB:ratio=3:attack=5:release=120)
   - Re-measure loudness after compression -> compute linear final gain g2 = target_lufs - measured_lufs
   - True-peak headroom limiter (alimiter=limit={limit}:level=false) + volume={g2}dB (-2.0 dBFS headroom)
4. Encodes mastered audio to mix.m4a (aac, 192k, 48000 Hz, stereo).
5. Lossless stream-copy remuxes mix.m4a onto untouched video stream (-c copy -movflags +faststart).
"""

import os
import sys
import re
import json
import shutil
import subprocess
from typing import Dict, Any, Optional, Tuple
import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN, probe_media


def measure_loudness_ebur128(audio_wav_path: str, filter_prefix: str = "") -> float:
    """
    Measures integrated loudness (LUFS) of audio file (optionally with pre-filters)
    using FFmpeg loudnorm=print_format=json.
    """
    af = "loudnorm=print_format=json"
    if filter_prefix:
        af = f"{filter_prefix},{af}"

    cmd = [
        FFMPEG_BIN, "-y",
        "-i", audio_wav_path,
        "-af", af,
        "-f", "null",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    _, stderr_text = proc.communicate()

    m = re.findall(r"\{[\s\S]*?\}", stderr_text)
    if m:
        try:
            data = json.loads(m[-1])
            return float(data.get("input_i", -24.0))
        except Exception:
            pass
    return -24.0


def measure_ambient_noise_floor_db(audio_wav_path: str) -> float:
    """
    Measures ambient noise floor as 10th percentile of 20ms RMS frames.
    """
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", audio_wav_path,
        "-vn", "-ac", "1", "-ar", "48000",
        "-f", "f32le",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    raw_bytes, _ = proc.communicate()
    if len(raw_bytes) == 0:
        return -70.0

    samples = np.frombuffer(raw_bytes, dtype=np.float32)
    w_20ms = int(48000 * 0.020)  # 960 samples
    num_frames = len(samples) // w_20ms
    if num_frames == 0:
        return -70.0

    frames = samples[:num_frames * w_20ms].reshape(-1, w_20ms)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    db_values = 20.0 * np.log10(np.maximum(1e-7, rms))
    return float(np.percentile(db_values, 10))


def master_and_remux(
    rendered_mp4_path: str,
    output_mp4_path: Optional[str] = None,
    target_lufs: float = -14.0
) -> str:
    """
    Applies pure-FFmpeg linear broadcast mastering to rendered_mp4_path and
    losslessly remuxes mastered audio onto the untouched video stream.
    """
    if not os.path.isfile(rendered_mp4_path):
        raise FileNotFoundError(f"Source video not found: {rendered_mp4_path}")

    dest_mp4 = output_mp4_path or rendered_mp4_path
    temp_dir = os.path.join(os.path.dirname(os.path.abspath(rendered_mp4_path)), "_temp_mastering")
    os.makedirs(temp_dir, exist_ok=True)

    raw_wav = os.path.join(temp_dir, "raw_audio_48k.wav")
    mix_m4a = os.path.join(temp_dir, "mix.m4a")
    remux_tmp = os.path.join(temp_dir, "remux_mastered.mp4")

    try:
        # 1. Extract audio to 48 kHz stereo PCM WAV
        cmd_extract = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", rendered_mp4_path,
            "-vn",
            "-ac", "2",
            "-ar", "48000",
            "-c:a", "pcm_s16le",
            raw_wav
        ]
        subprocess.run(cmd_extract, check=True)

        # 2. Measure integrated loudness and ambient noise floor
        init_lufs = measure_loudness_ebur128(raw_wav)
        noise_floor_db = measure_ambient_noise_floor_db(raw_wav)
        print(f"[audio_master] Initial: {init_lufs:.1f} LUFS | Ambient noise floor: {noise_floor_db:.1f} dBFS")

        # 3. Build linear 6-step filter chain
        # Pre-gain to -20.0 LUFS
        gain1_db = -20.0 - init_lufs
        floor_after_pregain = noise_floor_db + gain1_db

        filters_step1 = [
            f"volume={gain1_db:.2f}dB",
            "highpass=f=80"
        ]

        # Conditional denoise: ONLY if floor_after_pregain > -60 dB
        if floor_after_pregain > -60.0:
            clamped_floor = max(-80.0, min(-20.0, floor_after_pregain))
            filters_step1.append(f"afftdn=nr=10:nf={clamped_floor:.1f}:tn=1")
            print(f"[audio_master] Applied conditional denoise: floor {floor_after_pregain:.1f} dB > -60 dB (nf={clamped_floor:.1f})")
        else:
            print(f"[audio_master] Clean floor ({floor_after_pregain:.1f} dB <= -60 dB); skipping denoiser.")

        # Gentle vocal control
        filters_step1.append("acompressor=threshold=-24dB:ratio=3:attack=5:release=120")
        pre_comp_str = ",".join(filters_step1)

        # Re-measure loudness after compression to compute linear final gain g2
        post_comp_lufs = measure_loudness_ebur128(raw_wav, filter_prefix=pre_comp_str)
        g2 = target_lufs - post_comp_lufs

        # Limiter leaving -2.0 dBFS AAC headroom followed by volume=g2
        limit_val = 10.0 ** ((-2.0 - g2) / 20.0)
        clamped_limit = max(0.0625, min(1.0, limit_val))

        final_chain = f"{pre_comp_str},alimiter=limit={clamped_limit:.4f}:level=false,volume={g2:.2f}dB"
        print(f"[audio_master] Post-comp: {post_comp_lufs:.1f} LUFS -> Final gain g2: {g2:+.2f}dB | Limiter limit: {clamped_limit:.4f} (-2.0 dBFS headroom)")

        # 4. Encode mastered audio to mix.m4a (192k AAC 48kHz stereo)
        cmd_master = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", raw_wav,
            "-af", final_chain,
            "-c:a", "aac",
            "-b:a", "192k",
            "-ar", "48000",
            "-ac", "2",
            mix_m4a
        ]
        subprocess.run(cmd_master, check=True)

        # 5. Stream-copy remux mix.m4a onto untouched video stream
        cmd_remux = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", rendered_mp4_path,
            "-i", mix_m4a,
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c", "copy",
            "-movflags", "+faststart",
            remux_tmp
        ]
        subprocess.run(cmd_remux, check=True)

        # Replace destination atomically
        shutil.move(remux_tmp, dest_mp4)
        print(f"[audio_master] Successfully mastered and remuxed -> {dest_mp4}")
        return dest_mp4

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        src = sys.argv[1]
        dst = sys.argv[2] if len(sys.argv) > 2 else src
        master_and_remux(src, dst)
    else:
        print("Usage: python workflow/audio_master.py <rendered_video.mp4> [output_mastered.mp4]")
