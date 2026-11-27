"""
Zernio Multi-Day Batch Scheduling & Multi-Platform Publishing Client
for YouTube Shorts and Instagram Reels.

Features:
- Reads ZERNIO_API_KEY, ZERNIO_YT_ACCOUNT_ID, and ZERNIO_IG_ACCOUNT_ID from repo-root `.env`.
- Enforces an Approval Gate ('approved': true in clip companion metadata JSON).
- Multi-day batch scheduling (--batch-dir, --per-day 1/2/3, --slots "21:30", --start-date YYYY-MM-DD).
- Uploads media via Zernio Cloudflare R2 presigned URLs.
- Schedules posts in Asia/Kolkata timezone with human-written titles and campaign hashtags (zero promo strings).
- Defaults strictly to --dry-run for safety.
"""

import os
import sys
import json
import glob
import argparse
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, List, Tuple
from dotenv import load_dotenv

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Load local environment secrets
load_dotenv(os.path.join(_REPO_ROOT, ".env"))

ZERNIO_BASE_URL = "https://zernio.com/api/v1"

def get_zernio_headers() -> Dict[str, str]:
    api_key = os.getenv("ZERNIO_API_KEY")
    if not api_key:
        raise ValueError("ZERNIO_API_KEY is not set in .env")
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "GTAClipStudio/2.0"
    }

def get_ist_now() -> datetime:
    """Return current wall-clock time in Asia/Kolkata (IST, UTC+05:30) as naive datetime."""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=5, minutes=30)

def parse_slots(slots_str: str) -> List[Tuple[int, int]]:
    """Parse comma-separated HH:MM slot string into list of (hour, minute) tuples."""
    parsed = []
    for s in slots_str.split(","):
        s = s.strip()
        if not s:
            continue
        parts = s.split(":")
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        parsed.append((h, m))
    parsed.sort(key=lambda t: (t[0], t[1]))
    return parsed or [(21, 30)]

def generate_slot_schedule(
    count: int,
    slots: List[Tuple[int, int]],
    per_day: int = 1,
    start_date_str: Optional[str] = None
) -> List[str]:
    """
    Generate staggered ISO 8601 timestamps in Asia/Kolkata (+05:30).
    Enforces a 30-minute buffer from the current time.
    """
    ist_now = get_ist_now()

    if start_date_str:
        base_date = datetime.strptime(start_date_str.strip(), "%Y-%m-%d").date()
    else:
        # Check if any slot is available today with >= 30 mins lead time
        has_today_slot = False
        for h, m in slots[:per_day]:
            slot_dt = datetime(ist_now.year, ist_now.month, ist_now.day, h, m, 0)
            if (slot_dt - ist_now).total_seconds() >= 1800:
                has_today_slot = True
                break
        base_date = ist_now.date() if has_today_slot else (ist_now.date() + timedelta(days=1))

    schedule = []
    curr_date = base_date
    day_slots = slots[:per_day]

    while len(schedule) < count:
        for h, m in day_slots:
            slot_dt = datetime(curr_date.year, curr_date.month, curr_date.day, h, m, 0)
            # Skip slot if it's already past or within 30 minutes
            if (slot_dt - ist_now).total_seconds() < 1800:
                continue
            iso_str = f"{slot_dt.strftime('%Y-%m-%dT%H:%M:%S')}+05:30"
            schedule.append(iso_str)
            if len(schedule) == count:
                break
        curr_date += timedelta(days=1)

    return schedule

