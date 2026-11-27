# ClipHavoc — Architecture & Roadmap

## Overview
ClipHavoc is a local-first AI video clipping and publishing engine designed to ingest long-form gaming broadcasts and VODs, detect or draft viral moments across 4 production modes, edit at 60fps in a browser Studio UI, and render broadcast-compliant `1080x1920` vertical YouTube Shorts, Instagram Reels, and TikToks.

---

## 1. System Architecture

```
+------------------------------------------------------------------------+
|                         DISCOVERY & INGEST                             |
|  - Local Video/Audio Upload (HTTP multipart chunked upload, max 2 GB)  |
|  - YouTube VOD / Live Broadcasts (yt-dlp + fast_ingest + Live Radar)   |
+-----------------------------------v------------------------------------+
|                  SIGNAL, TRANSCRIPTION & CAPTION ROUTER                |
|  - Dynamic VRAM-Guarded Whisper (`faster-whisper` / Oriserve Apex CT2) |
|  - Auto English / Hinglish Caption Router + Permanent Glossary Lock    |
|  - LLM Story-Arc / Beat Director (`gemini-2.5-flash` / Groq / Ollama)  |
+-----------------------------------v------------------------------------+
|                CANONICAL MODES & STUDIO CANVAS EDITOR                  |
|  - Canonical Dispatcher (`workflow/run_mode.py`):                      |
|      `stream_clip` | `npc_chaos` | `faceless_guide` | `comparison_split`|
|  - Browser Studio (`workflow/studio_server.py` + `studio/` React UI)   |
|    with interactive 60fps Canvas 2D preview, 2-box cropper, trim & speed|
|  - SQLite WAL Queues (`output/tmp/jobs.sqlite3`): GPU-serialized lanes |
+-----------------------------------v------------------------------------+
|                REMOTION RENDERER & AUDIO MASTERING                     |
|  - Remotion 4 (`1080x1920` @ 60fps, `--gl=swangle`) + `.srt` export    |
|  - EBU R128 Audio Mastering (`workflow/audio_master.py`: `-14.0 LUFS`) |
|  - Automated QC Gate (`workflow/verify_render.py`: A/V sync, FPS, LUFS)|
+-----------------------------------v------------------------------------+
|                        PUBLISH PORTAL & CLEANUP                        |
|  - YouTube Shorts OAuth 2.0, Instagram Reels Graph API, Webhooks       |
|  - Reference-Counted Temp & Orphan Storage Cleaner (`workflow/cleanup`) |
+------------------------------------------------------------------------+
```

---

## 2. Implemented Features & Milestones

### Core Production Engine (`workflow/run_mode.py`)
- [x] **4 Production Modes**: `stream_clip`, `npc_chaos`, `faceless_guide`, and `comparison_split` emitting unified `remotion/public/job` + `output/shorts/*.manifest.json` drafts.
- [x] **Auto English / Hinglish Caption Routing**: Automatic language classification (`spoken_language=auto`), 5-layer Hinglish transliteration/repair + permanent glossary lock, optional Oriserve CT2 direct Hinglish model, and `.srt` export.
- [x] **Local Qwen3-TTS Voiceover Cloning**: Isolated subprocess synthesis (`qwen_clone_worker.py`) with strict fail-fast error handling (`--dry-run-tts` required for synthetic timing placeholders).

### Browser Studio, Queueing & Publishing
- [x] **Draft-First Studio UI (`studio/`)**: Live 60fps Canvas 2D preview (`CanvasPreview.tsx`), facecam/gameplay crop boxes (`split_50_50`, `split_30_70`, `split_42_58`, `full_game`, `full_cam`, `blurred_pillarbox`), In/Out trim, dead-air cuts, inline caption editing, and audio QA banners.
- [x] **Hardened SQLite WAL Job Queue**: Process-wide GPU/Remotion semaphore, per-stage subprocess watchdogs, and cancellable re-export process trees.
- [x] **Publish Portal (`workflow/core/publisher.py`)**: Per-platform spacing, rolling 24h limits, OAuth CSRF state validation, streamed uploads, and Dry-Run (`dry_run_ok`) testing.
- [x] **Broadcast Audio & QC**: `-14.0 LUFS` EBU R128 loudness normalization, pre-limiter gain staging, FPS/stream QC (`workflow/verify_render.py`), and safe storage cleanup (`workflow/core/storage_cleaner.py`).

### Legacy / Standalone Utilities
- **Canonical Entrypoint**: `workflow/run_mode.py` and `workflow/studio_server.py`
- **Legacy FFmpeg Pipeline & Longform**: `workflow/viral_short_pipeline.py`, `workflow/longform_builder.py`, `workflow/zernio_publish.py`
- **Agent Skill Definition**: `.agents/skills/viral-short-creation/SKILL.md`
