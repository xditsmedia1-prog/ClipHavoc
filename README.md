# Viral Shorts Engine — Autonomous Broadcast Clipping & 9:16 Remotion Pipeline

An autonomous end-to-end Python + Remotion engine for discovering viral moments from gaming livestreams and broadcasts, transforming them into broadcast-grade 9:16 vertical shorts (`1080×1920 @ 60fps`) with AI director selection, speech-gap dead-air cutting, peak-synced audio mastering, modular kinetic subtitle presets, platform safe-zone compliance, and an interactive **ClipHavoc Studio Web UI** with a **Transcript-Aware AI Edit Agent**.

---

## ⚡ ClipHavoc Studio Web UI (One-Click Launch)

Launch the interactive local Studio frontend and FastAPI backend with a single command:

```powershell
.\start_studio.ps1
```

- **Studio Web App:** `http://127.0.0.1:5173` (Vite + React + Tailwind + `@remotion/player`)
- **Studio API Server:** `http://127.0.0.1:8787` (FastAPI + Uvicorn)

### Studio Features
- **Live 60fps Remotion Player:** Pixel-identical in-browser preview matching headless MP4 renders.
- **Transcript-Aware AI Edit Agent:** Multi-action natural language editor powered by Gemini (`gemini-3.5-flash-lite` primary $\rightarrow$ `gemini-3.6-flash` $\rightarrow$ smart heuristic fallback) with instant **Undo AI Edit** and action chips.
- **Visual Hook Card:** Top/overlay punchy box with auto-generated viral transcript copy, customizable background colors (`White #FFFFFF`, `Dark #09090B`, `Amber #FFE600`, `Cyan #00F0FF`), text colors, and duration.
- **Full-Bleed Blurred Pillarbox:** Edge-to-edge motion blur backdrop with **ZERO black bars**, layered behind centered 16:9 gameplay with drop shadow.
- **Free 2D Canvas Manipulation:** Direct drag-and-drop repositioning for Captions and Hook Card with magnetic center snapping ($X=540, Y=960$), live top-left coordinate readouts, and zero blocking sticker pills.
- **Smart Switch (Cam ↔ Game):** Dynamic automated cuts between 100% vertical facecam reactions and 100% vertical gameplay with $\ge 1.4\text{s}$ shot hold pacing.
- **Multi-Track Timeline:** Color-coded `LAYOUT`, `CAPTIONS`, and `SFX` tracks with default `2.5x` zoom, word inline editor, and `S` hotkey layout slicing.

---

## Architecture & Directory Overview

