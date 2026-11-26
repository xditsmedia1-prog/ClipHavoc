"""
workflow/core/facecam_detect.py

Smarter Clean-Room Streamer Facecam Detector:
  1. Checks profiles/creators.json first for a saved verified crop.
  2. Otherwise samples 14 frames across the video:
     - 320x180 Sobel edges static in >= 75% of frames to locate bordered webcam overlays.
     - 640x360 OpenCV YuNet ONNX (if present) with safe OpenCV Haar/DNN fallback.
     - Rejects static logos/avatars/blank frames via temporal-variance is_live threshold (std >= 0.35).
     - Borderless corner-face fallback: if a face is stable in the same corner across >= 60%
       of frames, computes a padded box automatically for green-screen streamers.
     - Applies ~0.6% border inset margin to shave off neon webcam borders.
  3. When found=False, detect_facecam_crop() returns None so remotion_bridge.py
     falls back safely to full_game instead of cropping gameplay sky.
"""

import glob
import json
import math
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN, probe_media

DEFAULT_CREATORS_PATH = os.path.join(_REPO_ROOT, "profiles", "creators.json")
DEFAULT_CASCADE_PATH = os.path.join(_REPO_ROOT, "assets", "haarcascade_frontalface_default.xml")

SAMPLE_FRAME_COUNT = 14
SOBEL_W, SOBEL_H = 320, 180
DETECT_W, DETECT_H = 640, 360
STATIC_EDGE_RATIO = 0.75
LIVE_TEMPORAL_STD_THRESHOLD = 0.35
BORDERLESS_CORNER_RATIO = 0.60
BORDER_INSET_PCT = 0.006


def _normalize_crop_dict(raw: Dict[str, Any], apply_inset: bool = False) -> Dict[str, float]:
    """Normalize crop into {x, y, w, h} (and compatible xPct/yPct/wPct/hPct)."""
    x = float(raw.get("x", raw.get("xPct", 0.0)))
    y = float(raw.get("y", raw.get("yPct", 0.0)))
    w = float(raw.get("w", raw.get("wPct", 0.25)))
    h = float(raw.get("h", raw.get("hPct", 0.28)))

    if apply_inset:
        inset = BORDER_INSET_PCT
        new_x = max(0.0, min(0.95, x + inset))
        new_y = max(0.0, min(0.95, y + inset))
        new_w = max(0.05, min(1.0 - new_x, w - 2.0 * inset))
        new_h = max(0.05, min(1.0 - new_y, h - 2.0 * inset))
        x, y, w, h = new_x, new_y, new_w, new_h

    x = round(max(0.0, min(0.98, x)), 4)
    y = round(max(0.0, min(0.98, y)), 4)
    w = round(max(0.05, min(1.0 - x, w)), 4)
    h = round(max(0.05, min(1.0 - y, h)), 4)

    return {
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "xPct": x,
        "yPct": y,
        "wPct": w,
        "hPct": h,
    }


def lookup_creator_facecam(
    streamer_name: Optional[str],
    creators_path: Optional[str] = None,
) -> Optional[Dict[str, float]]:
    """Check profiles/creators.json for a saved streamer facecam crop."""
    if not streamer_name or not streamer_name.strip():
        return None
    c_path = creators_path or DEFAULT_CREATORS_PATH
    if not os.path.isfile(c_path):
        return None

    try:
        with open(c_path, "r", encoding="utf-8") as f:
            creators = json.load(f).get("creators", {})
    except Exception:
        return None

    target = streamer_name.strip().lower()
    # 1. Exact key or creator name match
    for key, val in creators.items():
        name_field = str(val.get("name", "")).strip().lower()
        handle_field = str(val.get("handle", "")).strip().lower().lstrip("@")
        if target in (key.lower(), name_field, handle_field):
            crop = val.get("facecam_crop")
            if isinstance(crop, dict):
                return _normalize_crop_dict(crop, apply_inset=True)

    # 2. Substring fallback
    for key, val in creators.items():
        if key.lower() in target or target in key.lower():
            crop = val.get("facecam_crop")
            if isinstance(crop, dict):
                return _normalize_crop_dict(crop, apply_inset=True)

    return None


