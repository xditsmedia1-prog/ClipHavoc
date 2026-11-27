"""
workflow/core/publisher.py

Step 4B: Automated Multi-Platform Upload & Scheduling Portal Backend:
  - SQLite-backed `publish_jobs` table inside output/tmp/jobs.sqlite3 (WAL mode,
    BEGIN IMMEDIATE atomic claiming) managed by `PublishQueue`.
  - Background scheduler checking due jobs every 30s, enforcing per-platform
    `minutes_between_posts` spacing and `daily_post_limit` caps across states:
      draft | scheduled | uploading | published | failed | canceled
  - Modular clean-room platform connectors (100% stdlib urllib/http.client):
      * YouTube Shorts (`youtube`): Local OAuth 2.0 flow -> refresh token in
        output/tmp/tokens/youtube.json + resumable `videos.insert` upload.
      * Instagram Reels (`instagram`): Graph API resumable binary upload to
        rupload.facebook.com -> poll FINISHED -> `media_publish`.
      * Multi-Platform Webhook (`webhook`): Multipart/JSON POST to n8n / Make /
        Postiz / Zernio / Discord / custom bridge with optional Bearer token.
  - Every connector supports `dry_run` and `test_connection()` validation.
"""

import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_JOBS_DB_PATH = os.path.join(_REPO_ROOT, "output", "tmp", "jobs.sqlite3")
DEFAULT_TOKENS_DIR = os.path.join(_REPO_ROOT, "output", "tmp", "tokens")

PUBLISH_PLATFORMS = ("youtube", "instagram", "webhook")
PUBLISH_STATUSES = ("draft", "scheduled", "uploading", "published", "dry_run_ok", "failed", "canceled")
PUBLISH_VISIBILITIES = ("public", "unlisted", "private")

YOUTUBE_AUTH_BASE = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload "
    "https://www.googleapis.com/auth/youtube.readonly"
)

IG_GRAPH_API_VERSION = os.getenv("IG_GRAPH_API_VERSION", "v25.0")
IG_GRAPH_BASE = f"https://graph.facebook.com/{IG_GRAPH_API_VERSION}"
IG_RUPLOAD_BASE = f"https://rupload.facebook.com/ig-api-upload/{IG_GRAPH_API_VERSION}"

UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
STREAM_READ_CHUNK_BYTES = 1024 * 1024


def _now() -> float:
    return round(time.time(), 3)


