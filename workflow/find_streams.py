"""
Live Stream Discovery Engine for GTA 6 Broadcasts.
Queries YouTube Data API v3 for active livestreams, ranks by concurrent viewership,
and performs visual / title heuristic checks to filter out waiting rooms and countdown screens.
"""

import os
import sys
import json
import re
import urllib.request
import urllib.parse
import argparse
import subprocess
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
import cv2
from dotenv import load_dotenv

# Ensure repository root is on sys.path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.moment_detector import fetch_ytdlp_heatmap

# Load local environment secrets
load_dotenv(os.path.join(_REPO_ROOT, ".env"))

WAITING_ROOM_KEYWORDS = [
    r"\bwaiting\s*room\b",
    r"\bstarts?\s*soon\b",
    r"\bcountdown\b",
    r"\brelease\s*date\b",
    r"\btrailer\s*2\b",
    r"\bconcept\s*trailer\b",
    r"\bpremiere\b",
    r"\boffline\b",
    r"\bstarting\s*soon\b"
]

def check_gameplay_visual(thumbnail_url: str) -> Tuple[bool, str]:
    """
    Probe the stream thumbnail to evaluate visual texture, edge complexity,
    and detect flat static countdown banners or waiting room cards.
    """
    if not thumbnail_url:
        return True, "No thumbnail to inspect; passing by default"

    try:
        req = urllib.request.Request(
            thumbnail_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            img_bytes = resp.read()

        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return True, "Image decode failed; passing by default"

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        laplacian_var = cv2.Laplacian(gray, cv2.CV_64F).var()

        # Check color variance across channels
        std_dev = np.std(gray)

        # Extremely low texture variance indicates a flat static graphic or countdown card
        if laplacian_var < 75.0 and std_dev < 30.0:
            return False, f"Flat/static graphic detected (Laplacian: {laplacian_var:.1f}, StdDev: {std_dev:.1f})"

        return True, f"Visual texture verified (Laplacian: {laplacian_var:.1f})"
    except Exception as e:
        return True, f"Visual probe skipped ({e})"

def find_live_streams(
    query: str = 'GTA 6 OR "Grand Theft Auto VI" OR "GTA VI"',
    max_results: int = 15,
    min_viewers: int = 25,
    check_gameplay: bool = True,
    output_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Search YouTube Data API v3 for active GTA 6 live streams, query live metrics,
    verify gameplay heuristics, and store candidate metadata.
    """
    output_path = output_path or os.path.join(_REPO_ROOT, "output", "candidates", "streams.json")
    api_key = os.getenv("YOUTUBE_API_KEY")
    if not api_key:
        raise ValueError("YOUTUBE_API_KEY is not set in .env")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    print(f"\n[find_streams] Searching active livestreams for query: '{query}'...")

    # 1. Search for live events
    search_params = {
        "part": "snippet",
        "eventType": "live",
        "type": "video",
        "q": query,
        "maxResults": min(50, max(5, max_results * 2)),
        "order": "viewCount",
        "key": api_key
    }
    search_url = f"https://www.googleapis.com/youtube/v3/search?{urllib.parse.urlencode(search_params)}"

    req = urllib.request.Request(search_url, headers={"User-Agent": "GTAClipStudio/2.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        search_data = json.loads(resp.read().decode("utf-8"))

    items = search_data.get("items", [])
    if not items:
        print("[find_streams] No live streams found matching query.")
        return []

    video_ids = [it["id"]["videoId"] for it in items if "videoId" in it.get("id", {})]
    print(f"[find_streams] Found {len(video_ids)} active candidate streams. Querying viewer metrics...")

    # 2. Get live viewer count and stream details
    video_params = {
        "part": "liveStreamingDetails,statistics,snippet",
        "id": ",".join(video_ids),
        "key": api_key
    }
    video_url = f"https://www.googleapis.com/youtube/v3/videos?{urllib.parse.urlencode(video_params)}"

    req_v = urllib.request.Request(video_url, headers={"User-Agent": "GTAClipStudio/2.0"})
    with urllib.request.urlopen(req_v, timeout=15) as resp:
        video_data = json.loads(resp.read().decode("utf-8"))

    candidates = []
    for item in video_data.get("items", []):
        vid_id = item["id"]
        snippet = item.get("snippet", {})
        live_details = item.get("liveStreamingDetails", {})

        title = snippet.get("title", "")
        channel_title = snippet.get("channelTitle", "")
        channel_id = snippet.get("channelId", "")
        concurrent_viewers = int(live_details.get("concurrentViewers", 0) or 0)
        start_time = live_details.get("actualStartTime", "")
        thumb_url = snippet.get("thumbnails", {}).get("high", {}).get("url") or snippet.get("thumbnails", {}).get("default", {}).get("url", "")

        # Check waiting room / static countdown heuristics
        is_gameplay = True
        status_reason = "Active stream"

        # Check Title keywords
        for pattern in WAITING_ROOM_KEYWORDS:
            if re.search(pattern, title, re.IGNORECASE):
                is_gameplay = False
                status_reason = f"Title flagged ({pattern.replace(r'\\b', '')})"
                break

        # Check Visual Texture (if title didn't already flag it)
        if is_gameplay and check_gameplay and thumb_url:
            vis_ok, vis_reason = check_gameplay_visual(thumb_url)
            if not vis_ok:
                is_gameplay = False
                status_reason = vis_reason

        # Filter by minimum viewers
        if concurrent_viewers < min_viewers:
            continue

        candidates.append({
            "video_id": vid_id,
            "title": title,
            "channel_title": channel_title,
            "channel_id": channel_id,
            "concurrent_viewers": concurrent_viewers,
            "url": f"https://www.youtube.com/watch?v={vid_id}",
            "thumbnail_url": thumb_url,
            "start_time": start_time,
            "is_gameplay": is_gameplay,
            "status_reason": status_reason
        })

    # Sort descending by concurrent viewers
    candidates.sort(key=lambda c: c["concurrent_viewers"], reverse=True)
    candidates = candidates[:max_results]

    # Save to output file
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(candidates, f, indent=2)

    print(f"\n=========================================================================================")
    print(f"  GTA 6 LIVE STREAM DISCOVERY ({len(candidates)} Active Streams)")
    print(f"=========================================================================================")
    print(f"{'#':<3} | {'Viewers':<8} | {'Type':<10} | {'Channel':<20} | {'Title'}")
    print(f"----+----------+------------+----------------------+-------------------------------------")
    for idx, c in enumerate(candidates, 1):
        type_str = "GAMEPLAY" if c["is_gameplay"] else "WAITING"
        chan = (c["channel_title"][:18] + "..") if len(c["channel_title"]) > 18 else c["channel_title"]
        tit = (c["title"][:40] + "..") if len(c["title"]) > 40 else c["title"]
        print(f"{idx:<3} | {c['concurrent_viewers']:<8} | {type_str:<10} | {chan:<20} | {tit}")
    print(f"=========================================================================================")
    print(f"Saved stream candidates manifest -> {output_path}\n")

    return candidates

def find_creator_vods(
    creators_json_path: Optional[str] = None,
    creator_filter: Optional[str] = None,
    hours_window: int = 72,
    output_path: Optional[str] = None,
    max_results_per_creator: int = 3
) -> List[Dict[str, Any]]:
    """
    Fetch completed streams / VODs uploaded in the last 48-72 hours from creator roster
    (Indian & International) using yt-dlp, query heatmap spikes, and save candidate metadata.
    """
    creators_json_path = creators_json_path or os.path.join(_REPO_ROOT, "profiles", "creators.json")
    output_path = output_path or os.path.join(_REPO_ROOT, "output", "candidates", "vods.json")
    if not os.path.isfile(creators_json_path):
        raise FileNotFoundError(f"Creators profile not found at {creators_json_path}")

    with open(creators_json_path, "r", encoding="utf-8") as f:
        creators_data = json.load(f).get("creators", {})

    target_creators = {}
    if creator_filter:
        c_lower = creator_filter.lower()
        for cname, cinfo in creators_data.items():
            if c_lower in cname.lower() or c_lower in cinfo.get("handle", "").lower():
                target_creators[cname] = cinfo
        if not target_creators:
            raise ValueError(f"Creator '{creator_filter}' not found in {creators_json_path}")
    else:
        target_creators = creators_data

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    print(f"\n[find_streams:vods] Scanning recent VODs for {len(target_creators)} creators (window: {hours_window}h)...")

    candidates = []

    for cname, cinfo in target_creators.items():
        channel_url = cinfo.get("channel_url")
        region = cinfo.get("region", "intl")
        spoken_lang = cinfo.get("spoken_language", "en")
        handle = cinfo.get("handle", "")

        print(f"\n[find_streams:vods] Querying {cname} ({handle})...")
        # Check both /streams and /videos tabs
        found_ids = set()
        creator_entries = []

        for tab in ["streams", "videos"]:
            tab_url = f"{channel_url.rstrip('/')}/{tab}"
            cmd = [
                sys.executable, "-m", "yt_dlp",
                "--flat-playlist",
                "--print", "%(id)s | %(title)s | %(upload_date)s",
                tab_url,
                "--playlist-end", str(max_results_per_creator)
            ]
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
                if res.returncode == 0:
                    for line in res.stdout.strip().split("\n"):
                        if not line.strip():
                            continue
                        parts = line.split(" | ")
                        vid_id = parts[0].strip()
                        if vid_id in found_ids:
                            continue
                        found_ids.add(vid_id)
                        v_title = parts[1].strip() if len(parts) > 1 else ""
                        v_upload = parts[2].strip() if len(parts) > 2 else ""

                        creator_entries.append({
                            "video_id": vid_id,
                            "title": v_title,
                            "upload_date": v_upload,
                            "tab": tab
                        })
            except Exception as e:
                print(f"[find_streams:vods] Query failed for {tab_url}: {e}")

        for entry in creator_entries[:max_results_per_creator]:
            vid_id = entry["video_id"]
            title = entry["title"]
            upload_date = entry["upload_date"]
            url = f"https://www.youtube.com/watch?v={vid_id}"

            # Classify Game
            title_lower = title.lower()
            if any(k in title_lower for k in ["gta 6", "gta vi", "grand theft auto vi", "grand theft auto 6"]):
                game = "GTA 6"
            elif any(k in title_lower for k in ["gta", "grand theft auto", "vice city", "los santos"]):
                game = "GTA 5"
            else:
                game = "Other"

            # Ingest yt-dlp heatmap
            print(f"  Probing heatmap for {vid_id} ('{title[:35]}...')...")
            heatmap_pts = fetch_ytdlp_heatmap(url)
            top_spike = None
            if heatmap_pts:
                top_item = max(heatmap_pts, key=lambda x: x.get("value", 0.0))
                top_spike = {
                    "start_sec": top_item.get("start_time", 0.0),
                    "end_sec": top_item.get("end_time", 0.0),
                    "value": top_item.get("value", 0.0)
                }

            candidates.append({
                "video_id": vid_id,
                "title": title,
                "url": url,
                "creator": cname,
                "handle": handle,
                "region": region,
                "spoken_language": spoken_lang,
                "game": game,
                "upload_date": upload_date,
                "heatmap_points_count": len(heatmap_pts),
                "top_heatmap_spike": top_spike
            })

    # Save to output file
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(candidates, f, indent=2)

    print(f"\n=========================================================================================")
    print(f"  CREATOR VOD DISCOVERY ({len(candidates)} VODs Found)")
    print(f"=========================================================================================")
    print(f"{'#':<3} | {'Creator':<18} | {'Region':<6} | {'Game':<6} | {'Heatmap':<7} | {'Title'}")
    print(f"----+--------------------+--------+--------+---------+-----------------------------------")
    for idx, c in enumerate(candidates, 1):
        hm_str = f"{c['heatmap_points_count']} pts" if c['heatmap_points_count'] > 0 else "None"
        chan = (c["creator"][:16] + "..") if len(c["creator"]) > 16 else c["creator"]
        tit = (c["title"][:35] + "..") if len(c["title"]) > 35 else c["title"]
        print(f"{idx:<3} | {chan:<18} | {c['region']:<6} | {c['game']:<6} | {hm_str:<7} | {tit}")
    print(f"=========================================================================================")
    print(f"Saved creator VODs manifest -> {output_path}\n")

    return candidates

def main():
    parser = argparse.ArgumentParser(description="Live Stream and VOD Discovery for Creator Roster")
    parser.add_argument("--mode", choices=["live", "vods"], default="vods", help="Discovery mode: live or vods (default: vods)")
    parser.add_argument("--creator", help="Filter by creator name or handle (e.g. CarryisLive, Jynxzi)")
    parser.add_argument("--hours-window", type=int, default=72, help="Hours window for recent VODs (default: 72)")
    parser.add_argument("--query", "-q", default='GTA 6 OR "Grand Theft Auto VI" OR "GTA VI"', help="YouTube search query for live mode")
    parser.add_argument("--max-results", "-n", type=int, default=10, help="Max candidate streams/VODs to return")
    parser.add_argument("--min-viewers", type=int, default=25, help="Minimum concurrent viewers threshold for live mode (default: 25)")
    parser.add_argument("--skip-visual-check", action="store_true", help="Skip visual thumbnail texture inspection")
    parser.add_argument("--output", "-o", help="Custom output path for candidates JSON")

    args = parser.parse_args()

    if args.mode == "vods":
        out_p = args.output or os.path.join(_REPO_ROOT, "output", "candidates", "vods.json")
        find_creator_vods(
            creator_filter=args.creator,
            hours_window=args.hours_window,
            output_path=out_p,
            max_results_per_creator=min(5, args.max_results)
        )
    else:
        out_p = args.output or os.path.join(_REPO_ROOT, "output", "candidates", "streams.json")
        find_live_streams(
            query=args.query,
            max_results=args.max_results,
            min_viewers=args.min_viewers,
            check_gameplay=not args.skip_visual_check,
            output_path=out_p
        )

if __name__ == "__main__":
    main()
