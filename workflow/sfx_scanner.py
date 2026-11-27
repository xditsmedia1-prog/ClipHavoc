"""
workflow/sfx_scanner.py

Acoustic SFX Library Scanner & Synchronizer:
- Recursively scans assets/sfx/ for all .wav and .mp3 files.
- Measures acoustic properties at 48 kHz via NumPy/SciPy:
  * duration_s: file duration in seconds
  * onset_s: first 1ms envelope point within 20 dB of the file's peak
  * peak_s: timestamp of the loudest 5ms RMS window
  * end_s: last 5ms RMS window within 50 dB of the peak
  * l50_lufs: loudest 50ms K-weighted LUFS (ITU-R BS.1770)
- Maintains cached assets/sfx/catalog.json keyed by file SHA-256 so unchanged files aren't re-analyzed.
- Preserves manual metadata (intent, use_when, avoid_when, align).
- Strictly excludes avoid_when during SFX search/matching.
- Synchronizes all discovered SFX assets into remotion/public/sfx/ preserving directory hierarchy.
"""

import os
import sys
import json
import shutil
import hashlib
import subprocess
from typing import List, Dict, Any, Optional
import numpy as np
import scipy.signal

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN

DEFAULT_SFX_SRC = os.path.join(_REPO_ROOT, "assets", "sfx")
DEFAULT_SFX_DST = os.path.join(_REPO_ROOT, "remotion", "public", "sfx")
CATALOG_JSON_PATH = os.path.join(DEFAULT_SFX_SRC, "catalog.json")

# ITU-R BS.1770-4 K-weighting biquad coefficients at 48 kHz
K_B1 = [1.53512485958697, -2.69169618940638, 1.19839281085285]
K_A1 = [1.0, -1.69065929318241, 0.73248077421585]
K_B2 = [1.0, -2.0, 1.0]
K_A2 = [1.0, -1.99004745483398, 0.99007225036621]


