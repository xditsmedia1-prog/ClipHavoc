# Original Creator Prompts & Viral Clipping Workflow Specifications

This document contains historical creator prompts, workflow instructions, and technical specifications from the original development of the autonomous viral shorts clipping engine in ClipHavoc.

---

## 1. Initial Project Directive — Gaming Live Stream Clipping

### Prompt
> *"Make viral vertical shorts from long-form gaming broadcasts and live streams. Look for high-energy moments, reactions, funny dialogue, and chaotic events."*

### Key Requirements
- Target Aspect Ratio: `9:16` Vertical (`1080 × 1920`).
- Target Framerate: `60 fps` (smooth gaming motion).
- Duration: `30 – 35` seconds (optimized for TikTok, YouTube Shorts, and Instagram Reels completion rates).
- Master Loudness: `-14.0 LUFS ± 1.0 LUFS` with `-1.0 dBTP` maximum true peak (EBU R128 mobile broadcast standard).

---

## 2. Creator Stream 1 — IShowSpeed (Speed Ongoing GTA Stream)

### User Request
> *"https://www.youtube.com/live/qSyo5d-dVzA?si=mi32HMof-fDAyhRT*
> *this is speed on goin stream and txt hook should be prominent and use relavent sound fx not ai slop and trending bgm if it suits the sound should not overlap and after verifing add these in the current workflow and skill*
> *make 5 shorts of this live stream and use zoom ins and out"*

### Implementation Rules Formulated
1. **Prominent Text Hook**:
   - Must appear within the first 0.08–0.1s and stay active for 2.5–3.0s.
   - High-contrast rounded badge with neon cyan border (`#00FFFF`) and amber text (`#FFE600`).
   - Accompanied by a crisp cinematic noise sweep `whoosh.wav` at `t = 0.10s`.
2. **Audio Hierarchy & Ducking**:
   - Level 1: Streamer voice and dialogue (`0 dB`).
   - Level 2: Discrete Sound FX (`-10 dB to -12 dB`) triggered on punchlines, booms, and chimes.
   - Level 3: Trending BGM groove ducked to `-24 dB to -26 dB` (`vol = 0.05`) so it never overlaps or masks speech.
3. **50/50 Streamer Split Layout**:
   - Speed's facecam is located in the **bottom-left** of the stream frame.
   - Top Panel (`1080 × 960`): Center gameplay cropped to `9:8` (`[0:720, 280:1090]`).
   - Bottom Panel (`1080 × 960`): Facecam cropped to `9:8` (`[300:455, 15:190]`).
   - Neon glowing line at `y = 960`.
4. **Dynamic Reaction Zooms**:
   - Sine ease-in / ease-out (`1.15×`) applied to the facecam during screaming, laughing, and crash moments.
5. **Kinetic Word-Synced Subtitles**:
   - Synchronized word-by-word with active words highlighted in yellow (`#FFE600`) positioned right above the divider line (`y = 890`).

---

## 3. Creator Stream 2 — Tomo GTA VI (Clipping Nation Bounty Campaign)

### User Request
> *"https://www.youtube.com/live/ktjcN5jasro?si=K7CeynDCRPMBFcke*
> *make 5 of it*
> *based on these requirement can you make changes"*

### Clipping Nation Bounty Rules & Guide (Tomo, 1M Subscribers)
- **Campaign Goal**: Get new viewers to discover Tomo and subscribe to his YouTube channel (`@Tomovids`).
- **Payout**: `$2 / 1K views` (Min views: 2,000; Max payout per video: $150).
- **Mandatory CTA Requirement**: Every single clip must mention Tomo and explicitly tell viewers where to watch more (*"SUBSCRIBE TO TOMO ON YOUTUBE"*).
- **Persistent Channel Tag**: Mention Tomo's YouTube channel (`@Tomovids`) on screen or in caption.
- **Aspect Ratio & Platforms**: TikTok, Instagram Reels, and YouTube Shorts (`1080 × 1920`).
- **Readability Without Sound**: Captions must be 100% readable with sound muted.
- **Creator Tone**: Positive, entertaining light; no engagement bait, no misleading context, no AI slop.
- **Required Hashtags**: `#tomovids #gta6 #tomo #gtavi #gta #gaming #funnymoments`.

---

## 4. The 50/50 Split Adaptation for Tomo

### User Request
> *"as you can see tomo face in bottom right we need the way you made for speed 50/50 split"*

### Technical Adaptation
- Tomo's facecam is in the **bottom-right** corner (`x > 920`, `y > 400`) rather than the bottom-left.
- **Gameplay Crop (Top 1080x960)**:
  - Source frame is 1280x720.
  - Avoid right-hand facecam and chat overlays by cropping `[5:715, 110:908]` (798×710, exact 9:8 ratio).
  - Centers the main character and gameplay with zero UI clutter.
- **Facecam Crop (Bottom 1080x960)**:
  - Crop `[405:715, 924:1272]` (348×310, exact 9:8 ratio).
  - Perfectly frames Tomo's head, headphones, microphone, and facial expressions.
- **Ending Campaign CTA Card**:
  - Appears in final 3.5s (`y = 1720`) with official YouTube play badge, yellow text *"SUBSCRIBE TO TOMO ON YOUTUBE"*, cyan subtext *"Watch Full Streams on @Tomovids"*, and audio chime `bell_ding.wav`.