```
c:\gta clip\
├── start_studio.ps1                      # One-click launcher for FastAPI + Vite dev server
│
├── studio/                               # Local Studio Web Application
│   ├── src/
│   │   ├── App.tsx                       # Master workspace layout, state & shortcut handlers
│   │   ├── api.ts                        # Typed REST & SSE streaming client
│   │   ├── types.ts                      # Studio domain models, schemas, and QA metrics
│   │   └── components/
│   │       ├── TopCommandBar.tsx         # Project selector, safe-zone toggle, export & review modal
│   │       ├── CenterStage.tsx           # Remotion Player, 2D drag overlay & transport bar
│   │       ├── LeftDock.tsx              # Preset vault, framing presets & Style Tune controls
│   │       ├── RightDock.tsx             # AI Edit Agent, autonomous stepper & Audio QA rack
│   │       ├── BottomTimeline.tsx        # Multi-track timeline (Layout, Words, SFX) with zoom
│   │       ├── ReviewSheetModal.tsx      # 5-panel safe-zone contact sheet lightbox modal
│   │       └── NewClipModal.tsx          # Clip ingestion & analyze modal
│   ├── package.json                      # React 18, Vite, Lucide, Framer Motion, @remotion/player
│   └── vite.config.ts                    # Proxy setup forwarding /api to http://127.0.0.1:8787
│
├── presets/                              # Reusable style & brand kit presets
│   ├── reach_zero_logo.json              # 50/50 split, edge-to-edge facecam, #FFE600 active pop (baseline)
│   ├── viral_pop.json                    # 1–2 word punch burst with spring scale dynamics
│   ├── glow_pill.json                    # Glassmorphic rounded pill with ±1 context word dimming
│   ├── minimal_bar.json                  # Clean dark pill bar with colored left accent border
│   └── clean_authority.json              # Agency-style lower-chest subtitle bar
│
├── workflow/                             # Pipeline orchestration engine
│   ├── studio_server.py                  # FastAPI server (projects, undo/redo, auto-switch, SSE jobs)
│   ├── viral_short_pipeline.py           # Master CLI orchestrator (--input, --restyle, --stills, --preset)
│   ├── remotion_bridge.py                # Manifest builder, FFmpeg pre-filtering, and Remotion CLI bridge
│   ├── style_registry.py                 # Preset loading, override validation, and AI prompt restyling
│   ├── layout_ranges.py                  # Dynamic layout ranges sidecar & aspect-ratio fit guards
│   ├── dead_air_cutter.py                # Speech-gap dead-air cutter with 4ms micro-fades & loud-pause protection
│   ├── sfx_scanner.py                    # SHA-256 cached SFX acoustic catalog & transient snap detection
│   └── gemini_director.py                # Gemini AI director for transcript scoring & cold-open hook selection
│
├── remotion/                             # Remotion 4.0 React rendering composition
│   ├── src/
│   │   ├── Root.tsx                      # Composition registry (ClipHavocShort & ReviewSheet)
│   │   ├── ClipHavocShort.tsx            # Main 9:16 vertical composition (dual-pane, full-bleed blur, cam/game)
│   │   ├── ReviewSheet.tsx               # 5-panel contact sheet composition with dashed safe-zone overlays
│   │   ├── theme.ts                      # Universal SAFE margins (288px top, 672px bottom, 192px right rail)
│   │   ├── fonts.ts                      # Singleton font loader with delayRender/continueRender safety
│   │   ├── types.ts                      # Zod manifest schemas (Word, LayoutRange, HookCard, Backdrop, etc.)
│   │   └── styles/captions/              # Modular caption plugins (zero CSS @keyframes / transitions)
│   │       ├── ReachDefault.tsx          # Exact baseline yellow-pop kinetic captions
│   │       ├── ViralPop.tsx              # Single/dual-word punch burst
│   │       ├── GlowPill.tsx              # Modern HUD glassmorphic pill
│   │       ├── MinimalBar.tsx            # Understated corporate pill
│   │       └── CleanAuthority.tsx        # Lower-third agency layout
│   └── public/
│       ├── fonts/                        # Bundled Montserrat weights for offline Chromium rendering
│       └── sfx/                          # Transient-scanned royalty-free audio cues
│
├── profiles/
│   └── creators.json                     # Roster of creator webcam/gameplay coordinates & safe-zone offsets
│
└── assets/
    ├── sfx/                              # Acoustic SFX library (whoosh, impacts, risers, comedy)
    └── bgm/                              # Royalty-free background grooves (trending_groove.wav)
```

---

## Core Engine Capabilities

### 1. Audio Mastering & Loud-Pause Protection
- **4ms Micro-Fades:** Jump-cuts inside `dead_air_cutter.py` apply symmetrical 4ms cosine fades (`afade`) to eliminate audio pops and clicks.
- **Loud-Pause Protection:** Speech gaps $>2.2\text{s}$ are checked in $0.1\text{s}$ RMS windows against the clip's median speech RMS. Loud reactions, laughter, screams, and explosions ($\ge 0.75$ of speech level) are protected from cutting alongside OpenCV visual motion checks ($\ge 15.5$).
- **Acoustic SFX Catalog & Peak-Snapping:** `sfx_scanner.py` caches transient peaks and dynamic ranges across `assets/sfx/`. SFX triggers are snapped to exact audio peaks or cold-open cuts ($2.1\text{s}$).
- **ITU-R BS.1770 Loudness Compliance:** Every render is mastered to $-14.0 \pm 0.5\text{ LUFS}$ integrated loudness, true peak $\le -2.0\text{ dBTP}$, and dynamic range $LRA \ge 7.0\text{ LU}$.

### 2. Remotion Video Engine with ANGLE Swangle Compositing
- Rendered via Chromium headless using `--gl=swangle` and `--concurrency=4` on Windows to eliminate GPU dirty-rectangle artifacts, stroke ghosting, and ANGLE tile caching bugs.
- **Pre-Upscale & CAS Sharpening:** FFmpeg pre-crops and sharpens the top facecam (`scale=1080:960:flags=lanczos, cas=0.65, unsharp`) and gameplay (`cas=0.45, eq=contrast=1.10`) at `-crf 14` before handing frames to Remotion for artifact-free scaling.
- **Pure Frame-Driven Math:** Zero CSS `transition` or `@keyframes`—all scale bounces, opacities, and offsets are computed using Remotion's `interpolate()`, `spring()`, and `useCurrentFrame()`.

### 3. Modular Style & Layout Registry
- **6 Built-in Presets:**
  - `reach_zero_logo`: Baseline esports look with 50/50 edge-to-edge facecam, neon white seam, `#FFE600` active word pop, and heavy stroke.
  - `viral_pop`: High-retention 1–2 word punch bursts with spring physics.
  - `glow_pill`: Sleek glassmorphic rounded pill behind the active word with context word dimming and ambient glow.
  - `minimal_bar`: Subtle dark backdrop bar with colored vertical accent bar.
  - `clean_authority`: Lower-chest agency subtitles with letter tracking.
  - `gaming_hype`: Dynamic high-energy split with intense scream scaling.
