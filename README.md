# ClipHavoc — Autonomous 9:16 Gaming Shorts Engine & Local Studio

An open-source, clean-room Python + FFmpeg + Remotion pipeline paired with a local **60fps Studio Web UI** (`http://127.0.0.1:8787`) for discovering, editing, mastering, cleaning up, and scheduling 9:16 vertical gaming shorts (`1080×1920 @ 60fps`).

---

## Feature Matrix

| Capability | Details |
| :--- | :--- |
| **4 Production Modes** | `stream_clip` (audio/caption-first splits & blurred pillarbox), `npc_chaos` (in-game chaos bursts & cold opens), `faceless_guide` (4-beat AI-scripted guides + TTS), and `comparison_split` (locked 50/50 A/B comparison) via `workflow/run_mode.py`. |
| **Auto EN / Hinglish Captions** | `spoken_language=auto` routes clean English vs. Hinglish automatically: 5-layer Hinglish pipeline (Devanagari `\u0900-\u097F` gate → transliterator → permanent glossary lock → Gemini repair with validators → hard sanitizer) + optional **Oriserve Apex CT2** direct-Hinglish override (`HI2HINGLISH_MODEL`) and `.srt` sidecar export. |
| **Draft-First 60fps Studio** | Generate cheap multi-clip drafts (`--prepare-only --count N`), inspect 60fps HTML5 **Canvas 2D** preview with 2-box facecam/gameplay cropping, In/Out trim, dead-air pacing (`raw`/`normal`/`tight`), `1.0x–1.25x` speed, inline word edits, 5-panel safe-zone sheets, and bulk temp cleanup (`workflow/cleanup.py` or UI multi-select). |
| **Multi-Game Live Radar** | `workflow/core/live_radar.py` monitors watched creators across games, distinguishes live concurrent viewers from recent-VOD views, filters active streams, and records live segments or sends VODs into the Clip Generator queue. |
| **Publish Portal** | Local SQLite scheduler (`output/tmp/jobs.sqlite3`) with configurable per-platform spacing (`minutes_between_posts`), rolling 24h cap (`daily_post_limit`), and Dry-Run preview (`dry_run_ok`) supporting **YouTube Shorts** (OAuth 2.0), **Instagram Reels** (Graph API), and **Webhook Bridge** (n8n, Make, Discord, custom). |
| **Local Qwen3-TTS Cloning** | `workflow/core/tts_client.py` runs `Qwen3-TTS-12Hz` (`1.7B-Base` / `0.6B-Base`) in an isolated subprocess per script, releases 100% VRAM cleanly, falls back to Kokoro if configured, and aligns timestamps with Whisper (failing loudly unless `--dry-run-tts` is explicitly set). |

---

## 1-Click Windows Setup

### Prerequisites
- **Windows 10 / 11**
- **Python 3.10–3.12** (`3.12` recommended)
- **Node.js 18+** (Node `20 LTS` recommended)
- **FFmpeg & FFprobe** on `PATH`

### Install & Launch
1. **Double-click `ClipHavoc-Setup.bat`** (or run `.\scripts\install.ps1` in PowerShell):
   - Checks Python 3.10–3.12, Node.js >= 18, and FFmpeg (with `winget` prompts if missing).
   - Prompts for your AI cache drive/folder (defaults to `D:\ai-cache` if `D:` exists, or your repo drive) and sets `HF_HOME` and `TORCH_HOME` in `.env` + Windows User env vars so Whisper/PyTorch weights do not fill `C:`.
   - Creates `.venv`, installs `requirements.txt` (`--no-cache-dir`), installs `remotion/` (and verifies the Chromium Headless Shell via `npx.cmd remotion browser ensure`) and `studio/` Node dependencies, builds `studio/dist`, copies `.env.example` → `.env` if absent, and optionally creates a Desktop shortcut.
2. **Add your keys in `.env`:**
   - At minimum, set `GEMINI_API_KEY` (or `GROQ_API_KEY` / local Ollama) for AI hook selection & edit actions, and `YOUTUBE_API_KEY` if you use Live Radar search.
3. **Double-click `ClipHavoc-Start.bat`:**
   - Activates `.venv`, starts `workflow/studio_server.py` on `127.0.0.1:8787`, waits for `GET /api/health` to return `200`, and opens **ClipHavoc Studio** in your browser automatically.

> **Developer dev mode:** Run `.\start_studio.ps1` when actively editing React components to start both FastAPI (`:8787`) and Vite HMR (`:5173`).

---

