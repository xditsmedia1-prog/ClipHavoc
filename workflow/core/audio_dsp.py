"""
Clean-Room Audio DSP, Epoch Extraction, and PCM Keyframe Alignment.

Features:
  1. Stream audio through FFmpeg into NumPy as 8000 Hz mono 16-bit PCM normalized to [-1.0, 1.0].
  2. 1-second epoch computation:
     - RMS loudness
     - 2000-4000 Hz RFFT vocal shout-band ratio (8000-point Hanning window)
     - Dynamic 120s rolling z-score baseline normalized to [0, 1]
     - Game impulse burst score ('bang': 30-120 Hz sub-bass + sharp onset jumps)
  3. align_slice_by_pcm_correlation:
     - Cross-correlates first ~25s of 8 kHz mono PCM from video slice against master track
       to measure exact GOP keyframe drift (real_start_sec), returning trim offset to prevent drift.
"""

import os
import subprocess
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import scipy.signal

from workflow.media_utils import FFMPEG_BIN

SAMPLE_RATE = 8000


def stream_audio_pcm_8k(
    audio_or_video_path: str,
    start_sec: Optional[float] = None,
    duration_sec: Optional[float] = None,
) -> np.ndarray:
    """
    Stream audio directly from an audio or video file through FFmpeg
    into NumPy as 8000 Hz mono float32 PCM normalized to [-1.0, 1.0].
    """
    if not os.path.exists(audio_or_video_path):
        raise FileNotFoundError(f"Media file not found: {audio_or_video_path}")

    cmd = [
        FFMPEG_BIN,
        "-v",
        "error",
        "-y",
    ]
    if start_sec is not None and start_sec > 0:
        cmd.extend(["-ss", str(float(start_sec))])

    cmd.extend(["-i", audio_or_video_path])

    if duration_sec is not None and duration_sec > 0:
        cmd.extend(["-t", str(float(duration_sec))])

    cmd.extend([
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "s16le",
        "pipe:1",
    ])

    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg PCM stream failed: {err_msg}")

    raw_bytes = proc.stdout
    if not raw_bytes:
        return np.zeros(0, dtype=np.float32)

    # 16-bit signed PCM -> normalized [-1.0, 1.0] float32
    samples = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    return samples


def extract_heatmap_curve(
    heatmap_data: Optional[List[Dict[str, Any]]],
    num_epochs: int,
) -> np.ndarray:
    """
    Convert YouTube 'Most Replayed' heatmap entries [{start_time, end_time, value}]
    into a 1-second epoch array normalized to [0.0, 1.0].
    """
    if num_epochs <= 0:
        return np.zeros(0, dtype=np.float32)

    curve = np.zeros(num_epochs, dtype=np.float32)
    if not heatmap_data:
        return curve

    for pt in heatmap_data:
        try:
            s_t = max(0, int(float(pt.get("start_time", 0.0))))
            e_t = min(num_epochs, int(np.ceil(float(pt.get("end_time", s_t + 1.0)))))
            val = float(pt.get("value", 0.0))
        except (TypeError, ValueError):
            continue
        if e_t > s_t:
            curve[s_t:e_t] = np.maximum(curve[s_t:e_t], val)

    max_v = float(np.max(curve)) if len(curve) else 0.0
    if max_v > 1e-6:
        curve = np.clip(curve / max_v, 0.0, 1.0)
    return curve


