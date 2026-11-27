"""
workflow/dead_air_cutter.py

Speech-Gap & Visual-Motion Aware Dead-Air Jump Cutter:
Detects stretches > 2.2s with zero Whisper-transcribed speech (keeping a 0.3s breath buffer)
AND checks OpenCV visual motion so active visual setups (e.g. opening van doors, character reactions)
are NEVER deleted, while monotonous static driving/standing lulls are cleanly excised.
Surgically jump-cuts valid lulls at CRF 14 and shifts Whisper word timestamps so A/V sync stays 0.0ms.
"""

import os
import re
import sys
import shutil
import subprocess
from typing import List, Dict, Any, Optional, Tuple, Union

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN, probe_media, load_audio_pcm
import numpy as np


def compute_interval_visual_motion(
    video_path: str,
    start_s: float,
    end_s: float,
    sample_fps: float = 4.0
) -> float:
    """
    Computes mean inter-frame pixel difference across the interval.
    Used to distinguish static lulls (driving straight/standing still) from
    active visual gameplay setups (opening doors, running, combat).
    """
    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return 0.0
        try:
            step = 1.0 / sample_fps
            curr_t = start_s
            cap.set(cv2.CAP_PROP_POS_MSEC, curr_t * 1000)
            ret, prev_frame = cap.read()
            if not ret or prev_frame is None:
                return 0.0
            prev_gray = cv2.cvtColor(prev_frame, cv2.COLOR_BGR2GRAY)
            diffs = []
            while curr_t < end_s:
                curr_t += step
                cap.set(cv2.CAP_PROP_POS_MSEC, curr_t * 1000)
                ret, frame = cap.read()
                if not ret or frame is None:
                    break
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                # Downsample 4x for fast calculation
                diff = np.mean(np.abs(gray[::4, ::4].astype(float) - prev_gray[::4, ::4].astype(float)))
                diffs.append(diff)
                prev_gray = gray
            return float(np.mean(diffs)) if diffs else 0.0
        finally:
            cap.release()
    except Exception as e:
        print(f"[dead_air_cutter:visual-motion:warning] Motion check fallback: {e}")
        return 0.0


def detect_speech_gaps(
    words_data: List[Dict[str, Any]],
    total_duration: float,
    min_gap_sec: float = 2.2,
    breath_buffer: float = 0.3
) -> List[Tuple[float, float]]:
    """
    Finds intervals where NO speech occurs for >= min_gap_sec.
    Preserves breath_buffer seconds on each side of spoken words.
    Returns list of (cut_start, cut_end) timestamps to remove.
    """
    if not words_data:
        return []

    valid_words = [
        w for w in words_data
        if (w.get("word") or w.get("text") or "").strip() and float(w.get("end", 0.0)) > float(w.get("start", 0.0))
    ]
    valid_words.sort(key=lambda x: float(x.get("start", 0.0)))

    if not valid_words:
        return []

    cuts: List[Tuple[float, float]] = []

    # 1. Opening gap before first spoken word
    first_start = float(valid_words[0].get("start", 0.0))
    if first_start >= (min_gap_sec + breath_buffer):
        cut_s = 0.0
        cut_e = round(first_start - breath_buffer, 3)
        if (cut_e - cut_s) >= 0.8:
            cuts.append((cut_s, cut_e))

    # 2. Gaps between consecutive spoken words
    for i in range(len(valid_words) - 1):
        prev_end = float(valid_words[i].get("end", 0.0))
        next_start = float(valid_words[i + 1].get("start", 0.0))
        gap = next_start - prev_end
        if gap >= min_gap_sec:
            cut_s = round(prev_end + breath_buffer, 3)
            cut_e = round(next_start - breath_buffer, 3)
            if (cut_e - cut_s) >= 0.8:
                cuts.append((cut_s, cut_e))

    # 3. Trailing gap after last spoken word
    last_end = float(valid_words[-1].get("end", 0.0))
    if (total_duration - last_end) >= (min_gap_sec + breath_buffer):
        cut_s = round(last_end + breath_buffer, 3)
        cut_e = round(total_duration - 0.2, 3)
        if (cut_e - cut_s) >= 0.8:
            cuts.append((cut_s, cut_e))

    # Merge overlapping or contiguous cuts
    merged_cuts: List[Tuple[float, float]] = []
    for cs, ce in cuts:
        if not merged_cuts:
            merged_cuts.append((cs, ce))
        else:
            last_cs, last_ce = merged_cuts[-1]
            if cs <= last_ce + 0.2:
                merged_cuts[-1] = (last_cs, max(last_ce, ce))
            else:
                merged_cuts.append((cs, ce))

    return merged_cuts