def compute_file_sha256(file_path: str) -> str:
    """Computes SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def decode_audio_48k_mono(file_path: str) -> np.ndarray:
    """Decodes any audio/video file to 48kHz mono float32 array [-1.0, 1.0] via FFmpeg."""
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", file_path,
        "-vn",
        "-ac", "1",
        "-ar", "48000",
        "-f", "f32le",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    raw_bytes, stderr = proc.communicate()
    if proc.returncode != 0 or len(raw_bytes) == 0:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw_bytes, dtype=np.float32)


def measure_acoustic_properties(samples: np.ndarray, sr: int = 48000) -> Dict[str, float]:
    """
    Measures duration, onset, peak, end, and loudest 50ms K-weighted LUFS using pure NumPy/SciPy.
    - onset_s: first 1ms envelope point within 20 dB of the file's peak
    - peak_s: timestamp of the loudest 5ms RMS window
    - end_s: last 5ms RMS window within 50 dB of the peak
    - l50_lufs: loudest 50ms K-weighted LUFS
    """
    if len(samples) == 0:
        return {
            "duration_s": 0.0,
            "onset_s": 0.0,
            "peak_s": 0.0,
            "end_s": 0.0,
            "l50_lufs": -100.0
        }

    dur_s = round(float(len(samples) / float(sr)), 4)
    peak_amp = float(np.max(np.abs(samples)))
    if peak_amp <= 1e-7:
        return {
            "duration_s": dur_s,
            "onset_s": 0.0,
            "peak_s": 0.0,
            "end_s": dur_s,
            "l50_lufs": -100.0
        }

    # 1. Onset: first 1ms envelope point within 20 dB of the file's peak
    w_1ms = int(sr * 0.001)  # 48 samples
    if w_1ms > 0 and len(samples) >= w_1ms:
        num_1ms = len(samples) // w_1ms
        frames_1ms = samples[:num_1ms * w_1ms].reshape(-1, w_1ms)
        rms_1ms = np.sqrt(np.mean(frames_1ms.astype(np.float64) ** 2, axis=1))
        peak_1ms = np.max(rms_1ms) if len(rms_1ms) > 0 else 0.0
        thresh_20db = max(1e-6, peak_1ms * 0.10)  # 10^(-20/20) = 0.10
        onset_indices = np.where(rms_1ms >= thresh_20db)[0]
        onset_s = round(float(onset_indices[0] * 0.001), 4) if len(onset_indices) > 0 else 0.0
    else:
        onset_s = 0.0

    # 2. Peak & End: 5ms RMS windows
    w_5ms = int(sr * 0.005)  # 240 samples
    if len(samples) >= w_5ms:
        sq = samples.astype(np.float64) ** 2
        conv_5ms = np.convolve(sq, np.ones(w_5ms, dtype=np.float64) / w_5ms, mode='valid')
        loudest_idx = int(np.argmax(conv_5ms))
        peak_s = round(float(loudest_idx / float(sr)), 4)

        peak_5ms_rms = np.sqrt(conv_5ms[loudest_idx])
        thresh_50db = max(1e-7, peak_5ms_rms * (10.0 ** (-50.0 / 20.0)))
        rms_5ms_all = np.sqrt(conv_5ms)
        end_indices = np.where(rms_5ms_all >= thresh_50db)[0]
        if len(end_indices) > 0:
            end_s = round(float((end_indices[-1] + w_5ms) / float(sr)), 4)
        else:
            end_s = dur_s
    else:
        peak_s = 0.0
        end_s = dur_s

    end_s = min(dur_s, max(peak_s, end_s))

    # 3. L50 LUFS: loudest 50ms K-weighted LUFS
    try:
        y1 = scipy.signal.lfilter(K_B1, K_A1, samples.astype(np.float64))
        yk = scipy.signal.lfilter(K_B2, K_A2, y1)
        w_50ms = int(sr * 0.050)  # 2400 samples
        if len(yk) >= w_50ms:
            conv_50ms = np.convolve(yk ** 2, np.ones(w_50ms, dtype=np.float64) / w_50ms, mode='valid')
            max_ms = float(np.max(conv_50ms))
            if max_ms > 1e-12:
                l50_lufs = round(float(-0.691 + 10.0 * np.log10(max_ms)), 2)
            else:
                l50_lufs = -100.0
        else:
            ms = float(np.mean(yk ** 2))
            l50_lufs = round(float(-0.691 + 10.0 * np.log10(ms)), 2) if ms > 1e-12 else -100.0
    except Exception:
        l50_lufs = -100.0

    return {
        "duration_s": dur_s,
        "onset_s": onset_s,
        "peak_s": peak_s,
        "end_s": end_s,
        "l50_lufs": l50_lufs
    }


def scan_sfx_catalog(
    sfx_dir: Optional[str] = None,
    force_rescan: bool = False
) -> List[Dict[str, Any]]:
    """
    Recursively scans sfx_dir (defaults to assets/sfx) and updates assets/sfx/catalog.json.
    Keyed by file SHA-256 so unchanged files aren't re-analyzed.
    Preserves optional manual metadata (intent, use_when, avoid_when, align).
    """
    target_dir = sfx_dir or DEFAULT_SFX_SRC
    if not os.path.isdir(target_dir):
        return []

    catalog_cache_file = os.path.join(target_dir, "catalog.json")

    # Load existing cache
    cache: Dict[str, Dict[str, Any]] = {}
    if os.path.isfile(catalog_cache_file) and not force_rescan:
        try:
            with open(catalog_cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    cache = data
                elif isinstance(data, list):
                    for item in data:
                        h = item.get("sha256")
                        if h:
                            cache[h] = item
        except Exception as e:
            print(f"[sfx_scanner:cache:warning] Failed to read catalog cache: {e}")

    discovered_items: List[Dict[str, Any]] = []

    for root, _, files in os.walk(target_dir):
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext in (".wav", ".mp3"):
                abs_path = os.path.join(root, f)
                rel_path = os.path.relpath(abs_path, target_dir).replace("\\", "/")

                parts = rel_path.split("/")
                folder = parts[0].lower() if len(parts) > 1 else ""

                if "impact" in folder or "boom" in f.lower() or "hit" in f.lower():
                    role = "impact"
                    default_align = "onset"
                elif "whoosh" in folder or "whoosh" in f.lower() or "swish" in f.lower():
                    role = "whoosh"
                    default_align = "peak"
                elif "riser" in folder or "riser" in f.lower() or "tension" in f.lower():
                    role = "riser"
                    default_align = "end"
                elif "comedy" in folder or "pop" in f.lower() or "fart" in f.lower() or "vine" in f.lower():
                    role = "comedy"
                    default_align = "onset"
                elif "transition" in folder or "ding" in f.lower() or "bell" in f.lower():
                    role = "transition"
                    default_align = "peak"
                elif "click" in f.lower() or "tap" in f.lower():
                    role = "ui"
                    default_align = "onset"
                else:
                    role = "impact"
                    default_align = "onset"

                file_sha = compute_file_sha256(abs_path)

                cached_entry = cache.get(file_sha)
                if (
                    cached_entry
                    and not force_rescan
                    and "onset_s" in cached_entry
                    and "l50_lufs" in cached_entry
                ):
                    entry = dict(cached_entry)
                    entry["rel_path"] = rel_path
                    entry["filename"] = f
                    entry["category"] = folder or "general"
                    entry["role"] = cached_entry.get("role", role)
                    entry["abs_path"] = abs_path
                    entry["sha256"] = file_sha
                    if "align" not in entry:
                        entry["align"] = default_align
                else:
                    samples = decode_audio_48k_mono(abs_path)
                    acoustics = measure_acoustic_properties(samples, sr=48000)

                    # Preserve manual metadata if already present in cache
                    prev_manual = cached_entry or {}
                    entry = {
                        "rel_path": rel_path,
                        "filename": f,
                        "category": folder or "general",
                        "role": prev_manual.get("role", role),
                        "align": prev_manual.get("align", default_align),
                        "duration_s": acoustics["duration_s"],
                        "onset_s": acoustics["onset_s"],
                        "peak_s": acoustics["peak_s"],
                        "end_s": acoustics["end_s"],
                        "l50_lufs": acoustics["l50_lufs"],
                        "intent": prev_manual.get("intent", ""),
                        "use_when": prev_manual.get("use_when", ""),
                        "avoid_when": prev_manual.get("avoid_when", ""),
                        "abs_path": abs_path,
                        "sha256": file_sha
                    }

                discovered_items.append(entry)

    # Deduplicate: prioritize category subfolders over flat root
    deduped: Dict[str, Dict[str, Any]] = {}
    for item in discovered_items:
        fn = item["filename"]
        if fn not in deduped:
            deduped[fn] = item
        else:
            if "/" in item["rel_path"] and "/" not in deduped[fn]["rel_path"]:
                deduped[fn] = item

    final_catalog = list(deduped.values())
    final_catalog.sort(key=lambda x: (x["category"], x["rel_path"]))

    # Update cache dictionary keyed by SHA-256 (store only portable rel_path on disk)
    cache_dict: Dict[str, Dict[str, Any]] = {}
    for item in final_catalog:
        cache_dict[item["sha256"]] = {k: v for k, v in item.items() if k != "abs_path"}

    try:
        existing_on_disk: Any = None
        if os.path.isfile(catalog_cache_file):
            try:
                with open(catalog_cache_file, "r", encoding="utf-8") as ef:
                    existing_on_disk = json.load(ef)
            except Exception:
                existing_on_disk = None
        if existing_on_disk != cache_dict:
            os.makedirs(os.path.dirname(os.path.abspath(catalog_cache_file)), exist_ok=True)
            with open(catalog_cache_file, "w", encoding="utf-8") as f:
                json.dump(cache_dict, f, indent=2)
    except Exception as e:
        print(f"[sfx_scanner:save:warning] Failed to save catalog cache: {e}")

    return final_catalog


def find_sfx_match(
    query: str,
    catalog: Optional[List[Dict[str, Any]]] = None,
    role: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Search/matching helper for SFX catalog.
    Strictly excludes any sound whose avoid_when matches the query or role.
    """
    if catalog is None:
        catalog = scan_sfx_catalog()

    q_lower = query.lower().strip()

    valid_candidates = []
    for item in catalog:
        # Strictly exclude avoid_when
        avoid = (item.get("avoid_when") or "").lower().strip()
        if avoid and any(k.strip() in q_lower for k in avoid.split(",") if k.strip()):
            continue

        if role and item.get("role") != role:
            continue

        # Score relevance
        score = 0
        fn = item.get("filename", "").lower()
        rp = item.get("rel_path", "").lower()
        use = (item.get("use_when") or "").lower()
        intent = (item.get("intent") or "").lower()

        if q_lower in fn or q_lower in rp:
            score += 10
        if q_lower in use:
            score += 8
        if q_lower in intent:
            score += 5
        if role and item.get("role") == role:
            score += 3

        if score > 0:
            valid_candidates.append((score, item))

    if not valid_candidates:
        # Fallback to any sound matching the role
        fallback = [it for it in catalog if (not role or it.get("role") == role)]
        return fallback[0] if fallback else (catalog[0] if catalog else None)

    valid_candidates.sort(key=lambda x: x[0], reverse=True)
    return valid_candidates[0][1]