def upload_media_to_zernio(file_path: str) -> str:
    """
    Upload a local video file to Zernio via Cloudflare R2 presigned URL.
    Returns: public URL string.
    """
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"Media file not found: {file_path}")

    file_size = os.path.getsize(file_path)
    file_name = os.path.basename(file_path)
    headers = get_zernio_headers()

    print(f"[zernio] Requesting upload presigned URL for {file_name} ({file_size / (1024*1024):.2f} MB)...")
    presign_payload = {
        "filename": file_name,
        "contentType": "video/mp4",
        "size": file_size
    }
    req = urllib.request.Request(
        f"{ZERNIO_BASE_URL}/media/presign",
        headers=headers,
        data=json.dumps(presign_payload).encode("utf-8")
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        presign_data = json.loads(resp.read().decode("utf-8"))

    upload_url = presign_data["uploadUrl"]
    public_url = presign_data["publicUrl"]

    print(f"[zernio] Uploading video binary directly to storage...")
    with open(file_path, "rb") as f:
        file_bytes = f.read()

    put_req = urllib.request.Request(upload_url, data=file_bytes, method="PUT")
    put_req.add_header("Content-Type", "video/mp4")
    put_req.add_header("Content-Length", str(file_size))

    with urllib.request.urlopen(put_req, timeout=60) as put_resp:
        if put_resp.status not in (200, 204):
            raise RuntimeError(f"Storage upload failed with status {put_resp.status}")

    print(f"[zernio] Video uploaded successfully -> {public_url}")
    return public_url

def schedule_single_clip(
    video_path: str,
    metadata_path: Optional[str] = None,
    publish: bool = False,
    approve_override: bool = False,
    schedule_time: Optional[str] = None,
    publish_now: bool = False,
    target_platform: str = "both"
) -> Dict[str, Any]:
    """Schedule or dry-run a single clip."""
    if not metadata_path:
        base = os.path.splitext(video_path)[0]
        candidate_meta = f"{base}_metadata.json"
        if os.path.isfile(candidate_meta):
            metadata_path = candidate_meta
        else:
            raise FileNotFoundError(f"Companion metadata not found. Expected: {candidate_meta}")

    with open(metadata_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    is_approved = meta.get("approved", False)
    if approve_override and not is_approved:
        meta["approved"] = True
        with open(metadata_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
        print(f"[zernio] Approval override applied: 'approved' set to true in {metadata_path}")
        is_approved = True

    if not is_approved and publish:
        raise PermissionError(
            f"PUBLISH BLOCKED: Clip companion metadata indicates 'approved': false.\n"
            f"Review the extracted QC frames in output/qc/ to verify framing, subtitles, and audio.\n"
            f"Once verified, set 'approved': true in '{metadata_path}' or pass --approve to schedule."
        )

    yt_account_id = os.getenv("ZERNIO_YT_ACCOUNT_ID")
    ig_account_id = os.getenv("ZERNIO_IG_ACCOUNT_ID")
    if not yt_account_id and not ig_account_id:
        raise ValueError("Neither ZERNIO_YT_ACCOUNT_ID nor ZERNIO_IG_ACCOUNT_ID is set in .env")

    title = meta.get("title", "Insane GTA 6 Moment! 😱 #Shorts")
    description = meta.get("description", "").strip()
    hashtags = meta.get("hashtags", ["#GTA6", "#Gaming", "#Shorts"])
    post_content = description if description else f"{title}\n\n{' '.join(hashtags)}"

    platform_targets = []
    if target_platform in ("both", "youtube") and yt_account_id:
        platform_targets.append({
            "platform": "youtube",
            "accountId": yt_account_id,
            "platformSpecificData": {"title": title}
        })
    if target_platform in ("both", "instagram") and ig_account_id:
        platform_targets.append({
            "platform": "instagram",
            "accountId": ig_account_id
        })

    scheduled_for = schedule_time if schedule_time else generate_slot_schedule(1, [(21, 30)])[0]

    post_payload: Dict[str, Any] = {
        "title": title,
        "content": post_content,
        "platforms": platform_targets,
        "timezone": "Asia/Kolkata"
    }
    if publish_now:
        post_payload["publishNow"] = True
    else:
        post_payload["scheduledFor"] = scheduled_for

    if not publish:
        return {
            "status": "dry_run",
            "video_path": video_path,
            "approved": is_approved,
            "scheduled_for": scheduled_for if not publish_now else "IMMEDIATE",
            "platforms": [p["platform"] for p in platform_targets],
            "title": title,
            "payload_preview": post_payload
        }

    public_media_url = upload_media_to_zernio(video_path)
    post_payload["mediaItems"] = [{"url": public_media_url, "type": "video"}]

    req = urllib.request.Request(
        f"{ZERNIO_BASE_URL}/posts",
        headers=get_zernio_headers(),
        data=json.dumps(post_payload).encode("utf-8")
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))

    post_record = res_data.get("post", {})
    post_id = post_record.get("_id") or post_record.get("id", "created")

    meta["zernio_post_id"] = post_id
    meta["scheduled_for"] = scheduled_for if not publish_now else "published_now"
    meta["published_status"] = "published" if publish_now else "scheduled"
    meta["target_platforms"] = [p["platform"] for p in platform_targets]

    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    return {
        "status": "scheduled" if not publish_now else "published",
        "post_id": post_id,
        "video_path": video_path,
        "scheduled_for": scheduled_for
    }

def batch_schedule_clips(
    video_paths: List[str],
    per_day: int = 1,
    slots_str: str = "21:30",
    start_date_str: Optional[str] = None,
    target_platform: str = "both",
    publish: bool = False,
    approve_override: bool = False
) -> Dict[str, Any]:
    """
    Stagger schedule multiple clips across days and slots in Asia/Kolkata.
    Skips unapproved clips in accordance with the safety gate.
    """
    slots = parse_slots(slots_str)
    print(f"\n[zernio:batch] Initializing batch scheduler across {len(video_paths)} candidate video(s)...")
    print(f"[zernio:batch] Settings: {per_day} clip(s)/day | Slots (IST): {slots_str} | Platforms: {target_platform.upper()}")

    # 1. Inspect companion metadata for approval gate
    approved_entries = []
    skipped_entries = []

    for vp in video_paths:
        base = os.path.splitext(vp)[0]
        meta_p = f"{base}_metadata.json"
        if not os.path.isfile(meta_p):
            skipped_entries.append({
                "video_path": vp,
                "metadata_path": None,
                "creator": "Unknown",
                "region": "intl",
                "title": os.path.basename(vp),
                "reason": "Missing metadata JSON"
            })
            continue

        try:
            with open(meta_p, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            meta = {}

        is_app = meta.get("approved", False)
        if approve_override and not is_app:
            meta["approved"] = True
            with open(meta_p, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)
            is_app = True

        entry = {
            "video_path": vp,
            "metadata_path": meta_p,
            "creator": meta.get("creator", "Unknown"),
            "region": meta.get("region", "intl"),
            "title": meta.get("title", os.path.basename(vp)),
            "approved": is_app
        }

        if is_app:
            approved_entries.append(entry)
        else:
            entry["reason"] = "Pending Review/Approval ('approved': false)"
            skipped_entries.append(entry)

    # 2. Compute staggered schedule slots for approved entries
    if approved_entries:
        assigned_slots = generate_slot_schedule(
            count=len(approved_entries),
            slots=slots,
            per_day=per_day,
            start_date_str=start_date_str
        )
        for idx, entry in enumerate(approved_entries):
            entry["scheduled_for"] = assigned_slots[idx]

    # 3. Print Clean Multi-Day Schedule Preview Table
    print(f"\n==================================================================================================================")
    print(f"  ZERNIO MULTI-DAY BATCH SCHEDULING PREVIEW ({'LIVE RUN' if publish else 'DRY-RUN'})")
    print(f"==================================================================================================================")
    print(f"{'#':<3} | {'Clip File':<28} | {'Creator':<16} | {'Region':<6} | {'Status':<10} | {'Scheduled (IST)':<25} | {'Platforms'}")
    print(f"----+------------------------------+------------------+--------+------------+---------------------------+-------------")

    row_idx = 1
    for app in approved_entries:
        fname = os.path.basename(app["video_path"])
        fname_short = (fname[:26] + "..") if len(fname) > 28 else fname
        c_short = (app["creator"][:14] + "..") if len(app["creator"]) > 16 else app["creator"]
        print(f"{row_idx:<3} | {fname_short:<28} | {c_short:<16} | {app['region']:<6} | {'APPROVED':<10} | {app['scheduled_for']:<25} | {target_platform.upper()}")
        row_idx += 1

    for sk in skipped_entries:
        fname = os.path.basename(sk["video_path"])
        fname_short = (fname[:26] + "..") if len(fname) > 28 else fname
        c_short = (sk["creator"][:14] + "..") if len(sk["creator"]) > 16 else sk["creator"]
        print(f"{row_idx:<3} | {fname_short:<28} | {c_short:<16} | {sk['region']:<6} | {'SKIPPED':<10} | {'[Pending Approval]':<25} | -")
        row_idx += 1

    print(f"==================================================================================================================")
    if approved_entries:
        start_date_range = approved_entries[0]["scheduled_for"][:10]
        end_date_range = approved_entries[-1]["scheduled_for"][:10]
        print(f"Summary: {len(video_paths)} clips discovered | {len(approved_entries)} approved for schedule | {len(skipped_entries)} skipped (pending approval)")
        print(f"Schedule Span: {start_date_range} -> {end_date_range} ({per_day} clip/day @ {slots_str} IST)")
    else:
        print(f"Summary: {len(video_paths)} clips discovered | 0 approved for schedule | {len(skipped_entries)} skipped (pending approval)")
    print(f"==================================================================================================================\n")

    if not publish:
        print("[zernio:batch] Dry-run complete. No posts were published or uploaded to Zernio.")
        print("[zernio:batch] To execute live upload and scheduling across all approved slots, re-run with: --publish\n")
        return {
            "status": "dry_run",
            "total_found": len(video_paths),
            "approved_count": len(approved_entries),
            "skipped_count": len(skipped_entries),
            "approved_schedule": approved_entries
        }

    # 4. Live Multi-Post Publishing
    print(f"[zernio:batch] Executing LIVE multi-post upload & scheduling for {len(approved_entries)} approved clips...")
    published_results = []
    for entry in approved_entries:
        print(f"\n[zernio:batch] Scheduling {os.path.basename(entry['video_path'])} for {entry['scheduled_for']}...")
        res = schedule_single_clip(
            video_path=entry["video_path"],
            metadata_path=entry["metadata_path"],
            publish=True,
            approve_override=False,
            schedule_time=entry["scheduled_for"],
            target_platform=target_platform
        )
        published_results.append(res)

    print(f"\n[zernio:batch] Successfully scheduled all {len(published_results)} approved clips via Zernio!")
    return {
        "status": "batch_scheduled",
        "published_count": len(published_results),
        "results": published_results
    }

def main():
    parser = argparse.ArgumentParser(description="Zernio Multi-Platform & Multi-Day Batch Scheduling Client")
    parser.add_argument("--input", "-i", help="Path to a single rendered MP4 video or companion metadata JSON")
    parser.add_argument("--batch-dir", help="Directory of rendered clips to batch-schedule (e.g. output/shorts)")
    parser.add_argument("--videos", nargs="+", help="Explicit list of video files to schedule")
    parser.add_argument("--per-day", type=int, default=1, help="Number of clips to schedule per day (default: 1)")
    parser.add_argument("--slots", default="21:30", help="Comma-separated HH:MM slots in Asia/Kolkata (default: '21:30')")
    parser.add_argument("--start-date", help="Starting date YYYY-MM-DD for scheduling (defaults to today/tomorrow)")
    parser.add_argument(
        "--platform", "--platforms",
        dest="platform",
        choices=["both", "youtube", "instagram"],
        default="both",
        help="Target platform(s): both, youtube, or instagram (default: both)"
    )
    parser.add_argument("--metadata", "-m", help="Path to companion metadata JSON for single input mode")
    parser.add_argument("--publish", action="store_true", help="Execute live media upload and scheduling (defaults to dry-run)")
    parser.add_argument("--approve", action="store_true", help="Confirm approval gate in metadata before publishing")
    parser.add_argument("--publish-now", action="store_true", help="Publish immediately (single-clip mode only)")
    parser.add_argument("--schedule-time", help="Specific scheduled time ISO 8601 for single-clip mode")

    args = parser.parse_args()

    # Resolve video paths for batch mode
    candidate_videos = []
    if args.batch_dir:
        b_dir = os.path.abspath(args.batch_dir)
        candidate_videos = sorted(glob.glob(os.path.join(b_dir, "*.mp4")))
    elif args.videos:
        candidate_videos = [os.path.abspath(v) for v in args.videos]
    elif args.input:
        if os.path.isdir(args.input):
            candidate_videos = sorted(glob.glob(os.path.join(os.path.abspath(args.input), "*.mp4")))
        elif args.input.endswith(".json"):
            with open(args.input, "r", encoding="utf-8") as f:
                v_data = json.load(f)
            candidate_videos = [os.path.abspath(v_data.get("output_video", ""))]
        else:
            candidate_videos = [os.path.abspath(args.input)]

    if not candidate_videos:
        raise ValueError("No video files found to schedule. Specify --input, --batch-dir, or --videos.")

    # Single clip mode without batch flags
    if len(candidate_videos) == 1 and not args.batch_dir and not args.videos:
        schedule_single_clip(
            video_path=candidate_videos[0],
            metadata_path=args.metadata,
            publish=args.publish,
            approve_override=args.approve,
            schedule_time=args.schedule_time,
            publish_now=args.publish_now,
            target_platform=args.platform
        )
    else:
        # Batch mode
        batch_schedule_clips(
            video_paths=candidate_videos,
            per_day=args.per_day,
            slots_str=args.slots,
            start_date_str=args.start_date,
            target_platform=args.platform,
            publish=args.publish,
            approve_override=args.approve
        )

if __name__ == "__main__":
    main()