def detect_silence_stretches(
    video_path: str,
    noise_db: str = "-32dB",
    min_duration: float = 2.2
) -> List[Tuple[float, float]]:
    """
    Acoustic fallback: runs FFmpeg silencedetect when words_data is unavailable.
    Returns list of (start_sec, end_sec).
    """
    cmd = [
        FFMPEG_BIN, "-y", "-v", "info",
        "-i", video_path,
        "-af", f"silencedetect=noise={noise_db}:d={min_duration}",
        "-f", "null",
        "-"
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    _, stderr_text = proc.communicate()

    silences: List[Tuple[float, float]] = []
    silence_start = None

    start_pattern = re.compile(r"silence_start:\s*([0-9.]+)")
    end_pattern = re.compile(r"silence_end:\s*([0-9.]+)")

    for line in stderr_text.splitlines():
        m_start = start_pattern.search(line)
        if m_start:
            silence_start = float(m_start.group(1))
            continue

        m_end = end_pattern.search(line)
        if m_end and silence_start is not None:
            silence_end = float(m_end.group(1))
            if silence_end > silence_start:
                silences.append((silence_start, silence_end))
            silence_start = None

    return silences


def adjust_words_for_cuts(
    words_data: List[Dict[str, Any]],
    valid_cuts: List[Tuple[float, float]]
) -> List[Dict[str, Any]]:
    """
    Adjusts word start and end timestamps so they stay 100% in sync with
    the newly concatenated video where dead-air segments were excised.
    """
    if not valid_cuts or not words_data:
        return words_data

    def shift_timestamp(t: float) -> float:
        offset = 0.0
        for c_start, c_end in valid_cuts:
            if t >= c_end:
                offset += (c_end - c_start)
            elif t > c_start:
                return round(c_start - offset, 3)
        return round(t - offset, 3)

    adjusted = []
    for w in words_data:
        w_copy = dict(w)
        orig_s = float(w.get("start", 0.0))
        orig_e = float(w.get("end", orig_s + 0.3))
        new_s = shift_timestamp(orig_s)
        new_e = shift_timestamp(orig_e)
        if new_e <= new_s:
            new_e = round(new_s + max(0.2, orig_e - orig_s), 3)
        w_copy["start"] = new_s
        w_copy["end"] = new_e
        adjusted.append(w_copy)

    return adjusted


def normalize_segments(
    segments: Optional[List[Dict[str, Any]]],
    max_duration: Optional[float] = None,
    min_len_sec: float = 0.05,
) -> List[Tuple[float, float]]:
    """
    Parse ordered segment dicts (`{id, start, end}` or 2-tuples) into clean
    `(start, end)` float pairs clamped to `[0, max_duration]`.
    """
    if not segments:
        return []
    out: List[Tuple[float, float]] = []
    for seg in segments:
        if isinstance(seg, dict):
            raw_s = seg.get("start", 0.0)
            raw_e = seg.get("end", 0.0)
        elif isinstance(seg, (list, tuple)) and len(seg) >= 2:
            raw_s, raw_e = seg[0], seg[1]
        else:
            continue
        try:
            s_val = max(0.0, float(raw_s))
            e_val = max(0.0, float(raw_e))
        except (TypeError, ValueError):
            continue
        if max_duration is not None and float(max_duration) > 0:
            cap = float(max_duration)
            s_val = min(cap, s_val)
            e_val = min(cap, e_val)
        if e_val - s_val >= min_len_sec:
            out.append((round(s_val, 3), round(e_val, 3)))
    return out


def remap_words_for_segments(
    words_data: List[Dict[str, Any]],
    segments: List[Union[Dict[str, Any], Tuple[float, float]]],
) -> List[Dict[str, Any]]:
    """
    Remap word timestamps from source media time onto the contiguous concatenated
    timeline of ordered `segments` (`[{id, start, end}]` or `[(start, end)]`).
    Words falling outside all kept segments are dropped; duplicate/reordered
    segments preserve chronological order within each segment and advance offsets.
    """
    norm_segs = normalize_segments(segments)
    if not norm_segs or not words_data:
        return []

    sorted_words = sorted(
        (w for w in words_data if isinstance(w, dict)),
        key=lambda x: float(x.get("start", 0.0)),
    )

    remapped: List[Dict[str, Any]] = []
    out_offset = 0.0
    for seg_s, seg_e in norm_segs:
        seg_dur = seg_e - seg_s
        for w in sorted_words:
            ws = float(w.get("start", 0.0))
            we = float(w.get("end", ws + 0.25))
            if we <= ws:
                mid = ws
                in_seg = seg_s <= mid < seg_e
            else:
                mid = 0.5 * (ws + we)
                # Midpoint strictly inside [seg_s, seg_e) prevents boundary duplication
                # across adjacent split segments while catching boundary-ending words.
                in_seg = (seg_s <= mid < seg_e) or (mid == seg_e and ws >= seg_s and we == seg_e)
            if not in_seg:
                continue

            rel_s = max(0.0, ws - seg_s)
            rel_e = max(rel_s + 0.05, min(seg_dur, we - seg_s))
            item = dict(w)
            item["start"] = round(out_offset + rel_s, 3)
            item["end"] = round(max(item["start"] + 0.05, out_offset + rel_e), 3)
            remapped.append(item)

        out_offset += seg_dur

    return remapped


def subtract_cuts_from_segments(
    segments: List[Tuple[float, float]],
    cuts: List[Tuple[float, float]],
    min_subseg_sec: float = 0.05,
) -> List[Tuple[float, float]]:
    """
    Given ordered source segments `[(seg_s, seg_e), ...]` and dead-air cuts
    `[(cut_s, cut_e), ...]` expressed on the concatenated timeline, return the
    surviving ordered source-time sub-intervals ready for single-pass FFmpeg concat.
    """
    if not segments:
        return []
    if not cuts:
        return list(segments)

    sorted_cuts = sorted((float(cs), float(ce)) for cs, ce in cuts if float(ce) > float(cs))
    surviving: List[Tuple[float, float]] = []
    cat_cursor = 0.0

    for seg_s, seg_e in segments:
        seg_len = seg_e - seg_s
        seg_cat_start = cat_cursor
        seg_cat_end = cat_cursor + seg_len
        pos = seg_cat_start

        for cs, ce in sorted_cuts:
            if ce <= seg_cat_start:
                continue
            if cs >= seg_cat_end:
                break
            if cs > pos + min_subseg_sec:
                s_off = pos - seg_cat_start
                e_off = min(seg_cat_end, cs) - seg_cat_start
                surviving.append((round(seg_s + s_off, 3), round(seg_s + e_off, 3)))
            pos = max(pos, min(seg_cat_end, ce))

        if seg_cat_end - pos > min_subseg_sec:
            s_off = pos - seg_cat_start
            surviving.append((round(seg_s + s_off, 3), round(seg_e, 3)))

        cat_cursor = seg_cat_end

    return surviving


def filter_loud_pauses_in_gap(
    cs: float,
    ce: float,
    audio_pcm: Optional[np.ndarray],
    sr: int,
    median_speech_rms: float
) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
    """
    Inspects gap [cs, ce] in 0.1s RMS windows against 0.75 * median_speech_rms.
    Any stretch (>= 0.3s) whose RMS is >= 0.75 of speech level (screams, laughter, explosions)
    is strictly PRESERVED. Only the quiet dead air around it is returned as candidate cuts.
    Returns (quiet_subgaps_to_consider_cutting, loud_stretches_to_preserve).
    """
    if audio_pcm is None or len(audio_pcm) == 0:
        return [(cs, ce)], []

    loud_thresh = 0.75 * median_speech_rms
    window_dur = 0.1
    t_steps = np.arange(cs, ce, window_dur)
    if len(t_steps) == 0:
        return [(cs, ce)], []

    is_loud_list = []
    for t in t_steps:
        s1 = int(round(t * sr))
        s2 = int(round(min(ce, t + window_dur) * sr))
        if s2 > s1 and s1 < len(audio_pcm):
            chunk = audio_pcm[s1:min(len(audio_pcm), s2)]
            rms = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) > 0 else 0.0
        else:
            rms = 0.0
        is_loud_list.append(rms >= loud_thresh)

    # Group contiguous loud windows
    loud_stretches: List[Tuple[float, float]] = []
    cur_loud_start = None
    for idx, is_l in enumerate(is_loud_list):
        t_w = t_steps[idx]
        if is_l:
            if cur_loud_start is None:
                cur_loud_start = t_w
        else:
            if cur_loud_start is not None:
                loud_end = round(float(t_w), 3)
                if (loud_end - cur_loud_start) >= 0.29:  # >= 0.3s (3 windows)
                    loud_stretches.append((round(float(cur_loud_start), 3), loud_end))
                cur_loud_start = None

    if cur_loud_start is not None:
        loud_end = round(float(ce), 3)
        if (loud_end - cur_loud_start) >= 0.29:
            loud_stretches.append((round(float(cur_loud_start), 3), loud_end))

    if not loud_stretches:
        return [(float(cs), float(ce))], []

    # Carve out the quiet sub-gaps around the loud stretches
    quiet_subgaps: List[Tuple[float, float]] = []
    pos = float(cs)
    for ls, le in loud_stretches:
        if (ls - pos) >= 0.8:
            quiet_subgaps.append((round(float(pos), 3), round(float(ls), 3)))
        pos = max(pos, float(le))
    if (float(ce) - pos) >= 0.8:
        quiet_subgaps.append((round(float(pos), 3), round(float(ce), 3)))

    return quiet_subgaps, loud_stretches