def _sample_video_frames(video_path: str, num_frames: int = SAMPLE_FRAME_COUNT) -> List[np.ndarray]:
    """
    Sample `num_frames` BGR frames evenly across `video_path`.
    Uses cv2.VideoCapture first, with FFmpeg pipe fallback for AV1/VP9/HEVC resilience.
    """
    if not os.path.isfile(video_path):
        return []

    frames: List[np.ndarray] = []
    cap = cv2.VideoCapture(video_path)
    if cap.isOpened():
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames >= 2:
            indices = np.linspace(0, total_frames - 1, num=num_frames, dtype=int)
            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
                ok, frm = cap.read()
                if ok and frm is not None and frm.size > 0:
                    frames.append(frm)
        else:
            # Duration-based fallback
            try:
                info = probe_media(video_path)
                dur = float(info.get("duration", 10.0) or 10.0)
            except Exception:
                dur = 10.0
            times = np.linspace(min(0.2, dur * 0.05), max(0.3, dur * 0.95), num=num_frames)
            for t in times:
                cap.set(cv2.CAP_PROP_POS_MSEC, float(t) * 1000.0)
                ok, frm = cap.read()
                if ok and frm is not None and frm.size > 0:
                    frames.append(frm)
        cap.release()

    if len(frames) >= 4:
        return frames

    # FFmpeg fallback if OpenCV couldn't decode container
    try:
        info = probe_media(video_path)
        dur = float(info.get("duration", 10.0) or 10.0)
    except Exception:
        dur = 10.0

    frames = []
    times = np.linspace(min(0.2, dur * 0.05), max(0.3, dur * 0.95), num=num_frames)
    for t in times:
        cmd = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-ss", f"{float(t):.3f}",
            "-i", video_path,
            "-vframes", "1",
            "-f", "image2pipe",
            "-vcodec", "png",
            "-",
        ]
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
            if proc.stdout:
                arr = np.frombuffer(proc.stdout, dtype=np.uint8)
                img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if img is not None:
                    frames.append(img)
        except Exception:
            continue

    return frames


def _find_yunet_model() -> Optional[str]:
    """Locate OpenCV YuNet ONNX model in assets/ or standard cache if present."""
    search_patterns = [
        os.path.join(_REPO_ROOT, "assets", "*yunet*.onnx"),
        os.path.join(_REPO_ROOT, "models", "*yunet*.onnx"),
        os.path.join(os.path.expanduser("~"), ".cache", "**", "*yunet*.onnx"),
    ]
    for pat in search_patterns:
        matches = glob.glob(pat, recursive="**" in pat)
        for m in matches:
            if os.path.isfile(m) and os.path.getsize(m) > 10_000:
                return m
    return None


def _find_dnn_face_model() -> Optional[Tuple[str, str]]:
    """Locate OpenCV DNN SSD face model (prototxt + caffemodel) if present."""
    search_roots = [os.path.join(_REPO_ROOT, "assets"), os.path.join(_REPO_ROOT, "models")]
    for root in search_roots:
        if not os.path.isdir(root):
            continue
        protos = glob.glob(os.path.join(root, "*deploy*.prototxt*"))
        caffes = glob.glob(os.path.join(root, "*res10*.caffemodel"))
        if protos and caffes:
            return protos[0], caffes[0]
    return None


def _load_face_detector() -> Tuple[str, Any]:
    """
    Load 640x360 OpenCV YuNet ONNX detector if present,
    with safe OpenCV Haar / DNN fallback (compatible with OpenCV 4.x and 5.x).
    """
    yunet_path = _find_yunet_model()
    if yunet_path and hasattr(cv2, "FaceDetectorYN"):
        try:
            det = cv2.FaceDetectorYN.create(
                yunet_path,
                "",
                (DETECT_W, DETECT_H),
                score_threshold=0.65,
                nms_threshold=0.3,
                top_k=5,
            )
            return "yunet", det
        except Exception:
            pass

    cascade_cls = getattr(cv2, "CascadeClassifier", None)
    if cascade_cls is not None:
        cascade_candidates = [DEFAULT_CASCADE_PATH]
        if hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
            cascade_candidates.append(
                os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            )
        for c_path in cascade_candidates:
            if c_path and os.path.isfile(c_path):
                try:
                    cc = cascade_cls(c_path)
                    if not cc.empty():
                        return "haar", cc
                except Exception:
                    continue

    dnn_pair = _find_dnn_face_model()
    if dnn_pair and hasattr(cv2, "dnn"):
        try:
            net = cv2.dnn.readNetFromCaffe(dnn_pair[0], dnn_pair[1])
            return "dnn", net
        except Exception:
            pass

    return "none", None