## RTX 3050 8 GB VRAM & Performance Notes

ClipHavoc is engineered to stay stable on mid-range consumer GPUs (tested around **8 GB VRAM**, e.g. RTX 3050):
- **Dynamic Whisper VRAM Guard (`select_safe_whisper_model`):** Probes free GPU memory via `nvidia-smi` before loading `faster-whisper`: picks `large-v3` at `>= 3500 MB` free VRAM, steps down to `turbo` at `>= 1800 MB`, and falls back to `base` below `1800 MB` or on CPU-only machines.
- **Isolated Qwen3-TTS Pass:** `qwen_clone_worker.py` synthesizes all story beats in a dedicated subprocess and exits before Whisper runs word alignment, preventing PyTorch + Whisper VRAM collisions.
- **Hardware Encode Fallback (`media_guard.py`):** Uses `h264_nvenc` when verified and automatically falls back to `libx264` if NVENC is unavailable.
- **Remotion Headless Compositing:** Uses `--gl=swangle` and `--concurrency=4` on Windows to avoid Chromium ANGLE GPU tile artifacts during MP4 export.

---

## Honest Limits

Before deploying ClipHavoc in production, keep these real-world platform and licensing limits in mind:

1. **YouTube Bot Checks & Rate Limits:** `fast_ingest.py` auto-detects `deno`/`node` JS runtimes and retries `default` → `tv,web_safari` → `ios` → `mweb`, but aggressive IP/account blocks from YouTube may still require supplying a fresh `cookies.txt` or `--cookies-from-browser`.
2. **Instagram Reels Business Requirement:** Meta's Instagram Graph API Content Publishing endpoints (`/{ig_user_id}/media` & `media_publish`) strictly require an **Instagram Business or Creator** account linked to a Facebook Page, plus a valid long-lived `IG_ACCESS_TOKEN`. Personal Instagram accounts cannot publish via API.
3. **Remotion License Terms:** Remotion (`@remotion/*`, `remotion`) is **source-available, not MIT**. It is free for individuals and companies with 3 or fewer employees under Remotion's license; larger organizations must obtain a commercial Remotion license.
4. **Example Watchlist Presets & Content Rights:** `profiles/watchlist.json` ships with example creator handles for discovery only. Only download, clip, or publish broadcasts and VODs you own or have explicit creator permission/rights to reuse.

---

## Quick CLI Examples

```powershell
# 1. Draft-first discovery (fast preview manifests + frames without heavy full render)
.\.venv\Scripts\python.exe workflow/run_mode.py --mode stream_clip -i "https://youtu.be/VIDEO_ID" --prepare-only --count 3

# 2. Full 50/50 split render with gaming_hype style & safe-zone contact sheet
.\.venv\Scripts\python.exe workflow/run_mode.py --mode stream_clip -i "source.mp4" --preset split_50_50 --style gaming_hype --render --review-sheet

# 3. 30/70 creator-rostered split (uses profiles/creators.json crop coordinates)
.\.venv\Scripts\python.exe workflow/run_mode.py --mode stream_clip -i "source.mp4" --preset split_30_70 --streamer CreatorName --render

# 4. Faceless 4-beat guide with dry-run voiceover timing test
.\.venv\Scripts\python.exe workflow/run_mode.py --mode faceless_guide -i "gameplay.mp4" --topic "hidden boss skip" --dry-run-tts --render

# 5. Interactive & scriptable storage cleanup (removes clips + unreferenced raw VODs/temps safely)
.\.venv\Scripts\python.exe workflow/cleanup.py
.\.venv\Scripts\python.exe workflow/cleanup.py --list --orphans --dry-run

# 6. Run the full clean-room unit test suite
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

---

## Technical Specifications

| Parameter | Specification | Notes |
| :--- | :--- | :--- |
| **Output Format** | `1080 × 1920` (`9:16`) @ `60 fps` | Rendered via Remotion 4 (`--gl=swangle`) |
| **Audio Loudness** | `-14.0 ± 0.5 LUFS`, `<= -2.0 dBTP` | ITU-R BS.1770 / EBU R128 mastering + 4 ms jump-cut fades |
| **Safe Content Box** | `792 × 960 px` centered | Clears `288 px` top, `672 px` bottom, `192 px` right rail |
| **Local Database** | `output/tmp/jobs.sqlite3` | Tracks render queue jobs & multi-platform publish schedule |
| **Credential Storage** | `.env` & `output/tmp/tokens/` | Gitignored local-only OAuth tokens and API keys |