def blend_heatmap_into_windows(
    windows: List[Dict[str, Any]],
    heatmap_data: Optional[List[Dict[str, Any]]],
    weight: float = 0.25,
) -> List[Dict[str, Any]]:
    """
    Blend YouTube 'Most Replayed' heatmap values into candidate window scores
    when heatmap metadata is present.
    """
    if not windows or not heatmap_data:
        return windows

    weight = max(0.0, min(0.6, float(weight)))
    out: List[Dict[str, Any]] = []
    for w in windows:
        item = dict(w)
        ws = float(item.get("start", 0.0))
        we = float(item.get("end", ws))
        overlapping = [
            float(pt.get("value", 0.0))
            for pt in heatmap_data
            if float(pt.get("start_time", 0.0)) <= we and float(pt.get("end_time", 0.0)) >= ws
        ]
        heat_val = float(np.mean(overlapping)) if overlapping else 0.0
        heat_val = max(0.0, min(1.0, heat_val))
        base_score = float(item.get("score", 0.0))
        item["heatmap_score"] = round(heat_val, 3)
        item["score"] = round((1.0 - weight) * base_score + weight * heat_val, 3)
        out.append(item)

    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def compute_audio_dsp_epochs(
    samples: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
    rolling_window_sec: int = 120,
    heatmap_data: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, np.ndarray]:
    """
    Compute 1-second epochs over PCM audio:
      - rms: RMS loudness per second
      - shout_ratio: 2000-4000 Hz vocal frequency power ratio (8000-pt Hanning)
      - z_score: 120s rolling z-score
      - z_norm: dynamic rolling z-score normalized to [0, 1]
      - bang: 30-120 Hz sub-bass + sharp onset jump impulse burst score normalized to [0, 1]
      - heatmap: YouTube 'Most Replayed' heatmap curve normalized to [0, 1] (if provided)
      - composite_score: balanced highlight ranking score (blending heatmap when present)
    """
    total_samples = len(samples)
    num_epochs = total_samples // sample_rate

    if num_epochs == 0:
        empty = np.zeros(0, dtype=np.float32)
        return {
            "rms": empty,
            "shout_ratio": empty,
            "z_score": empty,
            "z_norm": empty,
            "bang": empty,
            "heatmap": empty,
            "composite_score": empty,
        }

    rms_arr = np.zeros(num_epochs, dtype=np.float32)
    shout_arr = np.zeros(num_epochs, dtype=np.float32)
    bang_arr = np.zeros(num_epochs, dtype=np.float32)

    # 8000-point Hanning window for RFFT
    hann = np.hanning(sample_rate).astype(np.float32)
    freqs = np.fft.rfftfreq(sample_rate, d=1.0 / sample_rate)  # 0 to 4000 Hz, 4001 bins

    # Masks for target frequency bands
    shout_mask = (freqs >= 2000.0) & (freqs <= 4000.0)
    subbass_mask = (freqs >= 30.0) & (freqs <= 120.0)

    prev_sub_rms = 0.0

    for i in range(num_epochs):
        epoch = samples[i * sample_rate : (i + 1) * sample_rate]

        # 1. RMS Loudness
        rms_val = float(np.sqrt(np.mean(epoch ** 2) + 1e-9))
        rms_arr[i] = rms_val

        # 2. Spectral Analysis (RFFT with Hanning window)
        windowed = epoch * hann
        fft_complex = np.fft.rfft(windowed, n=sample_rate)
        power = np.abs(fft_complex) ** 2
        total_p = float(np.sum(power) + 1e-9)

        # Shout-band ratio (2000-4000 Hz)
        shout_p = float(np.sum(power[shout_mask]))
        shout_arr[i] = shout_p / total_p

        # 3. Game Impulse Burst ('bang': 30-120 Hz sub-bass + onset jump)
        subbass_p = float(np.sum(power[subbass_mask]))
        subbass_ratio = subbass_p / total_p

        # Divide second into 16 sub-frames (62.5ms) to catch sudden onset jumps (gunshots/crashes)
        sub_len = sample_rate // 16
        sub_energies = [
            float(np.sqrt(np.mean(epoch[s * sub_len : (s + 1) * sub_len] ** 2) + 1e-9))
            for s in range(16)
        ]
        max_sub = max(sub_energies)
        mean_sub = float(np.mean(sub_energies) + 1e-6)
        onset_jump = max(0.0, (max_sub - mean_sub) / mean_sub)

        # Inter-second jump
        inter_jump = max(0.0, (rms_val - prev_sub_rms) / (prev_sub_rms + 1e-6))
        prev_sub_rms = rms_val

        raw_bang = (subbass_ratio * 4.0) + (min(onset_jump, 6.0) * 0.12) + (min(inter_jump, 6.0) * 0.08)
        bang_arr[i] = raw_bang

    # Normalize bang scores to [0, 1]
    b_min = float(np.min(bang_arr)) if len(bang_arr) else 0.0
    b_max = float(np.max(bang_arr)) if len(bang_arr) else 1.0
    if b_max > b_min + 1e-6:
        bang_norm = np.clip((bang_arr - b_min) / (b_max - b_min), 0.0, 1.0)
    else:
        bang_norm = np.zeros_like(bang_arr)

    # 4. Dynamic 120s Rolling Z-Score Baseline
    half_w = rolling_window_sec // 2
    z_arr = np.zeros(num_epochs, dtype=np.float32)

    for i in range(num_epochs):
        w_start = max(0, i - half_w)
        w_end = min(num_epochs, i + half_w + 1)
        local_rms = rms_arr[w_start:w_end]
        mu = float(np.mean(local_rms))
        sigma = float(np.std(local_rms) + 1e-6)
        z_arr[i] = (rms_arr[i] - mu) / sigma

    # Map dynamic z-score to [0, 1] range
    # A z-score of -1.0 or lower is silence/background (0.0), z-score >= +3.0 is a strong peak (1.0)
    z_norm = np.clip((z_arr - (-1.0)) / (3.0 - (-1.0)), 0.0, 1.0)

    # 5. Composite Score for High-Retention Moment Discovery
    # Balances loudness spike (z_norm), vocal excitement (shout), gameplay audio impact (bang),
    # and YouTube 'Most Replayed' heatmap spikes when present.
    heatmap_curve = extract_heatmap_curve(heatmap_data, num_epochs)
    if float(np.max(heatmap_curve)) > 0.0:
        composite = (
            (z_norm * 0.32)
            + (shout_arr * 0.28)
            + (bang_norm * 0.20)
            + (heatmap_curve * 0.20)
        )
    else:
        composite = (z_norm * 0.40) + (shout_arr * 0.35) + (bang_norm * 0.25)

    return {
        "rms": rms_arr,
        "shout_ratio": shout_arr,
        "z_score": z_arr,
        "z_norm": z_norm,
        "bang": bang_norm,
        "heatmap": heatmap_curve,
        "composite_score": composite,
    }