- **Parameter Validation & Whitelisting:** `validate_overrides()` clamps font sizes ($48 \le \text{size} \le 130$), validates hex color codes, and safely drops unrecognized parameters without failing.

### 4. Fast Restyle Mode (`--restyle`)
- Every pipeline execution emits a persistent `<output_stem>.manifest.json` containing the transcription, cuts, SFX timings, and layout ranges.
- Running `--restyle <manifest.json> --preset <preset>` skips the entire YouTube download, Whisper transcription, and dead-air cutting stages, re-rendering with new fonts, colors, and layouts in seconds.

### 5. Safe-Zone Contact Review Sheets (`--stills`)
- Passing `--stills` renders a 5-panel contact sheet (`<output_stem>_sheet.jpg`) showing key moments (`HOOK`, `EARLY SETUP`, `MID-CLIP CONFLICT`, `CLIMAX REACTION`, `OUTRO / LATE`).
- Overlays universal platform UI exclusion zones:
  - **Cyan Box ($792 \times 960$):** Primary safe content zone.
  - **Red Top Zone ($288\text{px}$):** Header search and platform icons.
  - **Red Bottom Zone ($672\text{px}$):** Captions, username, description, sound titles.
  - **Yellow Right Rail ($192\text{px}$):** Like, comment, share, bookmark, and sound-disc buttons.

---

## Quickstart & CLI Usage

### Prerequisites
- Python 3.10+
- Node.js 18+ and npm
- FFmpeg installed and available in system `PATH`
- NVIDIA GPU with NVENC (recommended; CPU x264 fallback included)

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Install Remotion dependencies
cd remotion
npm install
cd ..

# 3. Install Studio dependencies
cd studio
npm install
cd ..
```

---

### Running the Studio Web App

Start both the FastAPI backend and Vite frontend with one command:

```powershell
.\start_studio.ps1
```

Or run them individually:

```bash
# Terminal 1: Backend
python workflow/studio_server.py

# Terminal 2: Frontend
cd studio
npm run dev
```

---

### Running the CLI Master Pipeline

#### 1. Generate a Viral Short from a Stream or Video
```bash
python workflow/viral_short_pipeline.py -i "https://youtu.be/..." --campaign lacy --preset reach_zero_logo -o output/shorts/lacy_short.mp4
```

#### 2. Generate Safe-Zone Review Sheet Preview Only (<10s)
```bash
python workflow/viral_short_pipeline.py -i "input_video.mp4" --preset glow_pill --stills -o output/shorts/preview.mp4
```

#### 3. Restyle an Existing Short in Seconds (No Whisper Re-run)
```bash
python workflow/viral_short_pipeline.py --restyle "output/shorts/lacy_short.manifest.json" --preset viral_pop -o output/shorts/lacy_viral_pop.mp4
```

#### 4. Restyle with Safe-Zone Contact Sheet
```bash
python workflow/viral_short_pipeline.py --restyle "output/shorts/lacy_short.manifest.json" --preset minimal_bar --stills -o output/shorts/lacy_minimal.mp4
```

#### 5. Change Layout (50/50 Split, 42/58 Split, Smart Switch, Full Cam, Full Game, Blurred Pillarbox)
```bash
python workflow/viral_short_pipeline.py --restyle "output/shorts/lacy_short.manifest.json" --layout split_42_58 --preset clean_authority -o output/shorts/lacy_42_58.mp4
```

---

## Technical Specifications

| Parameter | Specification | Notes |
| :--- | :--- | :--- |
| **Resolution** | `1080 × 1920` (9:16 vertical) | Fixed coordinate space |
| **Framerate** | `60.0 fps` | Smooth subtitle springs and motion |
| **Compositing** | Remotion 4.0 (`--gl=swangle`) | Software ANGLE compositing; zero dirty-rect bugs |
| **Studio UI** | Vite + React 18 + Tailwind + Lucide | Decoupled 60fps playhead, zero background re-renders |
| **AI Edit Agent** | Gemini 3.5 Flash Lite / 3.6 Flash | Transcript-aware multi-action JSON schema |
| **Audio Loudness** | `-14.0 LUFS` ($\pm 0.5\text{ LUFS}$) | ITU-R BS.1770-4 / EBU R128 compliance |
| **Audio True Peak** | $\le -2.0\text{ dBTP}$ | Headroom against platform AAC transcode distortion |
| **Jump-Cut Fades**| `4ms` cosine micro-fades | Completely pop- and click-free audio splices |
| **Safe Width** | `CENTER_W = 696px` | Symmetrically avoids the 192px right action rail |
| **Safe Content** | `792 × 1200px` | Centered safe bounding box |
