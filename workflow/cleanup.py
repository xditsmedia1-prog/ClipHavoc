"""
workflow/cleanup.py

Interactive Terminal Storage Cleaner for ClipHavoc:
  Run interactively:
    F:\\ClipHavoc\\.venv\\Scripts\\python.exe workflow/cleanup.py
  Or scriptable:
    --list
    --clips clip_a clip_b
    --orphans
    --all
    --dry-run
    --yes
"""

import argparse
import json
import os
import sys
from typing import List, Optional, Set, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.core.job_queue import JobQueue  # noqa: E402
from workflow.core.publisher import PublishQueue  # noqa: E402
from workflow.core.storage_cleaner import (  # noqa: E402
    _all_manifests_refs,
    _find_job_raw_sources,
    delete_clips,
    get_storage_summary,
    inspect_clip_footprint,
    purge_orphan_temp,
    scan_orphan_temp,
)


def _get_active_ids(repo_root: str) -> Tuple[Set[str], Set[str]]:
    db_path = os.path.join(repo_root, "output", "tmp", "jobs.sqlite3")
    active_jobs: Set[str] = set()
    active_clips: Set[str] = set()
    if not os.path.isfile(db_path):
        return active_jobs, active_clips

    try:
        jq = JobQueue(db_path=db_path, start_worker=False, recover_stale=False, repo_root=repo_root)
        for j in jq.list_jobs(limit=100):
            if j["status"] in ("queued", "running"):
                active_jobs.add(j["id"])
                if j.get("clip_id"):
                    active_clips.add(str(j["clip_id"]))
                payload_cid = (j.get("payload") or {}).get("clip_id")
                if payload_cid:
                    active_clips.add(str(payload_cid))
                for cid in (j.get("result") or {}).get("clip_ids") or []:
                    active_clips.add(str(cid))
        pq = PublishQueue(db_path=db_path, repo_root=repo_root, start_scheduler=False)
        for pj in pq.list_jobs(limit=100):
            if pj["status"] == "uploading" and pj.get("clip_id"):
                active_clips.add(str(pj["clip_id"]))
    except Exception:
        pass
    return active_jobs, active_clips


def _load_clip_rows(repo_root: str) -> List[dict]:
    shorts_dir = os.path.join(repo_root, "output", "shorts")
    if not os.path.isdir(shorts_dir):
        return []
    jmap = _find_job_raw_sources(repo_root)
    all_refs = _all_manifests_refs(repo_root, job_raw_map=jmap)
    rows: List[dict] = []
    for cid, info in sorted(all_refs.items()):
        manifest = info["manifest"]
        fp = inspect_clip_footprint(cid, repo_root=repo_root, _all_refs=all_refs)
        has_mp4 = os.path.isfile(os.path.join(shorts_dir, f"{cid}.mp4"))
        raw_status = str(manifest.get("status") or "").lower()
        status = raw_status if raw_status in ("draft", "exported") else ("exported" if has_mp4 else "draft")
        rows.append(
            {
                "clip_id": cid,
                "status": status,
                "own_mb": fp["own_mb"],
                "raw_mb": fp["raw_mb"],
                "shared_raw": fp["shared_with_other_clips"],
                "total_mb": fp["total_mb"],
                "footprint": fp,
            }
        )
    return rows