def align_slice_by_pcm_correlation(
    master_audio_path: str,
    slice_video_path: str,
    requested_start_sec: float,
    sample_window_sec: float = 25.0,
    search_padding_sec: float = 10.0,
) -> Dict[str, Any]:
    """
    Extract the first ~25s of 8 kHz mono PCM from downloaded video slice and
    cross-correlate against the matching window in the master audio track.

    Returns exact GOP keyframe drift (real_start_sec) and trim offset so captions never drift.
    """
    req_start = max(0.0, float(requested_start_sec))

    try:
        # 1. Stream reference audio from downloaded slice (starts at 0.0 of slice)
        slice_pcm = stream_audio_pcm_8k(
            slice_video_path,
            start_sec=0.0,
            duration_sec=sample_window_sec,
        )
        if len(slice_pcm) < SAMPLE_RATE * 3:
            # Too short to reliably correlate
            return {
                "real_start_sec": req_start,
                "requested_start_sec": req_start,
                "drift_sec": 0.0,
                "offset_sec": 0.0,
                "confidence": 0.0,
                "aligned": False,
            }

        # 2. Stream matching search window from master audio track
        w_start = max(0.0, req_start - search_padding_sec)
        w_dur = sample_window_sec + (2.0 * search_padding_sec)
        master_pcm = stream_audio_pcm_8k(
            master_audio_path,
            start_sec=w_start,
            duration_sec=w_dur,
        )

        if len(master_pcm) < len(slice_pcm):
            return {
                "real_start_sec": req_start,
                "requested_start_sec": req_start,
                "drift_sec": 0.0,
                "offset_sec": 0.0,
                "confidence": 0.0,
                "aligned": False,
            }

        # 3. Zero-mean normalized cross-correlation
        s_mean = np.mean(slice_pcm)
        s_std = np.std(slice_pcm) + 1e-6
        s_norm = (slice_pcm - s_mean) / s_std

        m_mean = np.mean(master_pcm)
        m_std = np.std(master_pcm) + 1e-6
        m_norm = (master_pcm - m_mean) / m_std

        corr = scipy.signal.correlate(m_norm, s_norm, mode="valid")
        best_idx = int(np.argmax(corr))
        peak_val = float(corr[best_idx]) / float(len(s_norm))

        # 4. Compute exact timestamps
        real_start_sec = w_start + (best_idx / float(SAMPLE_RATE))
        drift_sec = real_start_sec - req_start

        # Threshold confidence: peak_val >= 0.12 indicates a sound correlation
        if peak_val < 0.12:
            print(
                f"[audio_dsp:align] Weak correlation confidence ({peak_val:.3f}). "
                f"Retaining requested start ({req_start:.3f}s)."
            )
            return {
                "real_start_sec": req_start,
                "requested_start_sec": req_start,
                "drift_sec": 0.0,
                "offset_sec": 0.0,
                "confidence": round(peak_val, 4),
                "aligned": False,
            }

        print(
            f"[audio_dsp:align] Aligned keyframe drift: requested={req_start:.3f}s -> "
            f"actual={real_start_sec:.3f}s (drift={drift_sec:+.3f}s, confidence={peak_val:.3f})"
        )

        return {
            "real_start_sec": round(real_start_sec, 3),
            "requested_start_sec": round(req_start, 3),
            "drift_sec": round(drift_sec, 3),
            "offset_sec": round(drift_sec, 3),
            "confidence": round(peak_val, 4),
            "aligned": True,
        }

    except Exception as exc:
        print(f"[audio_dsp:align] Warning: alignment failed ({exc}). Retaining requested timestamp.")
        return {
            "real_start_sec": req_start,
            "requested_start_sec": req_start,
            "drift_sec": 0.0,
            "offset_sec": 0.0,
            "confidence": 0.0,
            "aligned": False,
        }