def resolve_sfx_abs_path(item: Dict[str, Any], sfx_dir: Optional[str] = None) -> str:
    """Resolve an SFX catalog item's portable rel_path against REPO_ROOT / sfx_dir."""
    base = sfx_dir or DEFAULT_SFX_SRC
    rel = str(item.get("rel_path") or "").strip()
    if rel:
        return os.path.join(base, rel.replace("/", os.sep))
    return str(item.get("abs_path") or "")


def sync_sfx_to_remotion(
    src_dir: Optional[str] = None,
    dst_dir: Optional[str] = None
) -> int:
    """
    Recursively sync/copy all discovered SFX from assets/sfx/ to remotion/public/sfx/,
    preserving subfolders so Remotion can load any sound with zero code changes.
    Returns number of files copied.
    """
    source = src_dir or DEFAULT_SFX_SRC
    dest = dst_dir or DEFAULT_SFX_DST

    if not os.path.isdir(source):
        return 0

    os.makedirs(dest, exist_ok=True)
    catalog = scan_sfx_catalog(source)
    synced_count = 0

    for item in catalog:
        rel = item["rel_path"]
        target_path = os.path.join(dest, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(target_path), exist_ok=True)

        src_path = resolve_sfx_abs_path(item, source)
        if not os.path.exists(target_path) or os.path.getmtime(src_path) > os.path.getmtime(target_path):
            shutil.copy2(src_path, target_path)
            synced_count += 1

        flat_target = os.path.join(dest, item["filename"])
        if not os.path.exists(flat_target):
            shutil.copy2(src_path, flat_target)

    return len(catalog)


if __name__ == "__main__":
    catalog = scan_sfx_catalog(force_rescan=True)
    sync_sfx_to_remotion()
    print("\n" + "=" * 80)
    print(f"{'Filename':<30} {'Role':<10} {'Onset(s)':<10} {'Peak(s)':<10} {'End(s)':<10} {'L50 LUFS':<10}")
    print("-" * 80)
    for it in catalog:
        print(f"{it['rel_path']:<30} {it['role']:<10} {it['onset_s']:<10.4f} {it['peak_s']:<10.4f} {it['end_s']:<10.4f} {it['l50_lufs']:<10.2f}")
    print("=" * 80)
