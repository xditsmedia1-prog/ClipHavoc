"""
workflow/core/storage_cleaner.py

Step 4C: Complete Multi-Select Video & Temp Storage Cleaner Engine.
Shared by FastAPI (`studio_server.py`) and Terminal CLI (`workflow/cleanup.py`):
  - `inspect_clip_footprint(clip_id, repo_root)`: exact byte/MB totals and file
    breakdown across output/shorts, output/tmp, remotion/public/job, and linked
    raw source VODs / uploads (with `shared_with_other_clips` reference check).
  - `delete_clips(clip_ids, delete_unreferenced_raw=True, active_clip_ids=None)`:
    atomic, lock-retried, path-contained deletion + reference-counted raw cleanup
    + safe SQLite cleanup (`publish_jobs` non-uploading rows and completed jobs).
  - `scan_orphan_temp(...)` & `purge_orphan_temp(...)`: identifies and removes
    unreferenced downloads, temp slices, and remotion intermediates while strictly
    protecting jobs.sqlite3*, output/tmp/tokens/, live_radar_cache.json, and active work.
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|live/)([a-zA-Z0-9_-]{11})")


def _norm_abs(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _dir_stats(path: str) -> Tuple[int, List[str]]:
    """Return total bytes and file list under a directory (or single file)."""
    if not path or not os.path.exists(path):
        return 0, []
    if os.path.isfile(path):
        try:
            return os.path.getsize(path), [os.path.abspath(path)]
        except OSError:
            return 0, []
    total = 0
    files: List[str] = []
    for root, _, fns in os.walk(path):
        for fn in fns:
            fp = os.path.join(root, fn)
            files.append(os.path.abspath(fp))
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total, files


def _file_size(path: str) -> int:
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
    except OSError:
        pass
    return 0


def _bytes_to_mb(b: int) -> float:
    return round(b / (1024.0 * 1024.0), 2)


def _extract_yt_id(url_or_str: str) -> Optional[str]:
    if not url_or_str:
        return None
    m = _YT_ID_RE.search(str(url_or_str))
    if m:
        return m.group(1)
    clean = str(url_or_str).strip()
    if re.fullmatch(r"[a-zA-Z0-9_-]{11}", clean):
        return clean
    return None


def _is_under_dir(path: str, parent_dir: str) -> bool:
    p = _norm_abs(path)
    parent = _norm_abs(parent_dir)
    if p == parent:
        return False
    return p.startswith(parent + os.sep)


def _is_protected_path(path: str, repo_root: str) -> bool:
    """Strictly protect SQLite DB, local OAuth tokens, live radar cache, SFX, and placeholders."""
    p = _norm_abs(path)
    tmp_dir = os.path.join(repo_root, "output", "tmp")
    protected_exact = {
        _norm_abs(os.path.join(tmp_dir, "jobs.sqlite3")),
        _norm_abs(os.path.join(tmp_dir, "jobs.sqlite3-wal")),
        _norm_abs(os.path.join(tmp_dir, "jobs.sqlite3-shm")),
        _norm_abs(os.path.join(tmp_dir, "live_radar_cache.json")),
        _norm_abs(os.path.join(tmp_dir, "_placeholder_16x9.png")),
        _norm_abs(os.path.join(repo_root, "output")),
        _norm_abs(os.path.join(repo_root, "output", "shorts")),
        _norm_abs(tmp_dir),
        _norm_abs(os.path.join(repo_root, "output", "candidates")),
        _norm_abs(os.path.join(repo_root, "output", "uploads")),
        _norm_abs(os.path.join(repo_root, "remotion", "public")),
        _norm_abs(os.path.join(repo_root, "remotion", "public", "job")),
    }
    if p in protected_exact:
        return True

    tokens_dir = _norm_abs(os.path.join(tmp_dir, "tokens"))
    if p == tokens_dir or p.startswith(tokens_dir + os.sep):
        return True

    sfx_dir = _norm_abs(os.path.join(repo_root, "remotion", "public", "sfx"))
    if p == sfx_dir or p.startswith(sfx_dir + os.sep):
        return True

    return False


def is_safe_deletable_path(path: str, repo_root: str = _REPO_ROOT) -> bool:
    """
    Allow deletion ONLY for resolved targets strictly inside:
      - `<repo_root>/output/` (excluding protected DB/tokens/cache roots)
      - `<repo_root>/remotion/public/<temp_subfolder>/` (such as `job/`)
    Never follow symlinks outside containment and never delete root directories.
    """
    if not path:
        return False
    abs_p = os.path.abspath(path)
    if os.path.islink(abs_p):
        return False
    real_p = os.path.realpath(abs_p)

    if _is_protected_path(abs_p, repo_root) or _is_protected_path(real_p, repo_root):
        return False

    output_dir = os.path.join(repo_root, "output")
    remotion_job_dir = os.path.join(repo_root, "remotion", "public", "job")
    remotion_tmp_dir = os.path.join(repo_root, "remotion", "public", "tmp")

    for allowed_root in (output_dir, remotion_job_dir, remotion_tmp_dir):
        if _is_under_dir(abs_p, allowed_root) and _is_under_dir(real_p, allowed_root):
            return True

    return False


def _remove_path_with_retry(
    path: str,
    repo_root: str,
    retries: int = 4,
    delay_sec: float = 0.2,
) -> Tuple[int, List[str], Optional[str]]:
    """Safely delete a file or directory with Windows file-lock retries."""
    if not path or not os.path.exists(path):
        return 0, [], None
    if not is_safe_deletable_path(path, repo_root):
        return 0, [], f"Blocked unsafe deletion path outside output/ or remotion/public/job/: {path}"

    total_bytes, files = _dir_stats(path)
    last_err: Optional[Exception] = None
    for attempt in range(max(1, retries)):
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.isfile(path):
                os.remove(path)
            return total_bytes, files, None
        except PermissionError as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(delay_sec * (attempt + 1))
        except OSError as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(delay_sec * (attempt + 1))

    return 0, [], f"Failed to delete {path}: {last_err}"


def _read_manifest(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _find_job_raw_sources(repo_root: str) -> Dict[str, Set[str]]:
    """
    Scan `jobs.sqlite3` to map clip_id -> linked raw input_source files or video_id temp folders
    inside `output/`.
    """
    mapping: Dict[str, Set[str]] = {}
    db_path = os.path.join(repo_root, "output", "tmp", "jobs.sqlite3")
    if not os.path.isfile(db_path):
        return mapping

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000;")
        rows = conn.execute("SELECT payload_json, result_json FROM jobs").fetchall()
    except Exception:
        return mapping
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
            result = json.loads(row["result_json"] or "{}")
        except Exception:
            continue
        clip_ids: Set[str] = set()
        if payload.get("clip_id"):
            clip_ids.add(str(payload["clip_id"]))
        if result.get("clip_id"):
            clip_ids.add(str(result["clip_id"]))
        for cid in (result.get("clip_ids") or []):
            if cid:
                clip_ids.add(str(cid))
        if not clip_ids:
            continue

        raw_targets: Set[str] = set()
        inp = str(payload.get("input_source") or "").strip()
        if inp:
            yt_id = _extract_yt_id(inp)
            if yt_id:
                vid_tmp = os.path.join(repo_root, "output", "tmp", yt_id)
                if os.path.exists(vid_tmp):
                    raw_targets.add(os.path.abspath(vid_tmp))
            elif yt_id is None:
                cand_inp = inp if os.path.isabs(inp) else os.path.join(repo_root, inp)
                if os.path.exists(cand_inp) and is_safe_deletable_path(cand_inp, repo_root):
                    raw_targets.add(os.path.abspath(cand_inp))

        clip_b = str(payload.get("clip_b") or "").strip()
        if clip_b:
            cand_b = clip_b if os.path.isabs(clip_b) else os.path.join(repo_root, clip_b)
            if os.path.exists(cand_b) and is_safe_deletable_path(cand_b, repo_root):
                raw_targets.add(os.path.abspath(cand_b))

        for cid in clip_ids:
            mapping.setdefault(cid, set()).update(raw_targets)
    return mapping


def _extract_clip_refs(
    clip_id: str,
    manifest: Dict[str, Any],
    repo_root: str,
    job_raw_map: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """
    Collect own per-clip files/dirs AND linked raw source references for one clip.
    """
    shorts_dir = os.path.join(repo_root, "output", "shorts")
    tmp_dir = os.path.join(repo_root, "output", "tmp")
    remotion_pub = os.path.join(repo_root, "remotion", "public")
    remotion_job = os.path.join(remotion_pub, "job")

    own_paths: List[str] = []
    seen_own: Set[str] = set()

    def _add_own(p: Optional[str]) -> None:
        if not p:
            return
        ap = os.path.abspath(p)
        na = _norm_abs(ap)
        if na not in seen_own and os.path.exists(ap) and is_safe_deletable_path(ap, repo_root):
            seen_own.add(na)
            own_paths.append(ap)

    # 1. Final shorts artifacts
    for suffix in (".mp4", ".srt", ".manifest.json", "_metadata.json", "_sheet.jpg", "_source.mp4"):
        _add_own(os.path.join(shorts_dir, f"{clip_id}{suffix}"))

    # 2. Per-clip temp folders & manifest-declared clip-local files
    _add_own(os.path.join(tmp_dir, clip_id))
    _add_own(os.path.join(tmp_dir, f"{clip_id}_source"))
    if os.path.isdir(tmp_dir):
        for fn in os.listdir(tmp_dir):
            if fn.startswith(f"{clip_id}_") and fn != f"{clip_id}_source":
                _add_own(os.path.join(tmp_dir, fn))

    sfp = manifest.get("sourceFramePath")
    if sfp:
        sfp_str = str(sfp)
        ap_sfp = os.path.abspath(sfp_str if os.path.isabs(sfp_str) else os.path.join(repo_root, sfp_str))
        # Only treat parent as own if named after clip_id, otherwise add file itself
        if os.path.basename(os.path.dirname(ap_sfp)) != clip_id:
            _add_own(ap_sfp)

    scp = manifest.get("sourceClipPath")
    scp_str = str(scp) if scp else ""
    scp_abs = os.path.abspath(scp_str if os.path.isabs(scp_str) else os.path.join(repo_root, scp_str)) if scp_str else ""
    if scp_abs and os.path.exists(scp_abs) and is_safe_deletable_path(scp_abs, repo_root):
        parent_name = os.path.basename(os.path.dirname(scp_abs))
        if parent_name in (clip_id, f"{clip_id}_source"):
            _add_own(scp_abs)

    # 3. Matching remotion/public/job and remotion/public/tmp intermediates
    for rem_key in ("videoSrc", "topVideoSrc", "bottomVideoSrc", "bgmSrc"):
        rel = str(manifest.get(rem_key) or "").strip().lstrip("/\\")
        if rel:
            _add_own(os.path.join(remotion_pub, rel))

    comp_obj = manifest.get("comparison")
    if isinstance(comp_obj, dict):
        for ck in ("topSrc", "bottomSrc"):
            rel = str(comp_obj.get(ck) or "").strip().lstrip("/\\")
            if rel:
                _add_own(os.path.join(remotion_pub, rel))

    for beat in (manifest.get("storyBeats") or []):
        if isinstance(beat, dict):
            for bk in ("sourceSrc", "ttsAudio"):
                rel = str(beat.get(bk) or "").strip().lstrip("/\\")
                if rel:
                    _add_own(os.path.join(remotion_pub, rel))

    exact_rem_prefixes = (
        f"{clip_id}_source.",
        f"{clip_id}_facecam_pane.",
        f"{clip_id}_gameplay_pane.",
        f"{clip_id}_bgm.",
        f"{clip_id}_comp_",
        f"{clip_id}_beat_",
    )
    for rem_sub in (remotion_job, os.path.join(remotion_pub, "tmp")):
        if os.path.isdir(rem_sub):
            for fn in os.listdir(rem_sub):
                if fn.startswith(exact_rem_prefixes) or fn in (
                    f"{clip_id}.mp4",
                    f"{clip_id}.manifest.json",
                    clip_id,
                ):
                    _add_own(os.path.join(rem_sub, fn))

    # 4. Linked raw sources / shared VOD caches (may be shared with sibling clips)
    raw_refs: List[str] = []
    seen_raw: Set[str] = set()

    def _add_raw(p: Optional[str]) -> None:
        if not p:
            return
        ap = os.path.abspath(p)
        na = _norm_abs(ap)
        if na in seen_own or na in seen_raw:
            return
        if os.path.exists(ap) and is_safe_deletable_path(ap, repo_root):
            seen_raw.add(na)
            raw_refs.append(ap)

    for key in ("rawVideoPath", "rawSourcePath", "inputSource", "sourceVideoPath", "sourceClipPath"):
        val = str(manifest.get(key) or "").strip()
        if not val:
            continue
        ap = os.path.abspath(val if os.path.isabs(val) else os.path.join(repo_root, val))
        if key == "sourceClipPath":
            # Skip if already owned under tmp/<clip_id>/
            parent_dir = os.path.dirname(ap)
            parent_name = os.path.basename(parent_dir)
            if parent_name in (clip_id, f"{clip_id}_source"):
                continue
            # If inside output/tmp/<video_id>/..., also track that <video_id> dir or file
            if _is_under_dir(ap, tmp_dir):
                rel_parts = os.path.relpath(ap, tmp_dir).split(os.sep)
                if len(rel_parts) >= 2:
                    _add_raw(os.path.join(tmp_dir, rel_parts[0]))
                    continue
        if _is_under_dir(ap, os.path.join(repo_root, "output", "candidates")) or _is_under_dir(
            ap, os.path.join(repo_root, "output", "uploads")
        ) or _is_under_dir(ap, tmp_dir):
            _add_raw(ap)

    # Also check rawVideoDir if declared in manifest
    raw_dir = str(manifest.get("rawVideoDir") or "").strip()
    if raw_dir:
        _add_raw(raw_dir if os.path.isabs(raw_dir) else os.path.join(repo_root, raw_dir))

    if job_raw_map and clip_id in job_raw_map:
        for jp in job_raw_map[clip_id]:
            _add_raw(jp)

    return {"own": own_paths, "raw": raw_refs}


def _all_manifests_refs(
    repo_root: str,
    job_raw_map: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Dict[str, Any]]:
    shorts_dir = os.path.join(repo_root, "output", "shorts")
    out: Dict[str, Dict[str, Any]] = {}
    if not os.path.isdir(shorts_dir):
        return out
    jmap = job_raw_map if job_raw_map is not None else _find_job_raw_sources(repo_root)
    for fn in os.listdir(shorts_dir):
        if not fn.endswith(".manifest.json"):
            continue
        cid = fn[:-14]
        manifest = _read_manifest(os.path.join(shorts_dir, fn))
        refs = _extract_clip_refs(cid, manifest, repo_root, jmap)
        out[cid] = {"manifest": manifest, "own": refs["own"], "raw": refs["raw"]}
    return out


def inspect_clip_footprint(
    clip_id: str,
    repo_root: str = _REPO_ROOT,
    _all_refs: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Return exact byte/MB totals and file breakdown for `clip_id`, including
    per-clip files and whether linked raw source VODs are shared with siblings.
    """
    shorts_dir = os.path.join(repo_root, "output", "shorts")
    manifest_path = os.path.join(shorts_dir, f"{clip_id}.manifest.json")
    all_refs = _all_refs if _all_refs is not None else _all_manifests_refs(repo_root)

    if clip_id in all_refs:
        refs = all_refs[clip_id]
    else:
        manifest = _read_manifest(manifest_path)
        refs = _extract_clip_refs(clip_id, manifest, repo_root)

    own_bytes = 0
    own_files: List[str] = []
    for p in refs["own"]:
        b, fl = _dir_stats(p)
        own_bytes += b
        own_files.extend(fl)

    # Count references from OTHER clips to each linked raw path
    other_raw_norms: Set[str] = set()
    for other_cid, oinfo in all_refs.items():
        if other_cid == clip_id:
            continue
        for rp in oinfo["raw"]:
            other_raw_norms.add(_norm_abs(rp))

    raw_bytes = 0
    shared_raw_bytes = 0
    unreferenced_raw_bytes = 0
    raw_entries: List[Dict[str, Any]] = []
    shared_with_other_clips = False

    for rp in refs["raw"]:
        b, _ = _dir_stats(rp)
        is_shared = _norm_abs(rp) in other_raw_norms
        if is_shared:
            shared_with_other_clips = True
            shared_raw_bytes += b
        else:
            unreferenced_raw_bytes += b
        raw_bytes += b
        raw_entries.append(
            {
                "path": rp,
                "bytes": b,
                "mb": _bytes_to_mb(b),
                "shared_with_other_clips": is_shared,
            }
        )

    return {
        "clip_id": clip_id,
        "own_bytes": own_bytes,
        "own_mb": _bytes_to_mb(own_bytes),
        "own_paths": refs["own"],
        "own_files": own_files,
        "raw_bytes": raw_bytes,
        "raw_mb": _bytes_to_mb(raw_bytes),
        "shared_raw_bytes": shared_raw_bytes,
        "unreferenced_raw_bytes": unreferenced_raw_bytes,
        "unreferenced_raw_mb": _bytes_to_mb(unreferenced_raw_bytes),
        "shared_with_other_clips": shared_with_other_clips,
        "raw_entries": raw_entries,
        "total_bytes": own_bytes + unreferenced_raw_bytes,
        "total_mb": _bytes_to_mb(own_bytes + unreferenced_raw_bytes),
    }


