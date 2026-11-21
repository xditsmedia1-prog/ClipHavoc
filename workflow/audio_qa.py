"""
workflow/audio_qa.py

Automated Audio QA Gate:
Pure NumPy/SciPy implementation of ITU-R BS.1770-4 & EBU R128 loudness and true-peak analysis at 48 kHz:
- integrated_lufs: Gated integrated loudness (LUFS)
- lra_lu: Loudness Range (LU)
- true_peak_dbtp: 4x oversampled true peak (dBTP) via scipy.signal.resample_poly
- clipped_samples: Number of samples exceeding digital full scale (>= 0.9999)
- status: Evaluates broadcast compliance (PASS / WARN)
"""

import os
import sys
import json
import subprocess
from typing import Dict, Any, Optional, List, Tuple
import numpy as np
import scipy.signal

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN

# ITU-R BS.1770-4 K-weighting biquad coefficients at 48 kHz
K_B1 = [1.53512485958697, -2.69169618940638, 1.19839281085285]
K_A1 = [1.0, -1.69065929318241, 0.73248077421585]
K_B2 = [1.0, -2.0, 1.0]
K_A2 = [1.0, -1.99004745483398, 0.99007225036621]


def decode_audio_48k_stereo(media_path: str) -> np.ndarray:
    """
    Decodes audio to 48kHz stereo float32 array [-1.0, 1.0] of shape (N, 2).
    If source is mono, duplicates to both channels.
    """
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", media_path,
        "-vn",
        "-ac", "2",
        "-ar", "48000",
        "-f", "f32le",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    raw_bytes, stderr = proc.communicate()
    if proc.returncode != 0 or len(raw_bytes) == 0:
        return np.zeros((0, 2), dtype=np.float32)

    samples = np.frombuffer(raw_bytes, dtype=np.float32)
    return samples.reshape(-1, 2)


def compute_integrated_lufs(
    y_l: np.ndarray,
    y_r: np.ndarray,
    sr: int = 48000
) -> float:
    """
    Computes ITU-R BS.1770-4 gated integrated loudness in LUFS from K-weighted channels.
    Uses 400ms blocks with 75% overlap (100ms hop).
    """
    w_400ms = int(sr * 0.400)  # 19200
    hop_100ms = int(sr * 0.100)  # 4800

    if len(y_l) < w_400ms:
        z = np.mean(y_l ** 2 + y_r ** 2)
        return round(float(-0.691 + 10.0 * np.log10(max(1e-12, z))), 2)

    num_blocks = (len(y_l) - w_400ms) // hop_100ms + 1
    shape = (num_blocks, w_400ms)
    strides_l = (y_l.strides[0] * hop_100ms, y_l.strides[0])
    strides_r = (y_r.strides[0] * hop_100ms, y_r.strides[0])

    blocks_l = np.lib.stride_tricks.as_strided(y_l, shape=shape, strides=strides_l)
    blocks_r = np.lib.stride_tricks.as_strided(y_r, shape=shape, strides=strides_r)

    z_j = np.mean(blocks_l.astype(np.float64) ** 2 + blocks_r.astype(np.float64) ** 2, axis=1)
    l_j = -0.691 + 10.0 * np.log10(np.maximum(1e-12, z_j))

    # Absolute gate: -70.0 LUFS
    valid_abs = l_j > -70.0
    if not np.any(valid_abs):
        return -70.0

    z_valid = z_j[valid_abs]
    gamma = -0.691 + 10.0 * np.log10(np.mean(z_valid))

    # Relative gate: gamma - 10.0 LU
    rel_thresh = gamma - 10.0
    valid_rel = (l_j > rel_thresh) & valid_abs
    if not np.any(valid_rel):
        return round(float(gamma), 2)

    z_gated = z_j[valid_rel]
    int_lufs = -0.691 + 10.0 * np.log10(np.mean(z_gated))
    return round(float(int_lufs), 2)


def compute_loudness_range_lra(
    y_l: np.ndarray,
    y_r: np.ndarray,
    sr: int = 48000
) -> float:
    """
    Computes EBU R128 / Tech 3342 Loudness Range (LRA) in LU.
    Uses 3-second blocks with 66.7% overlap (1-second hop).
    """
    w_3s = int(sr * 3.0)  # 144000
    hop_1s = int(sr * 1.0)  # 48000

    if len(y_l) < w_3s:
        # For short clips under 3s, use 1s blocks with 0.5s hop
        w_3s = min(len(y_l), int(sr * 1.0))
        hop_1s = max(1, int(sr * 0.5))

    if len(y_l) < w_3s or w_3s <= 0:
        return 0.0

    num_blocks = (len(y_l) - w_3s) // hop_1s + 1
    if num_blocks < 2:
        return 0.0

    shape = (num_blocks, w_3s)
    strides_l = (y_l.strides[0] * hop_1s, y_l.strides[0])
    strides_r = (y_r.strides[0] * hop_1s, y_r.strides[0])

    blocks_l = np.lib.stride_tricks.as_strided(y_l, shape=shape, strides=strides_l)
    blocks_r = np.lib.stride_tricks.as_strided(y_r, shape=shape, strides=strides_r)

    z_m = np.mean(blocks_l.astype(np.float64) ** 2 + blocks_r.astype(np.float64) ** 2, axis=1)
    l_m = -0.691 + 10.0 * np.log10(np.maximum(1e-12, z_m))

    # Absolute gate: -70.0 LUFS
    valid_abs = l_m > -70.0
    if not np.any(valid_abs):
        return 0.0

    l_abs = l_m[valid_abs]
    gamma_lra = float(-0.691 + 10.0 * np.log10(np.mean(z_m[valid_abs]))) - 20.0

    # Relative gate: gamma_lra - 20.0 LU
    valid_rel = l_abs > gamma_lra
    if not np.any(valid_rel) or np.sum(valid_rel) < 2:
        return 0.0

    l_final = l_abs[valid_rel]
    p10 = float(np.percentile(l_final, 10))
    p95 = float(np.percentile(l_final, 95))
    lra = max(0.0, p95 - p10)
    return round(float(lra), 1)


