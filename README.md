# GTA Clip Studio — Autonomous Stream Clipping & Viral Short Workflow

This repository contains the complete standalone Python engine developed in `c:\gta clip` for autonomously discovering high-energy moments from gaming livestreams and producing broadcast-grade 9:16 vertical shorts (YouTube Shorts, TikTok, Instagram Reels) with 50/50 streamer split framing, dynamic reaction zoom, kinetic subtitles, and royalty-free audio mastering.

---

## File Catalog & Architecture

```
c:\gta clip\
│
├── 1. STREAM INGESTION & CAPTURE
│   ├── download_tomo_5clips.py        # Authenticated yt-dlp downloader for stream segments
│   ├── check_live_hls.py              # Live stream HLS manifest probe & parser
│   ├── inspect_stream.py              # FFprobe stream metadata & codec inspector
│   ├── inspect_stream4.py             # Stream format, resolution & audio track analyzer
│   ├── parse_m3u8.py                  # Live chunk playlist parser
│   ├── probe_timestamps.py            # Stream segment timestamp validator
│   └── probe_tomo_stream.py           # Multi-hour VOD timestamp seeker
│
├── 2. SIGNAL ANALYSIS & AI TRANSCRIPTION
│   ├── scan_stream_energy.py          # Audio RMS energy & loudness spike detector
│   ├── scan_candidates.py             # Heuristic viral candidate interval finder
│   ├── batch_transcribe_tomo.py       # OpenAI Whisper word-level timestamp synchronizer
│   ├── batch_transcribe_5clips.py     # Multi-clip batch transcription pipeline
│   ├── check_cand_transcripts.py      # Transcript candidate inspector
│   └── words_output_utf8.txt          # Exported word timing verification data
│
├── 3. 50/50 SPLIT VIDEO RENDERING
│   ├── render_tomo_split_50_50.py     # Production 50/50 compositor (bottom-right webcam)
│   ├── render_all_5_shorts.py         # Production 50/50 compositor (bottom-left webcam)
│   ├── render_tomo_campaign_shorts.py # Single-pane full vertical compositor
│   ├── generate_audio_assets.py       # Algorithmic SFX & BGM wave synthesizer
│   ├── test_tomo_split_layout.py      # Layout inspection test script
│   └── test_tomo_cta_frame.py         # Campaign CTA overlay visual test script
│
├── 4. VERIFICATION & QUALITY ASSURANCE
│   ├── verify_all_tomo.py             # EBU R128 (-14 LUFS) & 1080x1920 @ 60fps QA tester
│   ├── verify_all_shorts.py           # Batch shorts technical spec verifier
│   └── cleanup_old_materials.py       # Safe disk cleanup script
│
├── 5. SPECIFICATIONS & ASSETS
│   ├── ORIGINAL_CREATOR_PROMPTS_AND_SPECS.md # Complete prompt history and campaign briefs
│   ├── .agents/skills/viral-short-creation/SKILL.md # Standardized Agent Skill specification
│   ├── requirements.txt               # Python package dependencies
│   └── assets/                        # Royalty-free audio assets
│       ├── sfx/                       # whoosh.wav, bell_ding.wav, impact_boom.wav, pop.wav, riser.wav
│       └── bgm/                       # trending_groove.wav
```

---

## The 5-Step Pipeline Walkthrough

### Step 1: Detect Live Streams & Inspect Broadcasts
- **Files**: `check_live_hls.py`, `inspect_yt_page.py`, `inspect_stream.py`
- Uses `yt-dlp` and `ffmpeg` to probe live stream URLs, read HLS `.m3u8` manifests, and inspect stream parameters (resolution, fps, audio channels, live latency).

### Step 2: Capture Stream Segments
- **File**: `download_tomo_5clips.py`
- Downloads high-energy segments directly from live or archived YouTube streams using yt-dlp's `--download-sections` and `--js-runtimes node`:
  ```bash
  python -m yt_dlp --cookies cookies.txt --download-sections "*00:20:00-00:20:35" -f "bestvideo[height<=720]+bestaudio/best" -o "segment.mp4" {STREAM_URL}
  ```

### Step 3: Discover Moments & Transcribe Word Timestamps
- **Files**: `scan_stream_energy.py`, `batch_transcribe_tomo.py`
- Converts audio to mono 16kHz for lightweight processing.
- Measures audio loudness and energy variance spikes to isolate excitement and laughter peaks.
- Runs OpenAI Whisper (`base` or `small` model) with word timestamps enabled (`word_timestamps=True`).
- Output saved as structured JSON (`tomo_clip1_words.json`), where every word has `start`, `end`, and `word` text.

### Step 4: 50/50 Split Framing, Subtitles, Dynamic Zoom & Overlays
- **Files**: `render_tomo_split_50_50.py`, `render_all_5_shorts.py`
- **Canvas Resolution**: `1080 × 1920` (9:16 vertical) @ 60.0 fps.
- **Top Panel (`0:960`)**: Center gameplay cropped to `9:8` ratio (`1.125`). Removes chat and UI clutter.
- **Bottom Panel (`960:1920`)**: Streamer facecam cropped to `9:8` ratio (`1.125`).
  - *Bottom-Right Facecam (Tomo)*: Crop `[405:715, 924:1272]`.
  - *Bottom-Left Facecam (Speed)*: Crop `[300:455, 15:190]`.
- **Divider**: Electric cyan neon glowing line at `y = 960`.
- **Dynamic Zoom**: Eased sine bell curve (`1.12× – 1.18×`) applied to the facecam during emotional peaks.
- **Subtitles (`y = 890`)**: Word-by-word synced animated subtitles with active word highlighted in `#FFE600`.
- **Overlays**:
  - Top persistent watermark: `CREATOR | @Handle` (`y = 65`).
  - Top hook badge: In first 3s with cyan border and yellow text (`y = 155`) paired with `whoosh.wav`.
  - Ending CTA card: In final 3.5s with red YouTube play button, *"SUBSCRIBE TO [NAME] ON YOUTUBE"*, and `bell_ding.wav` chime.

### Step 5: Audio Mastering & Deliverable Output
- **Files**: `verify_all_tomo.py`, `output/`
- Streams dialogue, discrete SFX, and ducked background groove (`vol = 0.05`).
- Normalizes final audio through FFmpeg `loudnorm=I=-14:LRA=7:tp=-1` (EBU R128 compliance).
- Outputs production MP4s directly into `output/` directory.

---

## Instructions for Another AI / Developer

To execute this workflow on any computer or cloud server:

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Synthesize royalty-free sound effects & BGM
python generate_audio_assets.py

# 3. Transcribe speech with word-level timestamps
python batch_transcribe_tomo.py

# 4. Render 50/50 split vertical shorts
python render_tomo_split_50_50.py

# 5. Verify compliance (1080x1920, 60fps, -14 LUFS loudness)
python verify_all_tomo.py
```
