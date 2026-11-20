# GTA Clip Studio — Architecture & Roadmap

## Overview
GTA Clip Studio is an autonomous AI-powered video editing system designed to ingest long-form gaming broadcasts, detect viral moments, and automatically produce high-converting vertical (9:16) YouTube Shorts and TikToks.

---

## 1. System Architecture

```
+------------------------------------------------------------------------+
|                            INPUT STAGE                                 |
|  - Local Video Files (MP4, MOV, MKV, WebM)                             |
|  - YouTube Live Broadcasts (HLS DVR manifest extraction via yt-dlp)    |
+-----------------------------------v------------------------------------+
|                         SIGNAL ANALYSIS                                |
|  - Audio RMS & Loudness Peak Scanning                                  |
|  - Scene Change & Energy Detection                                     |
|  - Whisper Word-Level Speech Transcription & Alignment                 |
+-----------------------------------v------------------------------------+
|                    VIRAL SHORT COMPOSITION ENGINE                      |
|  - Split 9:16 Canvas (1080 x 1920)                                     |
|    * Top Panel: Gameplay (Centered 9:8 aspect ratio)                   |
|    * Bottom Panel: Facecam (Proportional centered crop)                |
|  - Prominent Text Hook (Upper pill badge, glowing neon, first 2-3s)    |
|  - Dynamic Camera Zooms (Sine-eased 1.12x - 1.18x punch zoom)          |
|  - Subtitles (Impact uppercase, active word amber highlight)           |
|  - Neon Divider Accent                                                 |
+-----------------------------------v------------------------------------+
|                         AUDIO MIXING ENGINE                            |
|  - Level 1: Speech & Gameplay Track (0 dB)                             |
|  - Level 2: Discrete Sound FX (-10 dB to -12 dB, Whoosh, Boom, Bell)   |
|  - Level 3: Trending BGM Groove (-24 dB to -26 dB, ducked under voice) |
|  - EBU R128 Broadcast Normalization (-14.0 LUFS, -1 dBTP true peak)    |
+-----------------------------------v------------------------------------+
|                            OUTPUT STAGE                                |
|  - H.264 High Profile / AAC 192 kbps                                   |
|  - 1080x1920 @ 60 FPS, 30–40s Duration                                 |
|  - Export Directory: `output/`                                         |
+------------------------------------------------------------------------+
```

---

## 2. Implemented Features & Milestones

### Phase 1 & 2: Local & Stream Signal Analysis
- [x] Stream metadata and DVR buffer scanning.
- [x] Multiprocess segment extraction.
- [x] Speech transcription with Whisper base model.
- [x] Facecam and gameplay bounding box detection.

### Phase 3: Viral Short Creation & Audio Mixing
- [x] Prominent Text Hook: High-contrast pill container with neon outline and bright yellow typography.
- [x] Audio SFX palette: `whoosh.wav`, `impact_boom.wav`, `bell_ding.wav`, `pop.wav`, `riser.wav`.
- [x] Trending BGM ducking: Mixed at -24 to -26 dB to prevent audio overlap or dialogue masking.
- [x] Dynamic Zooms: Smooth sine-curve zoom-in and zoom-out transitions on high-intensity reactions.
- [x] Broadcast compliance: EBU R128 `-14.0 LUFS` loudness normalization.

### Extensible Skills & Workflows
- **Skill Definition**: `.agents/skills/viral-short-creation/SKILL.md`
- **Workflow Module**: `workflow/viral_short_pipeline.py`
