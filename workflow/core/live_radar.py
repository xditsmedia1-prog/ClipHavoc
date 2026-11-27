"""
workflow/core/live_radar.py

Multi-Game Live Streams Discovery Engine for ClipHavoc Studio:
  - Supports built-in presets (GTA 6, GTA 5, BGMI, Valorant, Free Fire, Minecraft,
    Elden Ring, CS2), arbitrary custom keyword queries, and a persistent creator
    watchlist in profiles/watchlist.json.
  - Zero-API-key default using yt-dlp live search / channel `/live` metadata checks
    with strict timeouts and waiting-room title filtering.
  - Optional YOUTUBE_API_KEY mode (YouTube Data API v3 search.list + videos.list)
    strictly protected by a 15-minute (900s) server-side TTL cache so auto-polling
    never burns YouTube's daily search quota.
"""

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
from workflow.core.games import detect_game_context

dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"), override=False)

BUILTIN_GAMES: List[str] = [
    "GTA 6",
    "GTA 5",
    "BGMI",
    "Valorant",
    "Free Fire",
    "Minecraft",
    "Elden Ring",
    "CS2",
]

DEFAULT_CACHE_TTL_SEC = 900.0  # 15 minutes
DEFAULT_WATCHLIST_PATH = os.path.join(_REPO_ROOT, "profiles", "watchlist.json")
DEFAULT_RADAR_CACHE_PATH = os.path.join(_REPO_ROOT, "output", "tmp", "live_radar_cache.json")

_WAITING_ROOM_RE = re.compile(
    r"\b(waiting\s*room|starts?\s*soon|starting\s*soon|countdown|concept\s*trailer|premiere|offline)\b",
    re.IGNORECASE,
)

_CACHE_LOCK = threading.Lock()


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _seed_default_watchlist(creators_path: Optional[str] = None) -> Dict[str, Any]:
    channels: List[Dict[str, str]] = []
    c_path = creators_path or os.path.join(_REPO_ROOT, "profiles", "creators.json")
    if os.path.isfile(c_path):
        try:
            with open(c_path, "r", encoding="utf-8") as f:
                raw_creators = json.load(f).get("creators", {})
            seen: set[str] = set()
            for key, info in raw_creators.items():
                handle = str(info.get("handle") or "").strip()
                name = str(info.get("name") or key).strip()
                if not handle or handle.lower() in seen:
                    continue
                seen.add(handle.lower())
                channels.append({"name": name, "handle": handle, "game": "Gaming"})
                if len(channels) >= 12:
                    break
        except Exception:
            pass
    return {
        "games": list(BUILTIN_GAMES),
        "custom_queries": [],
        "channels": channels,
    }