def _detect_faces_640x360(
    frame_bgr: np.ndarray,
    detector_kind: str,
    detector: Any,
) -> List[Tuple[float, float, float, float]]:
    """
    Detect faces on a 640x360 frame, returning normalized (x, y, w, h) boxes in [0..1].
    """
    if detector is None or detector_kind == "none":
        return []

    resized = cv2.resize(frame_bgr, (DETECT_W, DETECT_H), interpolation=cv2.INTER_AREA)
    boxes: List[Tuple[float, float, float, float]] = []

    if detector_kind == "yunet":
        try:
            detector.setInputSize((DETECT_W, DETECT_H))
            _, faces = detector.detect(resized)
            if faces is not None:
                for row in faces:
                    x, y, w, h = float(row[0]), float(row[1]), float(row[2]), float(row[3])
                    if w > 8 and h > 8:
                        boxes.append((x / DETECT_W, y / DETECT_H, w / DETECT_W, h / DETECT_H))
        except Exception:
            return []
    elif detector_kind == "haar":
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        faces = detector.detectMultiScale(
            gray,
            scaleFactor=1.12,
            minNeighbors=4,
            minSize=(22, 22),
        )
        if faces is not None and len(faces) > 0:
            for (x, y, w, h) in faces:
                boxes.append((
                    float(x) / DETECT_W,
                    float(y) / DETECT_H,
                    float(w) / DETECT_W,
                    float(h) / DETECT_H,
                ))
    elif detector_kind == "dnn":
        try:
            blob = cv2.dnn.blobFromImage(
                cv2.resize(resized, (300, 300)),
                1.0,
                (300, 300),
                (104.0, 177.0, 123.0),
            )
            detector.setInput(blob)
            detections = detector.forward()
            for i in range(detections.shape[2]):
                conf = float(detections[0, 0, i, 2])
                if conf >= 0.55:
                    x1, y1, x2, y2 = detections[0, 0, i, 3:7]
                    bx = max(0.0, min(1.0, float(x1)))
                    by = max(0.0, min(1.0, float(y1)))
                    bw = max(0.0, min(1.0 - bx, float(x2) - bx))
                    bh = max(0.0, min(1.0 - by, float(y2) - by))
                    if bw > 0.03 and bh > 0.03:
                        boxes.append((bx, by, bw, bh))
        except Exception:
            return []

    return boxes