def compute_true_peak_dbtp(
    left: np.ndarray,
    right: np.ndarray
) -> Tuple[float, int]:
    """
    Computes 4x oversampled true peak in dBTP via scipy.signal.resample_poly
    and counts clipped samples (>= 0.9999).
    """
    clipped = int(np.sum(np.abs(left) >= 0.9999) + np.sum(np.abs(right) >= 0.9999))

    # 4x oversampling on each channel
    if len(left) == 0:
        return -100.0, 0

    l_4x = scipy.signal.resample_poly(left.astype(np.float64), 4, 1)
    r_4x = scipy.signal.resample_poly(right.astype(np.float64), 4, 1)

    peak_amp = max(float(np.max(np.abs(l_4x))), float(np.max(np.abs(r_4x))))
    if peak_amp <= 1e-7:
        return -100.0, clipped

    true_peak_dbtp = round(float(20.0 * np.log10(peak_amp)), 2)
    return true_peak_dbtp, clipped


def measure_audio_qa(
    media_path: str,
    is_master: bool = True
) -> Dict[str, Any]:
    """
    Runs automated audio QA gate against broadcast standards:
    - Target Integrated: [-16.0, -9.0] LUFS (master typically -14.0 LUFS)
    - True Peak ceiling: <= -1.0 dBTP for master, <= -0.5 dBTP for raw decoded
    - Zero clipped samples
    """
    if not os.path.isfile(media_path):
        raise FileNotFoundError(f"Media not found: {media_path}")

    samples = decode_audio_48k_stereo(media_path)
    if len(samples) == 0:
        return {
            "integrated_lufs": -100.0,
            "true_peak_dbtp": -100.0,
            "lra_lu": 0.0,
            "clipped_samples": 0,
            "status": "WARN",
            "warnings": ["Zero audio samples decoded from media."],
            "qa_line": "[Audio QA] Integrated: -100.0 LUFS | True Peak: -100.0 dBTP | LRA: 0.0 LU | Status: WARN"
        }

    left = samples[:, 0]
    right = samples[:, 1]

    # K-weighting
    y_l = scipy.signal.lfilter(K_B2, K_A2, scipy.signal.lfilter(K_B1, K_A1, left.astype(np.float64)))
    y_r = scipy.signal.lfilter(K_B2, K_A2, scipy.signal.lfilter(K_B1, K_A1, right.astype(np.float64)))

    integrated_lufs = compute_integrated_lufs(y_l, y_r, sr=48000)
    lra_lu = compute_loudness_range_lra(y_l, y_r, sr=48000)
    true_peak_dbtp, clipped_samples = compute_true_peak_dbtp(left, right)

    warnings = []
    # Loudness window check [-16.0, -9.0]
    if integrated_lufs < -16.0:
        warnings.append(f"Integrated loudness {integrated_lufs:.1f} LUFS is quieter than broadcast window [-16.0, -9.0].")
    elif integrated_lufs > -9.0:
        warnings.append(f"Integrated loudness {integrated_lufs:.1f} LUFS is louder than broadcast window [-16.0, -9.0].")

    # True peak check: master <= -1.0 dBTP, decoded <= -0.5 dBTP
    tp_ceiling = -1.0 if is_master else -0.5
    if true_peak_dbtp > tp_ceiling:
        warnings.append(f"True peak {true_peak_dbtp:.1f} dBTP exceeds ceiling ({tp_ceiling:.1f} dBTP).")

    if clipped_samples > 0:
        warnings.append(f"Detected {clipped_samples} clipped samples (>= 0.9999).")

    status = "PASS" if len(warnings) == 0 else "WARN"
    qa_line = f"[Audio QA] Integrated: {integrated_lufs:.1f} LUFS | True Peak: {true_peak_dbtp:.1f} dBTP | LRA: {lra_lu:.1f} LU | Status: {status}"

    return {
        "integrated_lufs": integrated_lufs,
        "true_peak_dbtp": true_peak_dbtp,
        "lra_lu": lra_lu,
        "clipped_samples": clipped_samples,
        "status": status,
        "warnings": warnings,
        "qa_line": qa_line
    }


if __name__ == "__main__":
    if len(sys.argv) > 1:
        res = measure_audio_qa(sys.argv[1])
        print(res["qa_line"])
        if res["warnings"]:
            for w in res["warnings"]:
                print(f"  [WARN] {w}")
    else:
        print("Usage: python workflow/audio_qa.py <video_or_audio.mp4>")