def load_watchlist(
    path: Optional[str] = None,
    creators_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Load persistent multi-game & creator watchlist from profiles/watchlist.json."""
    target = path or DEFAULT_WATCHLIST_PATH
    if not os.path.isfile(target):
        seeded = _seed_default_watchlist(creators_path=creators_path)
        _atomic_write_json(target, seeded)
        return seeded

    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _seed_default_watchlist(creators_path=creators_path)
    except Exception:
        return _seed_default_watchlist(creators_path=creators_path)

    games = [str(g).strip() for g in (data.get("games") or BUILTIN_GAMES) if str(g).strip()]
    for bg in BUILTIN_GAMES:
        if bg not in games:
            games.append(bg)
    custom_queries = [str(q).strip() for q in (data.get("custom_queries") or []) if str(q).strip()]
    channels: List[Dict[str, str]] = []
    for ch in data.get("channels") or []:
        if isinstance(ch, dict) and (ch.get("handle") or ch.get("name")):
            handle = str(ch.get("handle") or "").strip()
            if handle and not handle.startswith("@") and not handle.startswith("http"):
                handle = f"@{handle}"
            channels.append({
                "name": str(ch.get("name") or handle.lstrip("@")).strip(),
                "handle": handle,
                "game": str(ch.get("game") or "Gaming").strip(),
            })
    return {
        "games": games,
        "custom_queries": custom_queries,
        "channels": channels,
    }


def update_watchlist(
    action: str,
    value: Optional[str] = None,
    name: Optional[str] = None,
    handle: Optional[str] = None,
    game: Optional[str] = None,
    path: Optional[str] = None,
) -> Dict[str, Any]:
    """Add or remove a custom game, query, or tracked channel in watchlist.json."""
    target = path or DEFAULT_WATCHLIST_PATH
    wl = load_watchlist(target)
    act = (action or "").strip().lower()

    if act == "add_game" and value:
        g = value.strip()
        if g and all(x.lower() != g.lower() for x in wl["games"]):
            wl["games"].append(g)
    elif act == "remove_game" and value:
        g_low = value.strip().lower()
        if g_low not in {b.lower() for b in BUILTIN_GAMES}:
            wl["games"] = [x for x in wl["games"] if x.lower() != g_low]
    elif act == "add_query" and value:
        q = value.strip()
        if q and all(x.lower() != q.lower() for x in wl["custom_queries"]):
            wl["custom_queries"].append(q)
    elif act == "remove_query" and value:
        q_low = value.strip().lower()
        wl["custom_queries"] = [x for x in wl["custom_queries"] if x.lower() != q_low]
    elif act == "add_channel":
        raw_h = (handle or value or "").strip()
        if raw_h:
            clean_h = raw_h if (raw_h.startswith("@") or raw_h.startswith("http")) else f"@{raw_h}"
            clean_n = (name or clean_h.lstrip("@")).strip()
            clean_g = (game or "Gaming").strip()
            if all(c["handle"].lower() != clean_h.lower() for c in wl["channels"]):
                wl["channels"].append({"name": clean_n, "handle": clean_h, "game": clean_g})
    elif act == "remove_channel":
        rem = (handle or value or name or "").strip().lower()
        if rem:
            wl["channels"] = [
                c
                for c in wl["channels"]
                if c["handle"].lower() != rem and c["name"].lower() != rem
            ]

    _atomic_write_json(target, wl)
    return wl


def _normalize_stream_item(
    video_id: str,
    title: str,
    channel: str,
    game_hint: str,
    viewers: int = 0,
    thumbnail: str = "",
    url: str = "",
    started_at: str = "",
    is_live: bool = True,
    viewers_is_concurrent: bool = True,
) -> Dict[str, Any]:
    ctx = detect_game_context(title=title, fallback_game=game_hint or "Gaming")
    return {
        "video_id": video_id,
        "title": title,
        "channel": channel,
        "game_tag": ctx.canonical_name if (title or game_hint) else "Gaming",
        "viewers": max(0, int(viewers or 0)),
        "viewers_is_concurrent": bool(viewers_is_concurrent),
        "thumbnail": thumbnail or (f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id else ""),
        "url": url or (f"https://www.youtube.com/watch?v={video_id}" if video_id else ""),
        "started_at": started_at or "",
        "is_live": bool(is_live),
    }


def _query_youtube_api_live(
    query: str,
    game_tag: str,
    api_key: str,
    max_results: int = 12,
) -> List[Dict[str, Any]]:
    search_params = urllib.parse.urlencode(
        {
            "part": "snippet",
            "eventType": "live",
            "type": "video",
            "q": query,
            "maxResults": min(25, max(5, max_results)),
            "order": "viewCount",
            "key": api_key,
        }
    )
    s_url = f"https://www.googleapis.com/youtube/v3/search?{search_params}"
    req = urllib.request.Request(s_url, headers={"User-Agent": "ClipHavocStudio/2.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        s_data = json.loads(resp.read().decode("utf-8"))

    video_ids = [it["id"]["videoId"] for it in s_data.get("items", []) if it.get("id", {}).get("videoId")]
    if not video_ids:
        return []

    vid_params = urllib.parse.urlencode(
        {
            "part": "liveStreamingDetails,snippet",
            "id": ",".join(video_ids),
            "key": api_key,
        }
    )
    v_url = f"https://www.googleapis.com/youtube/v3/videos?{vid_params}"
    req_v = urllib.request.Request(v_url, headers={"User-Agent": "ClipHavocStudio/2.0"})
    with urllib.request.urlopen(req_v, timeout=12) as resp:
        v_data = json.loads(resp.read().decode("utf-8"))

    streams: List[Dict[str, Any]] = []
    for item in v_data.get("items", []):
        vid = item.get("id", "")
        snippet = item.get("snippet") or {}
        live_details = item.get("liveStreamingDetails") or {}
        title = str(snippet.get("title") or "").strip()
        if not vid or _WAITING_ROOM_RE.search(title):
            continue
        thumbs = snippet.get("thumbnails") or {}
        thumb_url = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        viewers = int(live_details.get("concurrentViewers") or 0)
        streams.append(
            _normalize_stream_item(
                video_id=vid,
                title=title,
                channel=str(snippet.get("channelTitle") or "Streamer"),
                game_hint=game_tag,
                viewers=viewers,
                thumbnail=thumb_url,
                started_at=str(live_details.get("actualStartTime") or ""),
                is_live=True,
            )
        )
    streams.sort(key=lambda s: s["viewers"], reverse=True)
    return streams[:max_results]


def _probe_channel_live_ytdlp(channel: Dict[str, str], timeout_sec: float = 10.0) -> Optional[Dict[str, Any]]:
    handle = str(channel.get("handle") or "").strip()
    if not handle:
        return None
    base_url = handle if handle.startswith("http") else f"https://www.youtube.com/{handle.lstrip('/')}"
    live_url = f"{base_url.rstrip('/')}/live"
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--dump-single-json",
        "--skip-download",
        "--no-warnings",
        "--socket-timeout", "8",
        live_url,
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        data = json.loads(res.stdout.splitlines()[0])
        is_live = bool(data.get("is_live")) or str(data.get("live_status", "")).lower() == "is_live"
        if not is_live:
            return None
        vid = str(data.get("id") or "")
        title = str(data.get("title") or "")
        if not vid or _WAITING_ROOM_RE.search(title):
            return None
        return _normalize_stream_item(
            video_id=vid,
            title=title,
            channel=str(data.get("channel") or data.get("uploader") or channel.get("name") or handle),
            game_hint=channel.get("game") or "",
            viewers=int(data.get("concurrent_viewers") or 0),
            thumbnail=str(data.get("thumbnail") or ""),
            url=f"https://www.youtube.com/watch?v={vid}",
            started_at=str(data.get("release_date") or data.get("upload_date") or ""),
            is_live=True,
        )
    except Exception:
        return None


def _search_live_ytdlp(
    query: str,
    game_tag: str,
    max_results: int = 8,
    timeout_sec: float = 14.0,
) -> List[Dict[str, Any]]:
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--dump-json",
        "--flat-playlist",
        "--skip-download",
        "--no-warnings",
        "--socket-timeout", "8",
        f"ytsearch{min(15, max(5, max_results))}:{query} live stream",
    ]
    streams: List[Dict[str, Any]] = []
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0,
        )
        for line in (res.stdout or "").splitlines():
            if not line.strip().startswith("{"):
                continue
            try:
                item = json.loads(line)
            except Exception:
                continue
            live_status = str(item.get("live_status") or "").lower()
            if live_status != "is_live" and not item.get("is_live"):
                continue
            vid = str(item.get("id") or "")
            title = str(item.get("title") or "")
            if not vid or _WAITING_ROOM_RE.search(title):
                continue
            thumbs = item.get("thumbnails") or []
            thumb_url = thumbs[-1].get("url", "") if isinstance(thumbs, list) and thumbs else str(item.get("thumbnail") or "")
            raw_concurrent = item.get("concurrent_viewers")
            is_concurrent = raw_concurrent is not None
            streams.append(
                _normalize_stream_item(
                    video_id=vid,
                    title=title,
                    channel=str(item.get("channel") or item.get("uploader") or "Streamer"),
                    game_hint=game_tag,
                    viewers=int(raw_concurrent or item.get("view_count") or 0),
                    thumbnail=thumb_url,
                    url=f"https://www.youtube.com/watch?v={vid}",
                    is_live=True,
                    viewers_is_concurrent=is_concurrent,
                )
            )
    except Exception:
        return []
    streams.sort(key=lambda s: s["viewers"], reverse=True)
    return streams[:max_results]


def fetch_live_streams(
    game: str = "",
    q: str = "",
    force: bool = False,
    ttl_sec: float = DEFAULT_CACHE_TTL_SEC,
    cache_path: Optional[str] = None,
    watchlist_path: Optional[str] = None,
    api_fn: Optional[Callable[[str, str, str], List[Dict[str, Any]]]] = None,
    ytdlp_search_fn: Optional[Callable[[str, str], List[Dict[str, Any]]]] = None,
    channel_probe_fn: Optional[Callable[[Dict[str, str]], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """
    Discover live streams across any game or custom query with persistent 15-minute
    TTL caching so auto-polling never exhausts YouTube's daily search quota.
    """
    wl = load_watchlist(watchlist_path)
    eff_game = (game or "").strip()
    eff_q = (q or "").strip()
    cache_key = f"{eff_game.lower()}::{eff_q.lower()}"
    target_cache = cache_path or DEFAULT_RADAR_CACHE_PATH
    now = time.time()

    with _CACHE_LOCK:
        cache_store: Dict[str, Any] = {}
        if os.path.isfile(target_cache):
            try:
                with open(target_cache, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    cache_store = loaded
            except Exception:
                cache_store = {}

        entry = cache_store.get(cache_key)
        if not force and isinstance(entry, dict):
            age = now - float(entry.get("ts", 0.0))
            if age < ttl_sec:
                return {
                    "ok": True,
                    "streams": entry.get("streams", []),
                    "last_updated": float(entry["ts"]),
                    "cache_hit": True,
                    "cache_age_sec": round(age, 1),
                    "source": entry.get("source", "cache"),
                    "games": wl["games"],
                    "custom_queries": wl["custom_queries"],
                }

    # Cache miss or explicit force=True -> perform bounded discovery
    search_terms: List[tuple[str, str]] = []
    if eff_q:
        tag = eff_game if (eff_game and eff_game.lower() != "all") else eff_q
        search_terms.append((f"{eff_game} {eff_q}".strip() if eff_game and eff_game.lower() != "all" else eff_q, tag))
    elif eff_game and eff_game.lower() != "all":
        search_terms.append((eff_game, eff_game))
    else:
        for g_item in wl["games"][:4]:
            search_terms.append((g_item, g_item))
        for cq in wl["custom_queries"][:2]:
            search_terms.append((cq, cq))

    dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"), override=False)
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    used_source = "yt_dlp"
    collected: List[Dict[str, Any]] = []
    api_succeeded = False

    if api_key:
        try:
            call_api = api_fn or (lambda query_s, tag_s, key_s: _query_youtube_api_live(query_s, tag_s, key_s))
            for query_s, tag_s in search_terms[:3]:
                collected.extend(call_api(query_s, tag_s, api_key))
            used_source = "youtube_api"
            api_succeeded = True
        except Exception as exc:
            print(f"[live_radar:warning] YouTube Data API unavailable ({exc}); falling back to yt-dlp.")
            collected = []

    if not api_succeeded and not collected:
        search_fn = ytdlp_search_fn or (lambda query_s, tag_s: _search_live_ytdlp(query_s, tag_s))
        probe_fn = channel_probe_fn or _probe_channel_live_ytdlp

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(search_fn, qs, ts) for qs, ts in search_terms[:4]]
            if not eff_q and (not eff_game or eff_game.lower() == "all") and wl["channels"]:
                ch_futs = [pool.submit(probe_fn, ch) for ch in wl["channels"][:6]]
                for cf in ch_futs:
                    try:
                        ch_res = cf.result(timeout=12)
                        if ch_res:
                            collected.append(ch_res)
                    except Exception:
                        pass
            for ft in futs:
                try:
                    collected.extend(ft.result(timeout=16))
                except Exception:
                    pass
        used_source = "yt_dlp"

    # Deduplicate by video_id & apply strict game filter if requested
    dedup: Dict[str, Dict[str, Any]] = {}
    for st in collected:
        vid = st.get("video_id")
        if not vid:
            continue
        if eff_game and eff_game.lower() != "all":
            tag_low = str(st.get("game_tag", "")).lower()
            title_low = str(st.get("title", "")).lower()
            want_low = eff_game.lower()
            if want_low not in tag_low and want_low not in title_low:
                continue
        prev = dedup.get(vid)
        if not prev or int(st.get("viewers", 0)) > int(prev.get("viewers", 0)):
            dedup[vid] = st

    final_streams = sorted(dedup.values(), key=lambda x: x.get("viewers", 0), reverse=True)

    with _CACHE_LOCK:
        cache_store = {}
        if os.path.isfile(target_cache):
            try:
                with open(target_cache, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    cache_store = loaded
            except Exception:
                cache_store = {}
        cache_store[cache_key] = {
            "ts": now,
            "source": used_source,
            "streams": final_streams,
        }
        _atomic_write_json(target_cache, cache_store)

    return {
        "ok": True,
        "streams": final_streams,
        "last_updated": now,
        "cache_hit": False,
        "cache_age_sec": 0.0,
        "source": used_source,
        "games": wl["games"],
        "custom_queries": wl["custom_queries"],
    }


def capture_live_recent_segment(
    url: str,
    duration_sec: float = 40.0,
    output_dir: Optional[str] = None,
) -> str:
    """Record the next N seconds live from an active stream starting at capture call time via yt-dlp + FFmpeg."""
    from workflow.core.hinglish_captions import derive_video_id
    from workflow.media_utils import FFMPEG_BIN

    vid = derive_video_id(url)
    dest_dir = output_dir or os.path.join(_REPO_ROOT, "output", "candidates")
    os.makedirs(dest_dir, exist_ok=True)
    out_mp4 = os.path.join(dest_dir, f"{vid}_live_{int(time.time())}.mp4")

    res = subprocess.run(
        [sys.executable, "-m", "yt_dlp", "-g", "-f", "best[height<=1080]/b", url],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"Could not resolve stream URL for live capture: {res.stderr.strip()[:250]}")

    stream_url = res.stdout.strip().splitlines()[0]
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-i", stream_url,
        "-t", str(max(10.0, min(60.0, float(duration_sec)))),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        out_mp4,
    ]
    ff = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if ff.returncode != 0 or not os.path.isfile(out_mp4):
        raise RuntimeError(f"FFmpeg live segment capture failed: {ff.stderr.strip()[:250]}")
    return out_mp4