def _compute_roi_temporal_std(
    frames_bgr: List[np.ndarray],
    box: Tuple[float, float, float, float],
) -> float:
    """
    Compute mean pixel-wise temporal standard deviation (0..255 scale) inside a normalized ROI.
    Rejects static logos/avatars/blank frames where std < 0.35.
    """
    if len(frames_bgr) < 2:
        return 0.0

    bx, by, bw, bh = box
    rois: List[np.ndarray] = []
    for frm in frames_bgr:
        small = cv2.resize(frm, (SOBEL_W, SOBEL_H), interpolation=cv2.INTER_AREA)
        x1 = max(0, min(SOBEL_W - 2, int(round(bx * SOBEL_W))))
        y1 = max(0, min(SOBEL_H - 2, int(round(by * SOBEL_H))))
        x2 = max(x1 + 2, min(SOBEL_W, int(round((bx + bw) * SOBEL_W))))
        y2 = max(y1 + 2, min(SOBEL_H, int(round((by + bh) * SOBEL_H))))
        gray_roi = cv2.cvtColor(small[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype(np.float32)
        rois.append(gray_roi)

    if len(rois) < 2:
        return 0.0
    stack = np.stack(rois, axis=0)
    return float(np.mean(np.std(stack, axis=0)))


def _detect_static_sobel_boxes(frames_bgr: List[np.ndarray]) -> List[Tuple[float, float, float, float]]:
    """
    Compute 320x180 Sobel edges static in >= 75% of sampled frames
    to locate rectangular webcam overlay borders near frame edges/corners.
    Returns normalized (x, y, w, h) candidate boxes.
    """
    if len(frames_bgr) < 2:
        return []

    edge_accum = np.zeros((SOBEL_H, SOBEL_W), dtype=np.float32)
    for frm in frames_bgr:
        small = cv2.resize(frm, (SOBEL_W, SOBEL_H), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)
        edge_accum += (mag >= 45.0).astype(np.float32)

    min_frames = math.ceil(STATIC_EDGE_RATIO * len(frames_bgr))
    static_mask = (edge_accum >= min_frames).astype(np.uint8) * 255
    # Close tiny gaps along webcam frame borders
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(static_mask, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates: List[Tuple[float, float, float, float]] = []

    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        nx, ny, nw, nh = x / SOBEL_W, y / SOBEL_H, w / SOBEL_W, h / SOBEL_H
        # Webcam overlay bounds: 12%..48% width, 12%..55% height, reasonable aspect
        if not (0.12 <= nw <= 0.48 and 0.12 <= nh <= 0.55):
            continue
        aspect = (nw * 16.0) / max(1e-6, nh * 9.0)
        if not (0.55 <= aspect <= 2.4):
            continue
        # Must touch or sit near left/right edge of frame (where streamer cams live)
        near_edge = (nx <= 0.08) or (nx + nw >= 0.92) or (ny <= 0.08) or (ny + nh >= 0.92)
        if not near_edge:
            continue
        candidates.append((nx, ny, nw, nh))

    candidates.sort(key=lambda b: b[2] * b[3], reverse=True)
    return candidates


def _corner_bucket(cx: float, cy: float) -> str:
    horiz = "L" if cx < 0.40 else ("R" if cx > 0.60 else "C")
    vert = "T" if cy < 0.45 else "B"
    return f"{vert}{horiz}"


def _pad_face_to_webcam_box(
    fx: float,
    fy: float,
    fw: float,
    fh: float,
    bucket: str,
) -> Tuple[float, float, float, float]:
    """Expand a detected face box into a natural padded webcam crop."""
    cx = fx + fw / 2.0
    cy = fy + fh / 2.0

    target_w = max(0.18, min(0.32, fw * 3.2))
    target_h = max(0.22, min(0.42, fh * 2.6))

    headroom = 0.55 if bucket.startswith("T") else 0.45
    x1 = max(0.0, cx - target_w / 2.0)
    y1 = max(0.0, fy - fh * headroom)
    if x1 + target_w > 1.0:
        x1 = max(0.0, 1.0 - target_w)
    if y1 + target_h > 1.0:
        y1 = max(0.0, 1.0 - target_h)
    return (x1, y1, min(target_w, 1.0 - x1), min(target_h, 1.0 - y1))


def detect_facecam(
    video_path: Optional[str] = None,
    streamer_name: Optional[str] = None,
    creators_path: Optional[str] = None,
    frames: Optional[List[np.ndarray]] = None,
) -> Dict[str, Any]:
    """
    Detect streamer facecam crop and verify it is live (not a static logo/avatar/blank frame).

    Returns dict:
      {
        "found": bool,
        "crop": {"x", "y", "w", "h", "xPct", "yPct", "wPct", "hPct"} | None,
        "is_live": bool,
        "temporal_std": float,
        "source": str,
        "position": "top" | "bottom" | "none"
      }
    """
    # 1. Check profiles/creators.json first
    saved_crop = lookup_creator_facecam(streamer_name, creators_path=creators_path)
    if saved_crop is not None:
        pos = "bottom" if saved_crop["y"] >= 0.50 else "top"
        return {
            "found": True,
            "crop": saved_crop,
            "is_live": True,
            "temporal_std": 1.0,
            "source": "creators.json",
            "position": pos,
        }

    # 2. Sample 14 frames
    sampled = list(frames) if frames is not None else (
        _sample_video_frames(video_path, SAMPLE_FRAME_COUNT) if video_path else []
    )
    if len(sampled) < 2:
        return {
            "found": False,
            "crop": None,
            "is_live": False,
            "temporal_std": 0.0,
            "source": "no_frames",
            "position": "none",
        }

    # Quick global blank/static frame check
    global_std = _compute_roi_temporal_std(sampled, (0.0, 0.0, 1.0, 1.0))

    detector_kind, detector = _load_face_detector()

    # Collect per-frame face detections at 640x360
    all_faces: List[Tuple[int, Tuple[float, float, float, float]]] = []
    for f_idx, frm in enumerate(sampled):
        for fb in _detect_faces_640x360(frm, detector_kind, detector):
            all_faces.append((f_idx, fb))

    # 3. Sobel static-border candidate boxes (edges static in >= 75% of frames)
    sobel_boxes = _detect_static_sobel_boxes(sampled)
    for box in sobel_boxes:
        bx, by, bw, bh = box
        t_std = _compute_roi_temporal_std(sampled, box)
        if t_std < LIVE_TEMPORAL_STD_THRESHOLD:
            # Reject static logos / avatars / frozen HUD panels
            continue

        # Confirm with face inside box if detector available, or strong Sobel+live motion
        faces_inside = [
            fb for (_, fb) in all_faces
            if (bx <= fb[0] + fb[2] / 2.0 <= bx + bw) and (by <= fb[1] + fb[3] / 2.0 <= by + bh)
        ]
        if faces_inside or (detector_kind == "none" and global_std >= LIVE_TEMPORAL_STD_THRESHOLD):
            norm_crop = _normalize_crop_dict(
                {"x": bx, "y": by, "w": bw, "h": bh},
                apply_inset=True,
            )
            pos = "bottom" if norm_crop["y"] >= 0.50 else "top"
            return {
                "found": True,
                "crop": norm_crop,
                "is_live": True,
                "temporal_std": round(t_std, 4),
                "source": f"sobel+{detector_kind}",
                "position": pos,
            }

    # 4. Borderless corner-face fallback (face stable in same corner across >= 60% of frames)
    if all_faces:
        buckets: Dict[str, List[Tuple[int, Tuple[float, float, float, float]]]] = {}
        for f_idx, fb in all_faces:
            cx = fb[0] + fb[2] / 2.0
            cy = fb[1] + fb[3] / 2.0
            b_key = _corner_bucket(cx, cy)
            # Only corner/edge buckets (ignore pure center gameplay characters)
            if b_key.endswith("C"):
                continue
            buckets.setdefault(b_key, []).append((f_idx, fb))

        best_bucket = None
        best_unique_frames = 0
        for b_key, items in buckets.items():
            uniq = len({f_idx for f_idx, _ in items})
            if uniq > best_unique_frames:
                best_unique_frames = uniq
                best_bucket = b_key

        min_req = math.ceil(BORDERLESS_CORNER_RATIO * len(sampled))
        if best_bucket and best_unique_frames >= min_req:
            cluster = [fb for _, fb in buckets[best_bucket]]
            med_fx = float(np.median([b[0] for b in cluster]))
            med_fy = float(np.median([b[1] for b in cluster]))
            med_fw = float(np.median([b[2] for b in cluster]))
            med_fh = float(np.median([b[3] for b in cluster]))

            padded = _pad_face_to_webcam_box(med_fx, med_fy, med_fw, med_fh, best_bucket)
            t_std = _compute_roi_temporal_std(sampled, padded)
            if t_std >= LIVE_TEMPORAL_STD_THRESHOLD:
                norm_crop = _normalize_crop_dict(
                    {"x": padded[0], "y": padded[1], "w": padded[2], "h": padded[3]},
                    apply_inset=True,
                )
                pos = "bottom" if norm_crop["y"] >= 0.50 else "top"
                return {
                    "found": True,
                    "crop": norm_crop,
                    "is_live": True,
                    "temporal_std": round(t_std, 4),
                    "source": f"borderless_{best_bucket}_{detector_kind}",
                    "position": pos,
                }

    return {
        "found": False,
        "crop": None,
        "is_live": False,
        "temporal_std": round(global_std, 4),
        "source": "not_found",
        "position": "none",
    }


def detect_facecam_crop(
    video_path: Optional[str] = None,
    streamer_name: Optional[str] = None,
    creators_path: Optional[str] = None,
    frames: Optional[List[np.ndarray]] = None,
) -> Optional[Dict[str, float]]:
    """
    Convenience wrapper returning normalized crop dict {x, y, w, h, xPct, yPct, wPct, hPct},
    or None when found=False so remotion_bridge.py falls back safely to full_game.
    """
    res = detect_facecam(
        video_path=video_path,
        streamer_name=streamer_name,
        creators_path=creators_path,
        frames=frames,
    )
    if not res.get("found"):
        return None
    return res.get("crop")