def _cleanup_sqlite_for_deleted_clips(deleted_clips: List[str], repo_root: str) -> None:
    if not deleted_clips:
        return
    db_path = os.path.join(repo_root, "output", "tmp", "jobs.sqlite3")
    if not os.path.isfile(db_path):
        return

    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("BEGIN IMMEDIATE")
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        if "publish_jobs" in tables:
            placeholders = ",".join("?" for _ in deleted_clips)
            conn.execute(
                f"DELETE FROM publish_jobs WHERE clip_id IN ({placeholders}) AND status != 'uploading'",
                tuple(deleted_clips),
            )

        if "jobs" in tables:
            deleted_set = set(deleted_clips)
            rows = conn.execute(
                "SELECT id, status, payload_json, result_json FROM jobs WHERE status NOT IN ('queued', 'running')"
            ).fetchall()
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except Exception:
                    payload = {}
                try:
                    res = json.loads(r["result_json"] or "{}")
                except Exception:
                    res = {}
                res_cid = res.get("clip_id") or payload.get("clip_id")
                res_cids = list(res.get("clip_ids") or [])
                if res_cid in deleted_set or any(c in deleted_set for c in res_cids):
                    new_cids = [c for c in res_cids if c not in deleted_set]
                    if (res_cid in deleted_set or not res_cid) and not new_cids:
                        conn.execute("DELETE FROM jobs WHERE id = ?", (r["id"],))
                    else:
                        res["clip_ids"] = new_cids
                        if res_cid in deleted_set:
                            res.pop("clip_id", None)
                        conn.execute(
                            "UPDATE jobs SET result_json = ? WHERE id = ?",
                            (json.dumps(res), r["id"]),
                        )

        conn.execute("COMMIT")
    except Exception as exc:
        import sys
        print(f"[storage_cleaner:warning] SQLite cleanup error: {exc}", file=sys.stderr)
        if conn is not None:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def delete_clips(
    clip_ids: List[str],
    delete_unreferenced_raw: bool = True,
    active_clip_ids: Optional[Set[str]] = None,
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    """
    Delete selected clips and all per-clip temp/remotion files.
    Refuses active clips, protects paths outside output/ & remotion/public/job/,
    and deletes linked raw sources once NO remaining clip references them.
    """
    active_set = set(active_clip_ids or set())
    deleted_clips: List[str] = []
    skipped_active: List[str] = []
    deleted_files: List[str] = []
    freed_bytes = 0
    errors: List[str] = []

    jmap = _find_job_raw_sources(repo_root)
    all_refs = _all_manifests_refs(repo_root, job_raw_map=jmap)

    candidate_raw_paths: List[str] = []
    seen_cand_raw: Set[str] = set()

    for raw_cid in clip_ids:
        cid = os.path.basename(str(raw_cid).strip())
        if not cid:
            continue
        if cid in active_set:
            skipped_active.append(cid)
            continue

        info = all_refs.get(cid)
        if info is None:
            manifest_path = os.path.join(repo_root, "output", "shorts", f"{cid}.manifest.json")
            refs = _extract_clip_refs(cid, _read_manifest(manifest_path), repo_root, jmap)
        else:
            refs = info

        if delete_unreferenced_raw:
            for rp in refs["raw"]:
                nr = _norm_abs(rp)
                if nr not in seen_cand_raw:
                    seen_cand_raw.add(nr)
                    candidate_raw_paths.append(rp)

        clip_had_error = False
        for target_p in refs["own"]:
            b, files, err = _remove_path_with_retry(target_p, repo_root)
            freed_bytes += b
            deleted_files.extend(files)
            if err:
                errors.append(err)
                clip_had_error = True

        if not clip_had_error or cid not in all_refs:
            deleted_clips.append(cid)

    # Re-scan remaining manifests AFTER clip deletion to reference-count raw sources
    if delete_unreferenced_raw and candidate_raw_paths:
        remaining_refs = _all_manifests_refs(repo_root, job_raw_map=jmap)
        still_referenced: Set[str] = set()
        for rem_cid, rem_info in remaining_refs.items():
            for rp in rem_info["raw"]:
                still_referenced.add(_norm_abs(rp))
        # Also protect raw paths referenced by currently active clips
        for act_cid in active_set:
            for jp in jmap.get(act_cid, set()):
                still_referenced.add(_norm_abs(jp))

        for rp in candidate_raw_paths:
            if _norm_abs(rp) in still_referenced:
                continue
            b, files, err = _remove_path_with_retry(rp, repo_root)
            freed_bytes += b
            deleted_files.extend(files)
            if err:
                errors.append(err)

    _cleanup_sqlite_for_deleted_clips(deleted_clips, repo_root)

    return {
        "deleted_clips": deleted_clips,
        "skipped_active": skipped_active,
        "deleted_files": deleted_files,
        "deleted_file_count": len(deleted_files),
        "freed_bytes": freed_bytes,
        "freed_mb": _bytes_to_mb(freed_bytes),
        "errors": errors,
    }


def _collect_protected_active_job_paths(
    active_job_ids: Optional[Iterable[str]],
    active_clip_ids: Optional[Iterable[str]],
    repo_root: str,
) -> Set[str]:
    protected: Set[str] = set()
    tmp_dir = os.path.join(repo_root, "output", "tmp")
    for jid in (active_job_ids or []):
        if jid:
            protected.add(_norm_abs(os.path.join(tmp_dir, str(jid))))
    for cid in (active_clip_ids or []):
        if cid:
            protected.add(_norm_abs(os.path.join(tmp_dir, str(cid))))
            protected.add(_norm_abs(os.path.join(tmp_dir, f"{cid}_source")))
    return protected


def scan_orphan_temp(
    active_job_ids: Optional[Iterable[str]] = None,
    active_clip_ids: Optional[Iterable[str]] = None,
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    """
    Scan `output/tmp/`, `output/uploads/`, `output/candidates/`, `output/shorts/_temp*`,
    and `remotion/public/job/` for unreferenced temp directories & stale intermediates.
    Strictly excludes `jobs.sqlite3*`, `tokens/`, `live_radar_cache.json`, and
    anything referenced by existing manifests or active jobs/clips.
    """
    jmap = _find_job_raw_sources(repo_root)
    all_refs = _all_manifests_refs(repo_root, job_raw_map=jmap)

    referenced: Set[str] = set()
    for cid, info in all_refs.items():
        for p in info["own"] + info["raw"]:
            referenced.add(_norm_abs(p))

    referenced.update(_collect_protected_active_job_paths(active_job_ids, active_clip_ids, repo_root))

    def _is_referenced_or_parent_of_ref(path: str) -> bool:
        np = _norm_abs(path)
        if np in referenced:
            return True
        for r in referenced:
            if r.startswith(np + os.sep) or np.startswith(r + os.sep):
                return True
        return False

    orphan_paths: List[Dict[str, Any]] = []
    seen_orphans: Set[str] = set()

    def _add_orphan(p: str, category: str) -> None:
        ap = os.path.abspath(p)
        np = _norm_abs(ap)
        if np in seen_orphans:
            return
        if _is_protected_path(ap, repo_root) or not is_safe_deletable_path(ap, repo_root):
            return
        if _is_referenced_or_parent_of_ref(ap):
            return
        b, _ = _dir_stats(ap)
        if b == 0 and os.path.isfile(ap):
            return
        seen_orphans.add(np)
        orphan_paths.append({"path": ap, "category": category, "bytes": b, "mb": _bytes_to_mb(b)})

    # 1. Scan output/tmp/ top-level entries
    tmp_dir = os.path.join(repo_root, "output", "tmp")
    if os.path.isdir(tmp_dir):
        for fn in os.listdir(tmp_dir):
            _add_orphan(os.path.join(tmp_dir, fn), "tmp")

    # 2. Scan output/shorts/_temp and output/shorts/_temp_slices
    for sub in ("_temp", "_temp_slices"):
        sub_dir = os.path.join(repo_root, "output", "shorts", sub)
        if os.path.isdir(sub_dir):
            for fn in os.listdir(sub_dir):
                _add_orphan(os.path.join(sub_dir, fn), "shorts_temp")

    # 3. Scan output/uploads/ & output/candidates/
    for folder, cat in (("uploads", "uploads"), ("candidates", "candidates")):
        fdir = os.path.join(repo_root, "output", folder)
        if os.path.isdir(fdir):
            for fn in os.listdir(fdir):
                _add_orphan(os.path.join(fdir, fn), cat)

    # 4. Scan remotion/public/job/ and remotion/public/tmp/
    for sub_name, cat in (("job", "remotion_job"), ("tmp", "remotion_tmp")):
        rem_sub = os.path.join(repo_root, "remotion", "public", sub_name)
        if os.path.isdir(rem_sub):
            for fn in os.listdir(rem_sub):
                _add_orphan(os.path.join(rem_sub, fn), cat)

    total_bytes = sum(x["bytes"] for x in orphan_paths)
    return {
        "orphan_items": orphan_paths,
        "orphan_count": len(orphan_paths),
        "orphan_bytes": total_bytes,
        "orphan_mb": _bytes_to_mb(total_bytes),
    }


def purge_orphan_temp(
    active_job_ids: Optional[Iterable[str]] = None,
    active_clip_ids: Optional[Iterable[str]] = None,
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    scan = scan_orphan_temp(
        active_job_ids=active_job_ids,
        active_clip_ids=active_clip_ids,
        repo_root=repo_root,
    )
    freed_bytes = 0
    deleted_files: List[str] = []
    errors: List[str] = []

    for item in scan["orphan_items"]:
        b, files, err = _remove_path_with_retry(item["path"], repo_root)
        freed_bytes += b
        deleted_files.extend(files)
        if err:
            errors.append(err)

    return {
        "deleted_items": len(scan["orphan_items"]) - len(errors),
        "deleted_files": deleted_files,
        "deleted_file_count": len(deleted_files),
        "freed_bytes": freed_bytes,
        "freed_mb": _bytes_to_mb(freed_bytes),
        "errors": errors,
    }


def resolve_ai_cache_root(env_vals: Optional[Dict[str, str]] = None) -> str:
    """Resolve active AI cache directory from HF_HOME / TORCH_HOME with portable fallbacks."""
    env_map = env_vals or {}
    for var in ("HF_HOME", "TORCH_HOME"):
        val = (os.getenv(var) or env_map.get(var) or "").strip()
        if val:
            return os.path.abspath(val)
    if sys.platform == "win32" and os.path.exists(r"D:\ai-cache"):
        return r"D:\ai-cache"
    return os.path.join(os.path.expanduser("~"), ".cache", "huggingface")


def _drive_label_for_path(path_str: str) -> str:
    abs_p = os.path.abspath(path_str)
    drv = os.path.splitdrive(abs_p)[0]
    if drv:
        return drv.upper()
    return "/"


def _disk_usage_for_path(path_str: str) -> Dict[str, Any]:
    drive_label = _drive_label_for_path(path_str)
    probe_root = f"{drive_label}\\" if (sys.platform == "win32" and drive_label.endswith(":")) else "/"
    exists = os.path.exists(probe_root)
    if not exists:
        return {"drive": drive_label, "exists": False, "free_gb": 0.0, "total_gb": 0.0, "free_bytes": 0}
    try:
        du = shutil.disk_usage(probe_root)
        return {
            "drive": drive_label,
            "exists": True,
            "free_gb": round(du.free / 1e9, 2),
            "total_gb": round(du.total / 1e9, 2),
            "free_bytes": du.free,
        }
    except Exception:
        return {"drive": drive_label, "exists": False, "free_gb": 0.0, "total_gb": 0.0, "free_bytes": 0}


def get_drive_telemetry(
    repo_root: str = _REPO_ROOT,
    env_vals: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Compute workspace & AI cache drive letters and free disk metrics dynamically."""
    cache_root = resolve_ai_cache_root(env_vals)
    ws_stat = _disk_usage_for_path(repo_root)
    cache_stat = _disk_usage_for_path(cache_root)
    ws_drive = ws_stat["drive"]
    cache_drive = cache_stat["drive"]
    disk: Dict[str, Any] = {
        ws_drive: {k: v for k, v in ws_stat.items() if k != "drive"},
        cache_drive: {k: v for k, v in cache_stat.items() if k != "drive"},
    }
    return {
        "workspace_drive": ws_drive,
        "workspace_free_bytes": ws_stat["free_bytes"],
        "workspace_free_gb": ws_stat["free_gb"],
        "cache_drive": cache_drive,
        "cache_root": cache_root,
        "cache_free_bytes": cache_stat["free_bytes"],
        "cache_free_gb": cache_stat["free_gb"],
        "disk": disk,
    }


def get_storage_summary(
    active_job_ids: Optional[Iterable[str]] = None,
    active_clip_ids: Optional[Iterable[str]] = None,
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    shorts_dir = os.path.join(repo_root, "output", "shorts")
    tmp_dir = os.path.join(repo_root, "output", "tmp")
    shorts_bytes, _ = _dir_stats(shorts_dir)
    tmp_bytes, _ = _dir_stats(tmp_dir)
    orphans = scan_orphan_temp(
        active_job_ids=active_job_ids,
        active_clip_ids=active_clip_ids,
        repo_root=repo_root,
    )
    telem = get_drive_telemetry(repo_root=repo_root)

    return {
        "shorts_bytes": shorts_bytes,
        "shorts_mb": _bytes_to_mb(shorts_bytes),
        "tmp_bytes": tmp_bytes,
        "tmp_mb": _bytes_to_mb(tmp_bytes),
        "orphan_bytes": orphans["orphan_bytes"],
        "orphan_mb": orphans["orphan_mb"],
        "orphan_count": orphans["orphan_count"],
        "workspace_drive": telem["workspace_drive"],
        "workspace_free_bytes": telem["workspace_free_bytes"],
        "workspace_free_gb": telem["workspace_free_gb"],
        "cache_drive": telem["cache_drive"],
        "cache_free_bytes": telem["cache_free_bytes"],
        "cache_free_gb": telem["cache_free_gb"],
        "f_free_bytes": telem["workspace_free_bytes"],
        "f_free_gb": telem["workspace_free_gb"],
    }