def _atomic_write_json(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_p = f"{path}.tmp"
    with open(tmp_p, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp_p, path)


def _read_json(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def mask_secret(val: Optional[str]) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"


def _read_env_map(env_path: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not os.path.isfile(env_path):
        return out
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return out


def _write_env_updates(env_path: str, updates: Dict[str, str]) -> None:
    lines: List[str] = []
    if os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    remaining = dict(updates)
    new_lines: List[str] = []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        k = line.split("=", 1)[0].strip()
        if k in remaining:
            val = remaining.pop(k)
            new_lines.append(f"{k}={val}")
            os.environ[k] = val
        else:
            new_lines.append(line)

    for k, val in remaining.items():
        new_lines.append(f"{k}={val}")
        os.environ[k] = val

    os.makedirs(os.path.dirname(os.path.abspath(env_path)), exist_ok=True)
    tmp_p = f"{env_path}.tmp"
    with open(tmp_p, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")
    os.replace(tmp_p, env_path)


def _get_cred(env_map: Dict[str, str], key: str, fallback: str = "") -> str:
    return (env_map.get(key) or os.getenv(key) or fallback or "").strip()


class _ChunkedFileStream:
    """Iterable file reader yielding 1 MB chunks with known length for zero-RAM streaming."""

    def __init__(self, path: str, total_size: int, chunk_size: int = STREAM_READ_CHUNK_BYTES) -> None:
        self.path = path
        self.total_size = total_size
        self.chunk_size = chunk_size

    def __len__(self) -> int:
        return self.total_size

    def __iter__(self):
        with open(self.path, "rb") as f:
            while True:
                chunk = f.read(self.chunk_size)
                if not chunk:
                    break
                yield chunk


class _MultipartStream:
    """Iterable multipart/form-data body streaming file bytes in chunks."""

    def __init__(
        self,
        prefix: bytes,
        video_path: str,
        suffix: bytes,
        total_size: int,
        chunk_size: int = STREAM_READ_CHUNK_BYTES,
    ) -> None:
        self.prefix = prefix
        self.video_path = video_path
        self.suffix = suffix
        self.total_size = total_size
        self.chunk_size = chunk_size

    def __len__(self) -> int:
        return self.total_size

    def __iter__(self):
        if self.prefix:
            yield self.prefix
        with open(self.video_path, "rb") as f:
            while True:
                chunk = f.read(self.chunk_size)
                if not chunk:
                    break
                yield chunk
        if self.suffix:
            yield self.suffix


def _http_request(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    data: Optional[Any] = None,
    timeout: float = 30.0,
) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method.upper())
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, resp.read()
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read()
        except Exception:
            pass
        resp_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        return int(e.code), resp_headers, body


def _parse_json_bytes(raw: bytes) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except Exception:
        return {"raw": raw.decode("utf-8", errors="replace")}


def _ensure_shorts_tag(text: str, include_shorts: bool) -> str:
    clean = (text or "").strip()
    if not include_shorts:
        return clean
    if "#shorts" in clean.lower():
        return clean
    return f"{clean} #Shorts".strip()


# ---------------------------------------------------------------------------
# Token & Platform Credential Helpers
# ---------------------------------------------------------------------------

def get_tokens_dir(repo_root: str = _REPO_ROOT) -> str:
    d = os.path.join(repo_root, "output", "tmp", "tokens")
    os.makedirs(d, exist_ok=True)
    return d


def load_platform_token_data(platform: str, repo_root: str = _REPO_ROOT) -> Dict[str, Any]:
    return _read_json(os.path.join(get_tokens_dir(repo_root), f"{platform}.json"))


def save_platform_token_data(platform: str, data: Dict[str, Any], repo_root: str = _REPO_ROOT) -> str:
    p = os.path.join(get_tokens_dir(repo_root), f"{platform}.json")
    _atomic_write_json(p, data)
    return p


def get_accounts_overview(repo_root: str = _REPO_ROOT) -> Dict[str, Any]:
    env_map = _read_env_map(os.path.join(repo_root, ".env"))
    yt_tok = load_platform_token_data("youtube", repo_root)
    ig_tok = load_platform_token_data("instagram", repo_root)
    wh_tok = load_platform_token_data("webhook", repo_root)

    yt_client_id = _get_cred(env_map, "GOOGLE_CLIENT_ID")
    yt_client_secret = _get_cred(env_map, "GOOGLE_CLIENT_SECRET")
    yt_refresh = (yt_tok.get("refresh_token") or _get_cred(env_map, "YOUTUBE_REFRESH_TOKEN")).strip()

    ig_user_id = (ig_tok.get("ig_user_id") or _get_cred(env_map, "IG_USER_ID")).strip()
    ig_access_token = (ig_tok.get("access_token") or _get_cred(env_map, "IG_ACCESS_TOKEN")).strip()

    wh_url = (wh_tok.get("webhook_url") or _get_cred(env_map, "PUBLISH_WEBHOOK_URL")).strip()
    wh_token = (wh_tok.get("webhook_token") or _get_cred(env_map, "PUBLISH_WEBHOOK_TOKEN")).strip()
    wh_send_mode = (wh_tok.get("send_mode") or "multipart").strip().lower()
    if wh_send_mode not in ("multipart", "json"):
        wh_send_mode = "multipart"

    return {
        "youtube": {
            "platform": "youtube",
            "label": "YouTube Shorts",
            "configured": bool(yt_client_id and yt_client_secret),
            "connected": bool(yt_client_id and yt_client_secret and yt_refresh),
            "channel_title": yt_tok.get("channel_title") or "",
            "fields": {
                "GOOGLE_CLIENT_ID": mask_secret(yt_client_id),
                "GOOGLE_CLIENT_SECRET": mask_secret(yt_client_secret),
                "refresh_token_present": bool(yt_refresh),
            },
        },
        "instagram": {
            "platform": "instagram",
            "label": "Instagram Reels",
            "configured": bool(ig_user_id and ig_access_token),
            "connected": bool(ig_user_id and ig_access_token),
            "username": ig_tok.get("username") or "",
            "fields": {
                "IG_USER_ID": mask_secret(ig_user_id),
                "IG_ACCESS_TOKEN": mask_secret(ig_access_token),
            },
        },
        "webhook": {
            "platform": "webhook",
            "label": "Multi-Platform Webhook",
            "configured": bool(wh_url),
            "connected": bool(wh_url),
            "send_mode": wh_send_mode,
            "fields": {
                "webhook_url": wh_url,
                "webhook_token": mask_secret(wh_token),
                "send_mode": wh_send_mode,
            },
        },
    }


def save_platform_config(
    platform: str,
    updates: Dict[str, Any],
    repo_root: str = _REPO_ROOT,
) -> Dict[str, Any]:
    env_path = os.path.join(repo_root, ".env")
    env_updates: Dict[str, str] = {}

    def _valid_secret(v: Any) -> Optional[str]:
        s = str(v or "").strip()
        if not s or "..." in s or s.startswith("****"):
            return None
        return s

    if platform == "youtube":
        cid = _valid_secret(updates.get("GOOGLE_CLIENT_ID") or updates.get("client_id"))
        csec = _valid_secret(updates.get("GOOGLE_CLIENT_SECRET") or updates.get("client_secret"))
        rtok = _valid_secret(updates.get("refresh_token"))
        if cid:
            env_updates["GOOGLE_CLIENT_ID"] = cid
        if csec:
            env_updates["GOOGLE_CLIENT_SECRET"] = csec
        if rtok:
            tok = load_platform_token_data("youtube", repo_root)
            tok["refresh_token"] = rtok
            tok["updated_at"] = _now()
            save_platform_token_data("youtube", tok, repo_root)

    elif platform == "instagram":
        uid = _valid_secret(updates.get("IG_USER_ID") or updates.get("ig_user_id"))
        atok = _valid_secret(updates.get("IG_ACCESS_TOKEN") or updates.get("access_token"))
        tok = load_platform_token_data("instagram", repo_root)
        if uid:
            env_updates["IG_USER_ID"] = uid
            tok["ig_user_id"] = uid
        if atok:
            env_updates["IG_ACCESS_TOKEN"] = atok
            tok["access_token"] = atok
        if uid or atok:
            tok["updated_at"] = _now()
            save_platform_token_data("instagram", tok, repo_root)

    elif platform == "webhook":
        url = str(updates.get("webhook_url") or updates.get("PUBLISH_WEBHOOK_URL") or "").strip()
        btok = _valid_secret(updates.get("webhook_token") or updates.get("PUBLISH_WEBHOOK_TOKEN"))
        send_mode = str(updates.get("send_mode") or "multipart").strip().lower()
        if send_mode not in ("multipart", "json"):
            send_mode = "multipart"
        tok = load_platform_token_data("webhook", repo_root)
        if url:
            env_updates["PUBLISH_WEBHOOK_URL"] = url
            tok["webhook_url"] = url
        if btok:
            env_updates["PUBLISH_WEBHOOK_TOKEN"] = btok
            tok["webhook_token"] = btok
        elif updates.get("clear_token"):
            env_updates["PUBLISH_WEBHOOK_TOKEN"] = ""
            tok["webhook_token"] = ""
        tok["send_mode"] = send_mode
        tok["updated_at"] = _now()
        save_platform_token_data("webhook", tok, repo_root)

    else:
        raise ValueError(f"Unsupported platform: {platform}")

    if env_updates:
        _write_env_updates(env_path, env_updates)
    return get_accounts_overview(repo_root)


# ---------------------------------------------------------------------------
# Modular Connectors: YouTube Shorts, Instagram Reels, Webhook
# ---------------------------------------------------------------------------

def build_youtube_oauth_url(
    redirect_uri: str,
    repo_root: str = _REPO_ROOT,
    state: Optional[str] = None,
) -> Dict[str, str]:
    env_map = _read_env_map(os.path.join(repo_root, ".env"))
    client_id = _get_cred(env_map, "GOOGLE_CLIENT_ID")
    if not client_id:
        raise ValueError("GOOGLE_CLIENT_ID is not configured in .env")
    oauth_state = state or secrets.token_urlsafe(24)
    now = _now()
    state_path = os.path.join(get_tokens_dir(repo_root), "youtube_oauth_state.json")
    _atomic_write_json(
        state_path,
        {
            "state": oauth_state,
            "created_at": now,
            "expires_at": now + 900.0,
        },
    )
    params = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": YOUTUBE_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "state": oauth_state,
        }
    )
    return {
        "auth_url": f"{YOUTUBE_AUTH_BASE}?{params}",
        "redirect_uri": redirect_uri,
        "state": oauth_state,
    }


def verify_and_consume_youtube_oauth_state(
    state: Optional[str],
    repo_root: str = _REPO_ROOT,
) -> Tuple[bool, str]:
    """Verify OAuth state nonce against persisted file with 15-min TTL and consume on success."""
    if not state or not str(state).strip():
        return False, "Missing OAuth state parameter."
    state_path = os.path.join(get_tokens_dir(repo_root), "youtube_oauth_state.json")
    if not os.path.isfile(state_path):
        return False, "OAuth state missing or already consumed. Restart YouTube OAuth."
    data = _read_json(state_path)
    expected = str(data.get("state") or "")
    expires_at = float(data.get("expires_at") or 0.0)
    if expires_at < _now():
        try:
            os.remove(state_path)
        except OSError:
            pass
        return False, "OAuth state expired. Please retry connecting YouTube."
    if not expected or not secrets.compare_digest(str(state), expected):
        return False, "Invalid OAuth state parameter (CSRF validation failed)."
    try:
        os.remove(state_path)
    except OSError:
        pass
    return True, ""


def exchange_youtube_oauth_code(
    code: str,
    redirect_uri: str,
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> Dict[str, Any]:
    env_map = _read_env_map(os.path.join(repo_root, ".env"))
    client_id = _get_cred(env_map, "GOOGLE_CLIENT_ID")
    client_secret = _get_cred(env_map, "GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise ValueError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set in .env")

    body = urllib.parse.urlencode(
        {
            "code": code.strip(),
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")

    status, _, raw = http_fn(
        YOUTUBE_TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=body,
        timeout=20.0,
    )
    data = _parse_json_bytes(raw)
    if status >= 400 or "error" in data:
        raise RuntimeError(f"YouTube OAuth token exchange failed ({status}): {data}")

    existing = load_platform_token_data("youtube", repo_root)
    refresh_token = data.get("refresh_token") or existing.get("refresh_token") or ""
    token_record = {
        "access_token": data.get("access_token", ""),
        "refresh_token": refresh_token,
        "token_type": data.get("token_type", "Bearer"),
        "scope": data.get("scope", YOUTUBE_SCOPES),
        "expires_at": _now() + float(data.get("expires_in", 3500)),
        "updated_at": _now(),
    }
    save_platform_token_data("youtube", token_record, repo_root)
    return token_record


def refresh_youtube_access_token(
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> str:
    env_map = _read_env_map(os.path.join(repo_root, ".env"))
    client_id = _get_cred(env_map, "GOOGLE_CLIENT_ID")
    client_secret = _get_cred(env_map, "GOOGLE_CLIENT_SECRET")
    tok = load_platform_token_data("youtube", repo_root)
    refresh_token = (tok.get("refresh_token") or _get_cred(env_map, "YOUTUBE_REFRESH_TOKEN")).strip()

    if tok.get("access_token") and float(tok.get("expires_at") or 0) > (_now() + 60):
        return str(tok["access_token"])

    if not client_id or not client_secret or not refresh_token:
        raise ValueError("YouTube OAuth credentials or refresh token missing. Connect YouTube first.")

    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")

    status, _, raw = http_fn(
        YOUTUBE_TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=body,
        timeout=20.0,
    )
    data = _parse_json_bytes(raw)
    if status >= 400 or not data.get("access_token"):
        raise RuntimeError(f"YouTube token refresh failed ({status}): {data}")

    tok["access_token"] = data["access_token"]
    tok["expires_at"] = _now() + float(data.get("expires_in", 3500))
    tok["updated_at"] = _now()
    save_platform_token_data("youtube", tok, repo_root)
    return str(tok["access_token"])


def test_youtube_connection(
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> Dict[str, Any]:
    access_token = refresh_youtube_access_token(repo_root=repo_root, http_fn=http_fn)
    status, _, raw = http_fn(
        f"{YOUTUBE_CHANNELS_URL}?part=snippet&mine=true",
        method="GET",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15.0,
    )
    data = _parse_json_bytes(raw)
    if status >= 400:
        raise RuntimeError(f"YouTube channel check failed ({status}): {data}")
    items = data.get("items") or []
    channel_title = items[0].get("snippet", {}).get("title", "Connected Channel") if items else "Connected (No Channel)"
    tok = load_platform_token_data("youtube", repo_root)
    tok["channel_title"] = channel_title
    save_platform_token_data("youtube", tok, repo_root)
    return {
        "ok": True,
        "platform": "youtube",
        "account_name": channel_title,
        "message": f"YouTube OAuth verified for channel: {channel_title}",
    }


def publish_youtube_short(
    video_path: str,
    title: str,
    description: str,
    tags: Optional[List[str]] = None,
    visibility: str = "private",
    include_shorts_tag: bool = True,
    publish_at_iso: Optional[str] = None,
    dry_run: bool = False,
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> Dict[str, Any]:
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"MP4 file not found: {video_path}")

    final_title = _ensure_shorts_tag(title or "ClipHavoc Short", include_shorts_tag)[:100]
    final_desc = _ensure_shorts_tag(description or "", include_shorts_tag)
    clean_tags = [str(t).lstrip("#").strip() for t in (tags or []) if str(t).strip()]
    if include_shorts_tag and not any(t.lower() == "shorts" for t in clean_tags):
        clean_tags.append("Shorts")

    vis = visibility if visibility in PUBLISH_VISIBILITIES else "private"
    status_obj: Dict[str, Any] = {
        "privacyStatus": vis,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at_iso and vis == "private":
        status_obj["publishAt"] = publish_at_iso

    metadata = {
        "snippet": {
            "title": final_title,
            "description": final_desc,
            "tags": clean_tags[:15],
            "categoryId": "20",  # Gaming
        },
        "status": status_obj,
    }

    if dry_run:
        env_map = _read_env_map(os.path.join(repo_root, ".env"))
        tok = load_platform_token_data("youtube", repo_root)
        has_creds = bool(_get_cred(env_map, "GOOGLE_CLIENT_ID") and (tok.get("refresh_token") or _get_cred(env_map, "YOUTUBE_REFRESH_TOKEN")))
        return {
            "ok": True,
            "dry_run": True,
            "platform": "youtube",
            "remote_id": "dry_run_youtube",
            "published_url": "",
            "message": f"Dry-run validated YouTube Shorts payload ({vis}, creds={'ok' if has_creds else 'missing'}): {final_title}",
            "metadata": metadata,
        }

    access_token = refresh_youtube_access_token(repo_root=repo_root, http_fn=http_fn)
    file_size = os.path.getsize(video_path)
    init_url = f"{YOUTUBE_UPLOAD_URL}?uploadType=resumable&part=snippet,status"
    init_headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Length": str(file_size),
        "X-Upload-Content-Type": "video/mp4",
    }
    status_code, resp_headers, raw = http_fn(
        init_url,
        method="POST",
        headers=init_headers,
        data=json.dumps(metadata).encode("utf-8"),
        timeout=30.0,
    )
    if status_code >= 400:
        raise RuntimeError(f"YouTube resumable session init failed ({status_code}): {_parse_json_bytes(raw)}")

    upload_session_url = resp_headers.get("location")
    if not upload_session_url:
        raise RuntimeError("YouTube resumable session response missing Location header")

    # Streamed 8 MB resumable upload (keeps RAM flat even for large files)
    up_status = 0
    up_raw = b""
    with open(video_path, "rb") as vf:
        if file_size <= UPLOAD_CHUNK_BYTES:
            chunk = vf.read(UPLOAD_CHUNK_BYTES)
            up_status, _, up_raw = http_fn(
                upload_session_url,
                method="PUT",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                },
                data=chunk,
                timeout=300.0,
            )
        else:
            offset = 0
            while offset < file_size:
                chunk = vf.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                chunk_end = offset + len(chunk) - 1
                up_status, _, up_raw = http_fn(
                    upload_session_url,
                    method="PUT",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{chunk_end}/{file_size}",
                    },
                    data=chunk,
                    timeout=300.0,
                )
                offset += len(chunk)
                if up_status in (200, 201):
                    break
                if up_status != 308:
                    break
    up_data = _parse_json_bytes(up_raw)
    if up_status >= 400 or not up_data.get("id"):
        raise RuntimeError(f"YouTube video upload failed ({up_status}): {up_data}")

    vid = str(up_data["id"])
    return {
        "ok": True,
        "dry_run": False,
        "platform": "youtube",
        "remote_id": vid,
        "published_url": f"https://youtube.com/shorts/{vid}",
        "response": up_data,
    }


def _get_instagram_creds(repo_root: str = _REPO_ROOT) -> Tuple[str, str]:
    env_map = _read_env_map(os.path.join(repo_root, ".env"))
    tok = load_platform_token_data("instagram", repo_root)
    ig_user_id = (tok.get("ig_user_id") or _get_cred(env_map, "IG_USER_ID")).strip()
    ig_token = (tok.get("access_token") or _get_cred(env_map, "IG_ACCESS_TOKEN")).strip()
    return ig_user_id, ig_token


def test_instagram_connection(
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> Dict[str, Any]:
    ig_user_id, ig_token = _get_instagram_creds(repo_root)
    if not ig_user_id or not ig_token:
        raise ValueError("IG_USER_ID and IG_ACCESS_TOKEN must be configured first.")
    qs = urllib.parse.urlencode({"fields": "id,username"})
    status, _, raw = http_fn(
        f"{IG_GRAPH_BASE}/{ig_user_id}?{qs}",
        method="GET",
        headers={"Authorization": f"Bearer {ig_token}"},
        timeout=15.0,
    )
    data = _parse_json_bytes(raw)
    if status >= 400 or "error" in data:
        raise RuntimeError(f"Instagram Graph API check failed ({status}): {data}")
    username = data.get("username") or ig_user_id
    tok = load_platform_token_data("instagram", repo_root)
    tok["username"] = username
    save_platform_token_data("instagram", tok, repo_root)
    return {
        "ok": True,
        "platform": "instagram",
        "account_name": f"@{username}",
        "message": f"Instagram Graph API verified for @{username}",
    }


def publish_instagram_reel(
    video_path: str,
    caption: str,
    dry_run: bool = False,
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
    poll_interval_sec: float = 3.0,
    max_polls: int = 30,
) -> Dict[str, Any]:
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"MP4 file not found: {video_path}")
    ig_user_id, ig_token = _get_instagram_creds(repo_root)

    if dry_run:
        has_creds = bool(ig_user_id and ig_token)
        return {
            "ok": True,
            "dry_run": True,
            "platform": "instagram",
            "remote_id": "dry_run_instagram",
            "published_url": "",
            "message": f"Dry-run validated Instagram Reels payload (creds={'ok' if has_creds else 'missing'}).",
        }

    if not ig_user_id or not ig_token:
        raise ValueError("IG_USER_ID and IG_ACCESS_TOKEN must be configured before publishing to Instagram.")

    # Step 1: Create resumable Reels container
    init_body = urllib.parse.urlencode(
        {
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": caption or "",
            "share_to_feed": "true",
        }
    ).encode("utf-8")
    st1, _, raw1 = http_fn(
        f"{IG_GRAPH_BASE}/{ig_user_id}/media",
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Bearer {ig_token}",
        },
        data=init_body,
        timeout=30.0,
    )
    d1 = _parse_json_bytes(raw1)
    if st1 >= 400 or not d1.get("id"):
        raise RuntimeError(f"Instagram container init failed ({st1}): {d1}")

    creation_id = str(d1["id"])
    upload_uri = str(d1.get("uri") or f"{IG_RUPLOAD_BASE}/{creation_id}")

    # Step 2: Resumable binary upload to rupload.facebook.com (streamed in chunks)
    file_size = os.path.getsize(video_path)
    if http_fn is _http_request or file_size > UPLOAD_CHUNK_BYTES:
        upload_body: Any = _ChunkedFileStream(video_path, file_size)
    else:
        with open(video_path, "rb") as vf:
            upload_body = vf.read()
    st2, _, raw2 = http_fn(
        upload_uri,
        method="POST",
        headers={
            "Authorization": f"Bearer {ig_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Length": str(file_size),
            "Content-Type": "application/octet-stream",
        },
        data=upload_body,
        timeout=300.0,
    )
    d2 = _parse_json_bytes(raw2)
    if st2 >= 400:
        raise RuntimeError(f"Instagram binary upload failed ({st2}): {d2}")

    # Step 3: Poll status_code == FINISHED
    finished = False
    last_status: Dict[str, Any] = {}
    for _ in range(max(1, max_polls)):
        qs = urllib.parse.urlencode({"fields": "status_code,status"})
        st_p, _, raw_p = http_fn(
            f"{IG_GRAPH_BASE}/{creation_id}?{qs}",
            method="GET",
            headers={"Authorization": f"Bearer {ig_token}"},
            timeout=15.0,
        )
        dp = _parse_json_bytes(raw_p)
        last_status = dp
        code = str(dp.get("status_code") or "").upper()
        if st_p >= 400 or code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram media processing failed ({st_p}): {dp}")
        if code == "FINISHED":
            finished = True
            break
        if poll_interval_sec > 0:
            time.sleep(poll_interval_sec)

    if not finished:
        raise TimeoutError(f"Instagram container {creation_id} timed out waiting for FINISHED: {last_status}")

    # Step 4: media_publish
    pub_body = urllib.parse.urlencode({"creation_id": creation_id}).encode("utf-8")
    st3, _, raw3 = http_fn(
        f"{IG_GRAPH_BASE}/{ig_user_id}/media_publish",
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Bearer {ig_token}",
        },
        data=pub_body,
        timeout=30.0,
    )
    d3 = _parse_json_bytes(raw3)
    if st3 >= 400 or not d3.get("id"):
        raise RuntimeError(f"Instagram media_publish failed ({st3}): {d3}")

    media_id = str(d3["id"])
    permalink = ""
    try:
        qs_link = urllib.parse.urlencode({"fields": "permalink"})
        st_l, _, raw_l = http_fn(
            f"{IG_GRAPH_BASE}/{media_id}?{qs_link}",
            method="GET",
            headers={"Authorization": f"Bearer {ig_token}"},
            timeout=10.0,
        )
        if st_l < 400:
            permalink = str(_parse_json_bytes(raw_l).get("permalink") or "")
    except Exception:
        pass

    return {
        "ok": True,
        "dry_run": False,
        "platform": "instagram",
        "remote_id": media_id,
        "published_url": permalink or f"https://www.instagram.com/reel/{media_id}/",
        "response": d3,
    }


def _get_webhook_creds(repo_root: str = _REPO_ROOT) -> Tuple[str, str, str]:
    env_map = _read_env_map(os.path.join(repo_root, ".env"))
    tok = load_platform_token_data("webhook", repo_root)
    url = (tok.get("webhook_url") or _get_cred(env_map, "PUBLISH_WEBHOOK_URL")).strip()
    token = (tok.get("webhook_token") or _get_cred(env_map, "PUBLISH_WEBHOOK_TOKEN")).strip()
    send_mode = (tok.get("send_mode") or "multipart").strip().lower()
    if send_mode not in ("multipart", "json"):
        send_mode = "multipart"
    return url, token, send_mode


def test_webhook_connection(
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> Dict[str, Any]:
    wh_url, wh_token, send_mode = _get_webhook_creds(repo_root)
    if not wh_url or not wh_url.startswith(("http://", "https://")):
        raise ValueError("Configure a valid http(s) Webhook URL first.")

    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if wh_token:
        headers["Authorization"] = f"Bearer {wh_token}"
    ping = json.dumps({"event": "cliphavoc_ping", "dry_run": True, "timestamp": _now()}).encode("utf-8")
    status, _, raw = http_fn(wh_url, method="POST", headers=headers, data=ping, timeout=15.0)
    if status >= 400:
        raise RuntimeError(f"Webhook returned HTTP {status}: {_parse_json_bytes(raw)}")
    return {
        "ok": True,
        "platform": "webhook",
        "account_name": wh_url,
        "message": f"Webhook reachable (HTTP {status}, mode={send_mode})",
    }


def _build_multipart_envelope(fields: Dict[str, str], file_field: str, filename: str) -> Tuple[bytes, bytes, str]:
    boundary = f"----ClipHavocBoundary{uuid.uuid4().hex}"
    pre_chunks: List[bytes] = []
    for k, v in fields.items():
        pre_chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        pre_chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        pre_chunks.append(f"{v}\r\n".encode("utf-8"))

    mime_type = mimetypes.guess_type(filename)[0] or "video/mp4"
    pre_chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    pre_chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8")
    )
    prefix = b"".join(pre_chunks)
    suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return prefix, suffix, f"multipart/form-data; boundary={boundary}"


def _encode_multipart(fields: Dict[str, str], file_field: str, filename: str, file_bytes: bytes) -> Tuple[bytes, str]:
    prefix, suffix, ctype = _build_multipart_envelope(fields, file_field, filename)
    return prefix + file_bytes + suffix, ctype


def publish_webhook(
    video_path: str,
    metadata: Dict[str, Any],
    dry_run: bool = False,
    repo_root: str = _REPO_ROOT,
    http_fn: Callable = _http_request,
) -> Dict[str, Any]:
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"MP4 file not found: {video_path}")
    wh_url, wh_token, send_mode = _get_webhook_creds(repo_root)

    payload_meta = dict(metadata)
    payload_meta["local_video_path"] = os.path.abspath(video_path)
    payload_meta["file_size_bytes"] = os.path.getsize(video_path)
    payload_meta["timestamp"] = _now()

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "platform": "webhook",
            "remote_id": "dry_run_webhook",
            "published_url": "",
            "message": f"Dry-run validated webhook ({send_mode}, url={'set' if wh_url else 'missing'}).",
            "metadata": payload_meta,
        }

    if not wh_url or not wh_url.startswith(("http://", "https://")):
        raise ValueError("Webhook URL is not configured.")

    headers: Dict[str, str] = {}
    if wh_token:
        headers["Authorization"] = f"Bearer {wh_token}"

    if send_mode == "multipart":
        file_size = os.path.getsize(video_path)
        prefix, suffix, ctype = _build_multipart_envelope(
            {"metadata": json.dumps(payload_meta, ensure_ascii=False)},
            file_field="file",
            filename=os.path.basename(video_path),
        )
        total_len = len(prefix) + file_size + len(suffix)
        headers["Content-Type"] = ctype
        headers["Content-Length"] = str(total_len)
        if http_fn is _http_request or file_size > UPLOAD_CHUNK_BYTES:
            body: Any = _MultipartStream(prefix, video_path, suffix, total_len)
        else:
            with open(video_path, "rb") as vf:
                body = prefix + vf.read() + suffix
    else:
        body = json.dumps(payload_meta, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    status, _, raw = http_fn(wh_url, method="POST", headers=headers, data=body, timeout=180.0)
    resp_data = _parse_json_bytes(raw)
    if status >= 400:
        raise RuntimeError(f"Webhook upload failed ({status}): {resp_data}")

    return {
        "ok": True,
        "dry_run": False,
        "platform": "webhook",
        "remote_id": str(resp_data.get("id") or resp_data.get("post_id") or ""),
        "published_url": str(resp_data.get("url") or resp_data.get("published_url") or ""),
        "response": resp_data,
    }


# ---------------------------------------------------------------------------
# SQLite Publish Queue & Background Scheduler
# ---------------------------------------------------------------------------

class PublishQueue:
    """
    SQLite-backed publish scheduler (`publish_jobs` table in output/tmp/jobs.sqlite3)
    with per-platform spacing (`minutes_between_posts`) and rolling 24h cap
    (`daily_post_limit`).
    """

    def __init__(
        self,
        db_path: str = DEFAULT_JOBS_DB_PATH,
        repo_root: str = _REPO_ROOT,
        start_scheduler: bool = True,
        poll_interval_sec: float = 30.0,
        upload_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ):
        self.db_path = db_path
        self.repo_root = repo_root
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))
        self.upload_handler = upload_handler

        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._lock = threading.RLock()
        self._wake_evt = threading.Event()
        self._stop_evt = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None

        self._init_schema()
        self._recover_interrupted_uploads()

        if start_scheduler:
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop,
                name="ClipHavoc-PublishScheduler",
                daemon=True,
            )
            self._scheduler_thread.start()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS publish_jobs (
                        id TEXT PRIMARY KEY,
                        clip_id TEXT NOT NULL,
                        video_path TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        status TEXT NOT NULL,
                        title TEXT NOT NULL,
                        caption TEXT NOT NULL,
                        tags_json TEXT NOT NULL,
                        hashtags_json TEXT NOT NULL,
                        visibility TEXT NOT NULL,
                        include_shorts_tag INTEGER NOT NULL DEFAULT 1,
                        scheduled_at REAL,
                        publish_at_iso TEXT,
                        minutes_between_posts INTEGER NOT NULL DEFAULT 30,
                        daily_post_limit INTEGER NOT NULL DEFAULT 5,
                        dry_run INTEGER NOT NULL DEFAULT 0,
                        published_url TEXT,
                        remote_id TEXT,
                        error TEXT,
                        response_json TEXT,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        published_at REAL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_pub_status_sched ON publish_jobs(status, scheduled_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_pub_plat_pubat ON publish_jobs(platform, status, published_at)")
            finally:
                conn.close()

    def _recover_interrupted_uploads(self) -> None:
        now = _now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status='failed',
                        error='Server restarted while uploading; click Retry.',
                        updated_at=?
                    WHERE status='uploading'
                    """,
                    (now,),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            finally:
                conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        def _jl(val: Optional[str], default: Any) -> Any:
            if not val:
                return default
            try:
                return json.loads(val)
            except Exception:
                return default

        return {
            "id": row["id"],
            "clip_id": row["clip_id"],
            "video_path": row["video_path"],
            "platform": row["platform"],
            "status": row["status"],
            "title": row["title"],
            "caption": row["caption"],
            "tags": _jl(row["tags_json"], []),
            "hashtags": _jl(row["hashtags_json"], []),
            "visibility": row["visibility"],
            "include_shorts_tag": bool(row["include_shorts_tag"]),
            "scheduled_at": row["scheduled_at"],
            "publish_at_iso": row["publish_at_iso"],
            "minutes_between_posts": int(row["minutes_between_posts"] or 0),
            "daily_post_limit": int(row["daily_post_limit"] or 0),
            "dry_run": bool(row["dry_run"]),
            "published_url": row["published_url"] or "",
            "remote_id": row["remote_id"] or "",
            "error": row["error"],
            "response": _jl(row["response_json"], {}),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "published_at": row["published_at"],
        }

    def enqueue(
        self,
        clip_id: str,
        video_path: str,
        platform: str,
        title: str,
        caption: str = "",
        tags: Optional[List[str]] = None,
        hashtags: Optional[List[str]] = None,
        visibility: str = "private",
        include_shorts_tag: bool = True,
        status: str = "scheduled",
        scheduled_at: Optional[float] = None,
        publish_at_iso: Optional[str] = None,
        minutes_between_posts: int = 30,
        daily_post_limit: int = 5,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        plat = platform.strip().lower()
        if plat not in PUBLISH_PLATFORMS:
            raise ValueError(f"Unsupported publish platform: {platform}")
        st = status.strip().lower()
        if st not in ("draft", "scheduled"):
            st = "scheduled"
        vis = visibility.strip().lower()
        if vis not in PUBLISH_VISIBILITIES:
            vis = "private"

        now = _now()
        pub_id = f"pub_{uuid.uuid4().hex[:10]}"
        sched_ts = float(scheduled_at) if scheduled_at is not None else now

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, clip_id, video_path, platform, status, title, caption,
                        tags_json, hashtags_json, visibility, include_shorts_tag,
                        scheduled_at, publish_at_iso, minutes_between_posts, daily_post_limit,
                        dry_run, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pub_id,
                        clip_id,
                        video_path,
                        plat,
                        st,
                        title.strip() or clip_id,
                        caption.strip(),
                        json.dumps(tags or []),
                        json.dumps(hashtags or []),
                        vis,
                        1 if include_shorts_tag else 0,
                        sched_ts if st == "scheduled" else scheduled_at,
                        publish_at_iso,
                        max(0, int(minutes_between_posts)),
                        max(0, int(daily_post_limit)),
                        1 if dry_run else 0,
                        now,
                        now,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        if st == "scheduled":
            self._wake_evt.set()
        return self.get_job(pub_id)  # type: ignore

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_dict(row) if row else None
        finally:
            conn.close()

    def list_jobs(self, limit: int = 100) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM publish_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def cancel_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
                if not row:
                    conn.execute("COMMIT")
                    return None
                if row["status"] == "uploading":
                    conn.execute("COMMIT")
                    raise ValueError("Cannot cancel a publish job while uploading")
                if row["status"] in ("published", "dry_run_ok", "canceled"):
                    conn.execute("COMMIT")
                    return self._row_to_dict(row)
                conn.execute(
                    "UPDATE publish_jobs SET status='canceled', updated_at=? WHERE id=?",
                    (now, job_id),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()
        return self.get_job(job_id)

    def retry_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
                if not row:
                    conn.execute("COMMIT")
                    return None
                if row["status"] in ("published", "uploading"):
                    conn.execute("COMMIT")
                    raise ValueError(f"Cannot retry a publish job in '{row['status']}' state")
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status='scheduled', scheduled_at=?, error=NULL, updated_at=?
                    WHERE id=?
                    """,
                    (now, now, job_id),
                )
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()
        self._wake_evt.set()
        return self.get_job(job_id)

    def get_platform_stats(self, now: Optional[float] = None) -> Dict[str, Any]:
        ts = now if now is not None else _now()
        day_cutoff = ts - 86400.0
        conn = self._connect()
        try:
            counts: Dict[str, int] = {s: 0 for s in PUBLISH_STATUSES}
            for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM publish_jobs GROUP BY status").fetchall():
                counts[str(row["status"])] = int(row["cnt"])

            published_24h: Dict[str, int] = {p: 0 for p in PUBLISH_PLATFORMS}
            for row in conn.execute(
                "SELECT platform, COUNT(*) AS cnt FROM publish_jobs WHERE status='published' AND published_at >= ? GROUP BY platform",
                (day_cutoff,),
            ).fetchall():
                published_24h[str(row["platform"])] = int(row["cnt"])
            return {"counts": counts, "published_24h": published_24h}
        finally:
            conn.close()

    def _claim_next_due_job(self, now: float) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        """
        Atomically claim at most 1 due `scheduled` job while enforcing per-platform
        `minutes_between_posts` and rolling 24h `daily_post_limit`.
        """
        notes: List[str] = []
        day_cutoff = now - 86400.0
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                due_rows = conn.execute(
                    """
                    SELECT * FROM publish_jobs
                    WHERE status='scheduled' AND (scheduled_at IS NULL OR scheduled_at <= ?)
                    ORDER BY COALESCE(scheduled_at, created_at) ASC, created_at ASC
                    """,
                    (now,),
                ).fetchall()

                for row in due_rows:
                    plat = str(row["platform"])
                    # Never overlap two simultaneous uploads on the same platform
                    active = conn.execute(
                        "SELECT COUNT(*) FROM publish_jobs WHERE platform=? AND status='uploading'",
                        (plat,),
                    ).fetchone()[0]
                    if active > 0:
                        continue

                    daily_limit = int(row["daily_post_limit"] or 0)
                    if daily_limit > 0:
                        recent_count = conn.execute(
                            """
                            SELECT COUNT(*) FROM publish_jobs
                            WHERE platform=? AND status='published' AND dry_run=0 AND published_at >= ?
                            """,
                            (plat, day_cutoff),
                        ).fetchone()[0]
                        if recent_count >= daily_limit:
                            notes.append(f"{row['id']} deferred: {plat} daily limit ({daily_limit}) reached")
                            continue

                    min_gap_min = int(row["minutes_between_posts"] or 0)
                    if min_gap_min > 0:
                        last_row = conn.execute(
                            """
                            SELECT published_at FROM publish_jobs
                            WHERE platform=? AND status='published' AND dry_run=0 AND published_at IS NOT NULL
                            ORDER BY published_at DESC LIMIT 1
                            """,
                            (plat,),
                        ).fetchone()
                        if last_row and last_row["published_at"] is not None:
                            elapsed = now - float(last_row["published_at"])
                            req_sec = float(min_gap_min) * 60.0
                            if elapsed < req_sec:
                                notes.append(
                                    f"{row['id']} deferred: {plat} spacing {int(req_sec - elapsed)}s remaining"
                                )
                                continue

                    conn.execute(
                        "UPDATE publish_jobs SET status='uploading', error=NULL, updated_at=? WHERE id=?",
                        (now, row["id"]),
                    )
                    claimed = conn.execute("SELECT * FROM publish_jobs WHERE id=?", (row["id"],)).fetchone()
                    conn.execute("COMMIT")
                    return self._row_to_dict(claimed), notes

                conn.execute("COMMIT")
                return None, notes
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def _execute_publish(self, job: Dict[str, Any]) -> Dict[str, Any]:
        if self.upload_handler is not None:
            return self.upload_handler(job)

        plat = job["platform"]
        hashtags_str = " ".join(f"#{h.lstrip('#')}" for h in (job.get("hashtags") or []) if str(h).strip())
        full_caption = "\n\n".join(p for p in [job.get("caption", ""), hashtags_str] if p).strip()

        if plat == "youtube":
            return publish_youtube_short(
                video_path=job["video_path"],
                title=job["title"],
                description=full_caption,
                tags=job.get("tags") or [],
                visibility=job.get("visibility") or "private",
                include_shorts_tag=bool(job.get("include_shorts_tag", True)),
                publish_at_iso=job.get("publish_at_iso"),
                dry_run=bool(job.get("dry_run", False)),
                repo_root=self.repo_root,
            )
        if plat == "instagram":
            return publish_instagram_reel(
                video_path=job["video_path"],
                caption=_ensure_shorts_tag(f"{job['title']}\n\n{full_caption}".strip(), False),
                dry_run=bool(job.get("dry_run", False)),
                repo_root=self.repo_root,
            )
        if plat == "webhook":
            return publish_webhook(
                video_path=job["video_path"],
                metadata={
                    "publish_id": job["id"],
                    "clip_id": job["clip_id"],
                    "title": job["title"],
                    "caption": full_caption,
                    "tags": job.get("tags") or [],
                    "hashtags": job.get("hashtags") or [],
                    "visibility": job.get("visibility") or "private",
                    "include_shorts_tag": bool(job.get("include_shorts_tag", True)),
                    "scheduled_at": job.get("scheduled_at"),
                },
                dry_run=bool(job.get("dry_run", False)),
                repo_root=self.repo_root,
            )
        raise ValueError(f"Unknown publish platform: {plat}")

    def run_due_tick(self, now: Optional[float] = None, max_jobs: int = 5) -> Dict[str, Any]:
        """Claim and execute any due scheduled jobs respecting spacing and daily caps."""
        ts = now if now is not None else _now()
        processed: List[Dict[str, Any]] = []
        all_notes: List[str] = []

        for _ in range(max(1, max_jobs)):
            job, notes = self._claim_next_due_job(ts)
            all_notes.extend(notes)
            if not job:
                break

            try:
                res = self._execute_publish(job)
                done_ts = now if now is not None else _now()
                final_status = "dry_run_ok" if res.get("dry_run") else "published"
                with self._lock:
                    conn = self._connect()
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status=?,
                                published_url=?,
                                remote_id=?,
                                response_json=?,
                                error=NULL,
                                updated_at=?,
                                published_at=?
                            WHERE id=? AND status='uploading'
                            """,
                            (
                                final_status,
                                str(res.get("published_url") or ""),
                                str(res.get("remote_id") or ""),
                                json.dumps(res, ensure_ascii=False),
                                done_ts,
                                done_ts,
                                job["id"],
                            ),
                        )
                        conn.execute("COMMIT")
                    finally:
                        conn.close()
                updated = self.get_job(job["id"])
                if updated:
                    processed.append(updated)
            except Exception as exc:
                err_ts = now if now is not None else _now()
                with self._lock:
                    conn = self._connect()
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status='failed', error=?, updated_at=?
                            WHERE id=? AND status='uploading'
                            """,
                            (str(exc), err_ts, job["id"]),
                        )
                        conn.execute("COMMIT")
                    finally:
                        conn.close()
                updated = self.get_job(job["id"])
                if updated:
                    processed.append(updated)

        return {"processed": processed, "deferred_notes": all_notes}

    def _scheduler_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self.run_due_tick()
            except Exception as exc:
                print(f"[PublishScheduler] tick error: {exc}", flush=True)
            self._wake_evt.wait(timeout=self.poll_interval_sec)
            self._wake_evt.clear()

    def trigger_tick(self) -> None:
        self._wake_evt.set()

    def shutdown(self, wait: bool = False) -> None:
        self._stop_evt.set()
        self._wake_evt.set()
        if wait and self._scheduler_thread and self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=2.0)
