---
name: viral-short-creation
description: >-
  Standardized end-to-end local Python + FFmpeg + Remotion pipeline for converting long-form gaming
  broadcasts and live streams into high-converting 9:16 vertical shorts (1080x1920 @ 60fps) with
  Studio canvas editing, auto English/Hinglish routing, creator roster VOD discovery, EBU R128 audio
  mastering, and built-in multi-platform Publish Portal scheduling.
---

# ClipHavoc Viral Short Creation & Studio Workflow (Local Engine)

Standardized, 100% local workflow using Python (`workflow/run_mode.py`), FastAPI Studio (`workflow/studio_server.py` + `studio/` Canvas 2D editor), FFmpeg/NVENC (`workflow/audio_master.py`), Remotion 4 (`remotion/`, `--gl=swangle`), `yt-dlp`, `faster-whisper`, and `workflow/core/publisher.py` (with optional Zernio webhook/batch helpers in `workflow/zernio_publish.py`).

All API credentials (`GEMINI_API_KEY`, `YOUTUBE_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `IG_ACCESS_TOKEN`, `IG_USER_ID`, `ZERNIO_API_KEY`, etc.) are stored strictly in the repository-root `.env` file (`<repo-root>/.env`) and OAuth tokens in `output/tmp/tokens/`.

```
+----------------------------------------------------------------------------------------------------+
| 1. Live Radar / VOD Discovery (live_radar.py / find_streams.py) -> 2. Draft Generation (run_mode)  |
| 3. Studio 60fps Canvas Edit (trim/crop/captions) -> 4. Remotion 4 Render + -14 LUFS Master         |
| 5. Automated QC Gate (verify_render.py) -> 6. Approval Gate -> 7. Publish Portal / Cleanup         |
+----------------------------------------------------------------------------------------------------+
```

---

## 1. Production Standards Checklist

| Parameter | Required Standard | Enforcement Tool |
| :--- | :--- | :--- |
| **Resolution & FPS** | `1080 × 1920` (9:16 vertical) @ `60 fps` (QC gate `>= 24 fps`) | `remotion/` + `workflow/verify_render.py` |
| **Encoder** | `h264_nvenc` (automatic fallback to `libx264`) | `workflow/media_guard.py` / `workflow/audio_master.py` |
| **Duration** | `20.0s – 45.0s` (or multi-beat guides/splits) | `workflow/run_mode.py` |
| **Master Audio** | `-14.0 LUFS` (±1.0), True Peak `<= -2.0 dBTP` | `workflow/audio_master.py` (`alimiter` post-gain) |
| **Audio Format** | Single stereo track, `48000 Hz AAC` | `workflow/audio_master.py` |
| **A/V Sync** | Stream start offset `< 15.0 ms` | `workflow/verify_render.py` |
| **Profanity Masking** | Light asterisk formatting in captions (`fu*k`, `sh*t`, etc.) | `workflow/media_utils.py` / `hinglish_captions.py` |
| **Auto EN / Hinglish**| `--spoken-language auto` (English vs. 5-layer Hinglish / Oriserve CT2) + `.srt` | `workflow/core/hinglish_captions.py` |
| **Canonical Entry** | `workflow/run_mode.py` (`stream_clip`, `npc_chaos`, `faceless_guide`, `comparison_split`) | `workflow/run_mode.py` |

---

## 2. Creator Roster (`profiles/creators.json`)

Supports Indian and International creator profiles with regional metadata, spoken language defaults, and channel targets:

- **Indian Creators (`region: "in"`, `spoken_language: "hi"`)**:
  - `CarryisLive` (`@CarryisLive`)
  - `Shreeman Legend Live` (`@ShreemanLegendLive`)
  - `Live Insaan` (`@LiveInsaan`)
  - `MortaL` (`@MortaLyt`)
  - *Subtitle Rule*: Romanized Hinglish (Devanagari automatically converted to clean Latin alphabet).
  - *Hook Box Rule*: Omitted by default (`--hook-mode off`), keeping split seam completely clear unless `--hook-text` is explicitly specified.

- **International Creators (`region: "intl"`, `spoken_language: "en"`)**:
  - `Jynxzi` (`@jynxzi`)
  - `Kai Cenat Live` (`@KaiCenatLive`)
  - `IShowSpeed` (`@IShowSpeed`)
  - *Subtitle Rule*: Clean English captions starting immediately at `0:00:00.00`.
  - *Hook Box Rule*: 3-second (`0.0s – 3.0s`) white rounded POV hook card rendered below split seam (`y = 805`).

---

## 3. Decoupled Visual Styles & Layout Rules

### `viral_split_topcam.json` (Primary 40/60 Split-Screen Style)
- **Top 40% Facecam (`1080 × 768`, `y = 0..768`)**:
  - Auto-detected facecam region via Haar Cascade + FFmpeg frame extraction.
  - Headroom-safe framing upscaled with `flags=lanczos` + `unsharp=5:5:0.8:3:3:0.3` + subtle contrast boost.
- **Bottom 60% Gameplay (`1080 × 1152`, `y = 768..1920`)**:
  - Horizontal crop shifted **away from webcam side** (left webcam -> gameplay cropped from right edge `gx = 908..1920`; right webcam -> gameplay cropped from left edge `gx = 0..1012`), ensuring zero original webcam corner bleed.
- **Divider**: Zero neon divider bar (clean seamless borderless split seam).
- **Subtitles**: Elevated to **`y = 675`** above seam. Active word yellow `#FFE600` pop with spring scale animation. Guaranteed start from `0:00:00.00`.

---

## 4. Canonical & Legacy Workflows

### Canonical Production Dispatcher (`workflow/run_mode.py`)
```bash
# Draft-first stream clip (CPU/GPU auto-detected, spoken language auto EN/Hinglish):
python workflow/run_mode.py --mode stream_clip -i "<url_or_path>" --prepare-only --count 3

# Full Remotion 4 render + -14.0 LUFS mastering + QC review sheet:
python workflow/run_mode.py --mode stream_clip -i "output/candidates/source.mp4" --preset split_50_50 --render --review-sheet
```

### Browser Studio Server (`workflow/studio_server.py`)
Starts FastAPI (`http://127.0.0.1:8787`) serving the React Canvas 2D editor, Live Radar, GPU-serialized Job Queue, and Multi-Platform Publish Portal:
```bash
python workflow/studio_server.py
```

### Legacy Standalone FFmpeg CLI & Discovery Helpers
Query completed streams and recent VODs uploaded in the last 48–72 hours across the creator roster:
```bash
# Discover recent VODs across all creators:
python -m workflow.find_streams --mode vods --hours-window 72

# Discover recent VODs for a specific creator:
python -m workflow.find_streams --mode vods --creator CarryisLive
```
Outputs candidate metadata (video ID, game classification, upload date, heatmap spikes) to `output/candidates/vods.json`.

#### Legacy Anti-Blur FFmpeg CLI (`workflow/viral_short_pipeline.py`)
Note: `workflow/viral_short_pipeline.py` uses `--hook-mode auto|off|force`; `workflow/run_mode.py` is the canonical Remotion + Studio entrypoint.
```bash
# Legacy FFmpeg Indian Creator Render:
python -m workflow.viral_short_pipeline \
  --input "output/candidates/carry_candidate.mp4" \
  --output "output/shorts/carry_gta_short.mp4" \
  --creator "CarryisLive" \
  --region in \
  --spoken-language hi \
  --game "GTA 5" \
  --hook-mode off
```

#### Automated QC Verification Gate
```bash
python -m workflow.verify_render --input "output/shorts/short.mp4"
```
Verifies technical compliance checks (dimensions, FPS `>= 24`, LUFS, A/V sync offset) and extracts QC frames into `output/qc/`.

#### Legacy Zernio Multi-Day Batch Scheduler (`workflow/zernio_publish.py`)
```bash
# Multi-Day Batch Schedule Preview (Dry-Run):
python -m workflow.zernio_publish --batch-dir "output/shorts" --per-day 1 --slots "21:30"

# Multi-Day Batch Schedule Execution (Upload & Schedule Approved Clips):
python -m workflow.zernio_publish --batch-dir "output/shorts" --per-day 1 --slots "21:30" --publish
```
- Schedules 1 post per day at specified IST slot (`21:30` Asia/Kolkata).
- Enforces `"approved": true` safety gate: skips any unapproved clips.

---

## 8. 2-Minute Horizontal Reaction Editor (`workflow/longform_builder.py`)

For multi-peak horizontal compilations (16:9, `1920x1080` @ 60fps, 1:55–2:20 duration):
- Extracts top 4–5 heatmap / energy peak reaction moments spaced across broadcast.
- Prepends a 2.0s cold-open teaser with a whoosh transition into Clip #1.
- Relaxed `faster-whisper` transcription (`vad_filter=False`) ensuring zero dropped screams.
- Horizontal ASS kinetic subtitles at `y ≈ 890` with `#FFD400` active word highlighting and profanity masking.
- Background music mixed at `-25 dB` with FFmpeg `sidechaincompress` ducking and `-14 LUFS` EBU R128 mastering.
- Subtle Vice-City warm neon light-leak overlay (`assets/overlays/vice_city_light_overlay_1080p.png`), soft vignette, and 1.05x punch-in zooms.
- Exports 3 thumbnail candidate stills (`output/longform/jynxzi_thumb_1.jpg`..`3.jpg`) and companion SEO metadata.

```bash
python -m workflow.longform_builder --output "output/longform/jynxzi_gta6_2min.mp4"
```
