"""
workflow/layout_ranges.py

Layout Ranges Sidecar & Blurred-Background Guard:
- Manages per-scene dynamic layout ranges (e.g. split_50_50, split_42_58, fullscreen, blurred_pillarbox).
- Provides remap(ranges, kept_segments) to keep layout boundaries locked to video after dead-air trimming.
- Blurred-pillarbox guard: safe boxblur radius clamp, 0.42 height ratio floor, and source_already_fits() bypass.
"""

from typing import List, Dict, Any, Tuple, Optional


# Layout constants
GENERAL_CONTENT_HEIGHT_RATIO = 0.42  # Minimum foreground height ratio for 16:9 in 9:16 pillarbox
TARGET_WIDTH = 1080
TARGET_HEIGHT = 1920


def source_already_fits(source_w: int, source_h: int, target_w: int = TARGET_WIDTH, target_h: int = TARGET_HEIGHT) -> bool:
    """
    Checks if source input is already vertical (e.g. 9:16 aspect ratio <= 0.585).
    Vertical inputs pass straight through without shrinking or letterboxing.
    """
    if source_h <= 0 or source_w <= 0:
        return False
    aspect = source_w / float(source_h)
    target_aspect = target_w / float(target_h)  # 0.5625
    return aspect <= (target_aspect + 0.02)


def compute_boxblur_radius(target_w: int = TARGET_WIDTH) -> int:
    """
    Enforces safe boxblur radius clamp: max(2, min(28, target_w // 4 - 1)).
    Guarantees zero FFmpeg boxblur dimension overflow crashes.
    """
    return max(2, min(28, (target_w // 4) - 1))


def build_default_layout_ranges(duration_sec: float, default_layout: str = "split_50_50") -> List[Dict[str, Any]]:
    """
    Constructs initial monolithic layout range covering the entire clip duration.
    """
    clean_layout = default_layout.strip().lower().replace("-", "_")
    if clean_layout not in ("split_50_50", "split_42_58", "fullscreen", "blurred_pillarbox"):
        clean_layout = "split_50_50"

    return [
        {
            "start": 0.0,
            "end": round(float(duration_sec), 3),
            "layout": clean_layout,
            "content": [0.0, 1.0]
        }
    ]


def remap(ranges: List[Dict[str, Any]], kept_segments: List[Tuple[float, float]]) -> List[Dict[str, Any]]:
    """
    Remaps original layout range boundaries to the concatenated timeline after dead-air cutter trims gaps.
    Intersects each layout range with each kept segment [s_k, e_k].
    Merges adjacent contiguous segments sharing the same layout.
    """
    if not ranges or not kept_segments:
        return ranges

    remapped_raw: List[Dict[str, Any]] = []
    accum_time = 0.0

    for seg_start, seg_end in kept_segments:
        seg_dur = seg_end - seg_start
        if seg_dur <= 0.001:
            continue

        for r in ranges:
            r_start = float(r.get("start", 0.0))
            r_end = float(r.get("end", 0.0))

            overlap_start = max(r_start, seg_start)
            overlap_end = min(r_end, seg_end)

            if overlap_end > overlap_start + 0.001:
                new_start = accum_time + (overlap_start - seg_start)
                new_end = accum_time + (overlap_end - seg_start)
                remapped_raw.append({
                    "start": round(new_start, 3),
                    "end": round(new_end, 3),
                    "layout": r.get("layout", "split_50_50"),
                    "content": r.get("content", [0.0, 1.0])
                })

        accum_time += seg_dur

    if not remapped_raw:
        total_dur = sum(e - s for s, e in kept_segments)
        return build_default_layout_ranges(total_dur)

    # Sort by start time
    remapped_raw.sort(key=lambda x: x["start"])

    # Merge adjacent identical layout ranges
    merged: List[Dict[str, Any]] = []
    for item in remapped_raw:
        if not merged:
            merged.append(item)
        else:
            prev = merged[-1]
            if prev["layout"] == item["layout"] and abs(prev["end"] - item["start"]) < 0.02:
                prev["end"] = item["end"]
            else:
                merged.append(item)

    return merged


if __name__ == "__main__":
    # Test remap
    sample_ranges = [
        {"start": 0.0, "end": 10.0, "layout": "split_50_50", "content": [0.0, 1.0]},
        {"start": 10.0, "end": 20.0, "layout": "fullscreen", "content": [0.0, 1.0]}
    ]
    # Simulate a cut excising 5.0s to 7.0s
    kept = [(0.0, 5.0), (7.0, 20.0)]
    remapped = remap(sample_ranges, kept)
    print("Remapped ranges:", remapped)
    assert len(remapped) == 2
    assert remapped[0]["end"] == 8.0  # 5s + (10 - 7)s = 8s
    assert remapped[1]["start"] == 8.0
    assert remapped[1]["end"] == 18.0
    print("remap test PASSED!")

    # Test guards
    assert source_already_fits(1080, 1920) is True
    assert source_already_fits(1920, 1080) is False
    assert compute_boxblur_radius(1080) == 28
    print("Guards test PASSED!")