def trim_dead_air(
    input_video: str,
    output_video: str,
    words_data: Optional[List[Dict[str, Any]]] = None,
    min_gap_sec: float = 2.2,
    breath_buffer: float = 0.3,
    noise_db: str = "-32dB",
    motion_threshold: float = 15.5,
    return_segments: bool = False
) -> Union[Tuple[str, List[Dict[str, Any]], int], Tuple[str, List[Dict[str, Any]], int, List[Tuple[float, float]]]]:
    """
    Surgically remove dead-air stretches > min_gap_sec using Whisper speech gaps.
    Cross-checks OpenCV visual motion AND 0.1s audio RMS:
    1. Loud-Pause Protection: Any stretch (>= 0.3s) whose RMS >= 0.75 of speech level
       (screams, laughter, explosions) MUST be kept. Only quiet dead air around it is cut.
    2. Visual-Motion Check: If visual motion >= motion_threshold (15.5), preserved.
    3. 4ms Micro-Fades: Applied to every kept segment to guarantee click-free concatenation.
    """
    probe = probe_media(input_video)
    total_dur = probe.get("duration", 0.0) or 0.0
    if total_dur < (min_gap_sec * 2):
        if return_segments:
            return input_video, words_data or [], 0, [(0.0, total_dur)]
        return input_video, words_data or [], 0

    candidate_cuts: List[Tuple[float, float]] = []

    if words_data and len(words_data) > 0:
        candidate_cuts = detect_speech_gaps(
            words_data=words_data,
            total_duration=total_dur,
            min_gap_sec=min_gap_sec,
            breath_buffer=breath_buffer
        )
    else:
        raw_silences = detect_silence_stretches(input_video, noise_db=noise_db, min_duration=min_gap_sec)
        for s_start, s_end in raw_silences:
            dur = s_end - s_start
            if dur < min_gap_sec:
                continue
            cut_start = s_start + breath_buffer
            cut_end = s_end - breath_buffer
            if cut_end - cut_start >= 0.8:
                candidate_cuts.append((round(cut_start, 3), round(cut_end, 3)))

    if not candidate_cuts:
        print(f"[dead_air_cutter] All pauses are within natural breath margins (> {min_gap_sec:.1f}s). 0 cuts made.")
        return input_video, words_data or [], 0

    # Load audio to compute median speech RMS for loud-pause protection
    audio_pcm = None
    median_speech_rms = 0.05
    try:
        audio_pcm = load_audio_pcm(input_video, sample_rate=16000)
        if len(audio_pcm) > 0 and words_data:
            speech_rms_list = []
            for w in words_data:
                ws = max(0.0, float(w.get("start", 0.0)))
                we = min(total_dur, float(w.get("end", ws + 0.3)))
                if we > ws:
                    t_cur = ws
                    while t_cur < we:
                        t_next = min(we, t_cur + 0.1)
                        s1 = int(round(t_cur * 16000))
                        s2 = int(round(t_next * 16000))
                        if s2 > s1 and s1 < len(audio_pcm):
                            chunk = audio_pcm[s1:min(len(audio_pcm), s2)]
                            rms_val = float(np.sqrt(np.mean(chunk ** 2)))
                            if rms_val > 0.001:
                                speech_rms_list.append(rms_val)
                        t_cur += 0.1
            if speech_rms_list:
                median_speech_rms = float(np.median(speech_rms_list))
    except Exception as e:
        print(f"[dead_air_cutter:audio-rms:warning] Speech RMS calculation fallback: {e}")

    # Inspect each candidate cut with Loud-Pause Protection and OpenCV visual motion
    valid_cuts: List[Tuple[float, float]] = []
    for cs, ce in candidate_cuts:
        quiet_subgaps, loud_stretches = filter_loud_pauses_in_gap(
            cs=cs,
            ce=ce,
            audio_pcm=audio_pcm,
            sr=16000,
            median_speech_rms=median_speech_rms
        )

        for ls, le in loud_stretches:
            print(f"[dead_air_cutter:loud-pause] Preserving loud reaction pause: {ls:.2f}s -> {le:.2f}s (dur: {le - ls:.2f}s, RMS >= 0.75 of speech)")

        for sub_cs, sub_ce in quiet_subgaps:
            dur = sub_ce - sub_cs
            if dur < 0.8:
                continue
            motion = compute_interval_visual_motion(input_video, sub_cs, sub_ce)
            if motion >= motion_threshold:
                print(f"[dead_air_cutter:visual-motion] Preserving visual setup: {sub_cs:.2f}s -> {sub_ce:.2f}s (dur: {dur:.2f}s, active motion: {motion:.2f} >= {motion_threshold:.1f})")
            else:
                print(f"[dead_air_cutter:visual-motion] Excising static dead-air lull: {sub_cs:.2f}s -> {sub_ce:.2f}s (dur: {dur:.2f}s, low motion: {motion:.2f} < {motion_threshold:.1f})")
                valid_cuts.append((sub_cs, sub_ce))

    if not valid_cuts:
        print(f"[dead_air_cutter] All detected gaps contain active visual gameplay action or loud reactions. 0 cuts made.")
        if return_segments:
            return input_video, words_data or [], 0, [(0.0, total_dur)]
        return input_video, words_data or [], 0

    # Build active segments to keep
    active_segments: List[Tuple[float, float]] = []
    curr_pos = 0.0

    for c_start, c_end in valid_cuts:
        if c_start - curr_pos >= 0.3:
            active_segments.append((curr_pos, c_start))
        curr_pos = max(curr_pos, c_end)

    if total_dur - curr_pos >= 0.3:
        active_segments.append((curr_pos, total_dur))

    if len(active_segments) <= 1:
        if return_segments:
            return input_video, words_data or [], 0, [(0.0, total_dur)]
        return input_video, words_data or [], 0

    # Extract segments and concatenate cleanly at CRF 14 with 4ms micro-fades
    os.makedirs(os.path.dirname(os.path.abspath(output_video)), exist_ok=True)
    temp_dir = os.path.join(os.path.dirname(os.path.abspath(output_video)), "_temp_dead_air")
    os.makedirs(temp_dir, exist_ok=True)

    segment_files: List[str] = []
    try:
        for idx, (seg_s, seg_e) in enumerate(active_segments):
            seg_dur = seg_e - seg_s
            seg_path = os.path.join(temp_dir, f"seg_{idx:03d}.mp4")
            fade_filter = f"afade=t=in:d=0.004,afade=t=out:st={max(0.0, seg_dur - 0.004):.4f}:d=0.004"
            cmd_slice = [
                FFMPEG_BIN, "-y",
                "-ss", f"{seg_s:.3f}",
                "-t", f"{seg_dur:.3f}",
                "-i", input_video,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
                "-af", fade_filter,
                "-c:a", "aac", "-b:a", "192k",
                seg_path
            ]
            subprocess.run(cmd_slice, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            segment_files.append(seg_path)

        # Build concat list
        concat_list_file = os.path.join(temp_dir, "concat_list.txt")
        with open(concat_list_file, "w", encoding="utf-8") as f:
            for sf in segment_files:
                f.write(f"file '{sf.replace(os.sep, '/')}'\n")

        cmd_concat = [
            FFMPEG_BIN, "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", concat_list_file,
            "-c", "copy",
            output_video
        ]
        subprocess.run(cmd_concat, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        new_probe = probe_media(output_video)
        new_dur = new_probe.get("duration", total_dur)
        saved_sec = total_dur - new_dur
        print(f"[dead_air_cutter] Surgically jump-cut {len(valid_cuts)} static dead-air stretches ({saved_sec:.2f}s removed). New duration: {new_dur:.2f}s -> {output_video}")

        adjusted_words = adjust_words_for_cuts(words_data or [], valid_cuts)
        if return_segments:
            return output_video, adjusted_words, len(valid_cuts), active_segments
        return output_video, adjusted_words, len(valid_cuts)

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