def _parse_selection(expr: str, rows: List[dict]) -> List[str]:
    clean = expr.strip().lower()
    if clean == "all":
        return [r["clip_id"] for r in rows]
    if clean == "drafts":
        return [r["clip_id"] for r in rows if r["status"] == "draft"]

    chosen: List[str] = []
    for part in clean.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            if bounds[0].isdigit() and bounds[1].isdigit():
                a, b = int(bounds[0]), int(bounds[1])
                for idx in range(min(a, b), max(a, b) + 1):
                    if 1 <= idx <= len(rows):
                        cid = rows[idx - 1]["clip_id"]
                        if cid not in chosen:
                            chosen.append(cid)
        elif part.isdigit():
            idx = int(part)
            if 1 <= idx <= len(rows):
                cid = rows[idx - 1]["clip_id"]
                if cid not in chosen:
                    chosen.append(cid)
        else:
            for r in rows:
                if r["clip_id"].lower() == part and r["clip_id"] not in chosen:
                    chosen.append(r["clip_id"])
    return chosen


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ClipHavoc Complete Video & Temp Storage Cleaner")
    parser.add_argument("--list", action="store_true", help="List clips with storage footprints and exit")
    parser.add_argument("--clips", nargs="+", default=[], help="Clip IDs to delete")
    parser.add_argument("--orphans", action="store_true", help="Purge unreferenced orphan temp/downloads")
    parser.add_argument("--all", action="store_true", help="Select all clips for deletion")
    parser.add_argument("--dry-run", action="store_true", help="Preview deletions without deleting files")
    parser.add_argument("--yes", "-y", action="store_true", help="Skip confirmation prompt")
    parser.add_argument("--repo-root", default=_REPO_ROOT, help="Override repo root (testing)")
    args = parser.parse_args(argv)

    repo_root = os.path.abspath(args.repo_root)
    active_jobs, active_clips = _get_active_ids(repo_root)
    rows = _load_clip_rows(repo_root)
    summary = get_storage_summary(active_jobs, active_clips, repo_root=repo_root)

    print(f"\n=== ClipHavoc Storage Summary ({repo_root}) ===")
    print(
        f"Shorts: {summary['shorts_mb']:.2f} MB | Temp: {summary['tmp_mb']:.2f} MB | "
        f"Orphan Temp: {summary['orphan_mb']:.2f} MB ({summary['orphan_count']} items) | "
        f"Disk Free: {summary['f_free_gb']:.2f} GB"
    )
    print("\n[#]  STATUS     CLIP ID                                   OWN MB    SHARED/RAW MB")
    print("-" * 82)
    if not rows:
        print("  (no clips found in output/shorts/)")
    for idx, r in enumerate(rows, start=1):
        raw_label = f"{r['raw_mb']:.2f} MB ({'shared' if r['shared_raw'] else 'unshared'})" if r["raw_mb"] > 0 else "0.00 MB"
        print(f"{idx:<4} {r['status'].upper():<10} {r['clip_id']:<41} {r['own_mb']:>6.2f}    {raw_label}")

    if args.list:
        return 0

    selected_clips: List[str] = []
    do_orphans = bool(args.orphans)

    if args.all:
        selected_clips = [r["clip_id"] for r in rows]
    elif args.clips:
        selected_clips = list(args.clips)
    elif not do_orphans:
        # Interactive prompt
        print("\nSelect clips to delete: numbers/ranges (e.g. 1,3-5), 'drafts', 'all', 'orphans', or Enter to quit:")
        choice = input("> ").strip()
        if not choice:
            print("Aborted.")
            return 0
        if choice.lower() == "orphans":
            do_orphans = True
        else:
            selected_clips = _parse_selection(choice, rows)

    if not selected_clips and not do_orphans:
        print("Nothing selected.")
        return 0

    # Preview
    preview_mb = 0.0
    if selected_clips:
        print(f"\nClips queued for COMPLETE deletion ({len(selected_clips)}):")
        for cid in selected_clips:
            fp = inspect_clip_footprint(cid, repo_root=repo_root)
            preview_mb += fp["total_mb"]
            print(f"  - {cid}: {len(fp['own_files'])} clip files ({fp['own_mb']:.2f} MB) + unshared raw {fp['unreferenced_raw_mb']:.2f} MB")

    if do_orphans:
        scan = scan_orphan_temp(active_jobs, active_clips, repo_root=repo_root)
        preview_mb += scan["orphan_mb"]
        print(f"\nOrphan temp items to purge ({scan['orphan_count']}): {scan['orphan_mb']:.2f} MB")

    print(f"\nEstimated space to reclaim: ~{preview_mb:.2f} MB")

    if args.dry_run:
        print("[DRY-RUN] No files were deleted.")
        return 0

    if not args.yes:
        ans = input("Proceed with permanent deletion? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("Cancelled.")
            return 0

    total_freed = 0.0
    if selected_clips:
        res = delete_clips(
            clip_ids=selected_clips,
            delete_unreferenced_raw=True,
            active_clip_ids=active_clips,
            repo_root=repo_root,
        )
        total_freed += res["freed_mb"]
        print(
            f"[Clips Deleted] removed={len(res['deleted_clips'])} skipped_active={res['skipped_active']} "
            f"files={res['deleted_file_count']} freed={res['freed_mb']:.2f} MB"
        )
        if res["errors"]:
            print("Errors:", res["errors"])

    if do_orphans:
        ores = purge_orphan_temp(active_jobs, active_clips, repo_root=repo_root)
        total_freed += ores["freed_mb"]
        print(
            f"[Orphans Purged] items={ores['deleted_items']} files={ores['deleted_file_count']} "
            f"freed={ores['freed_mb']:.2f} MB"
        )

    print(f"\nDone. Total space freed: {total_freed:.2f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
