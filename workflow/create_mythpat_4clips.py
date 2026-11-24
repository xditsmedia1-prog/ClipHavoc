"""
Batch generator for 4 comedy reaction clips from Mythpat's GTA 6 / Vice City Live Stream.
Stream URL: https://www.youtube.com/live/LMbea5SozeM

4 Selected Comedy Moments & Diverse Layout Presets:
1. mythpat_reel1_police_chase: 2210.0s - 2245.0s (35s) -> split_50_50
   - Police chase panic & fence jumping ("Oye police dekh liya! Chalo bhago bhago bhago!")
2. mythpat_reel2_creepy_npc: 5140.0s - 5175.0s (35s) -> split_30_70
   - Creepy NPC panic ("Jason bhag yahan se! Is NPC se mujhe darr lag raha hai!")
3. mythpat_reel3_car_breakdown: 20025.0s - 20060.0s (35s) -> full_game
   - Car breakdown chaos ("Gadi ne taang de di! Bhag Jason bhag!")
4. mythpat_reel4_gadha_sneak: 3070.0s - 3105.0s (35s) -> blurred_pillarbox
   - Sneak mission fail & self-roast ("Main bhi gadha hoon, Jason bhi gadha hai!")

Constraints Enforced:
- preEffect: enabled=False, preset="none" (Zero B&W zoom freeze).
- Romanized Hinglish captions (Devanagari transliterated to clean uppercase Latin).
- No downloading 10-hour stream: downloads only ~35-second slices.
- Manifests written directly to output/shorts/ for Studio UI integration.
"""

import os
import sys
import json
import shutil

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import (
    download_youtube_video_slice,
    devanagari_to_hinglish,
    mask_profanity,
    probe_media
)
from workflow.core.fast_ingest import _parse_youtube_json3
from workflow.remotion_bridge import build_clip_manifest

YOUTUBE_URL = "https://www.youtube.com/watch?v=LMbea5SozeM"
SUBS_FILE = os.path.join(_REPO_ROOT, "output", "candidates", "subs_LMbea5SozeM.hi.json3")
SHORTS_DIR = os.path.join(_REPO_ROOT, "output", "shorts")
REMOTION_JOB_DIR = os.path.join(_REPO_ROOT, "remotion", "public", "job")

CLIPS_CONFIG = [
    {
        "id": "mythpat_reel1_police_chase",
        "title": "Police Aa Gayi! Bhag Jason Bhag!",
        "start": 2210.0,
        "end": 2245.0,
        "preset": "split_50_50",
        "hook_text": "POLICE AA GAYI! 🚨",
        "text_style": {"baseColor": "#FFFFFF", "highlightColor": "#FFD400", "effect": "normal"}
    },
    {
        "id": "mythpat_reel2_creepy_npc",
        "title": "Creepy NPC Panic",
        "start": 5140.0,
        "end": 5175.0,
        "preset": "split_30_70",
        "hook_text": "IS NPC SE DARR LAG RAHA HAI 💀",
        "text_style": {"baseColor": "#FFFFFF", "highlightColor": "#00F0FF", "effect": "shiny"}
    },
    {
        "id": "mythpat_reel3_car_breakdown",
        "title": "Gadi Ne Taang De Di!",
        "start": 20025.0,
        "end": 20060.0,
        "preset": "full_game",
        "hook_text": "GADI NE TAANG DE DI! 🚗💥",
        "text_style": {"baseColor": "#FFFFFF", "highlightColor": "#FF2A2A", "effect": "normal"}
    },
    {
        "id": "mythpat_reel4_gadha_sneak",
        "title": "Sneak Mission Fail - Main Gadha Hoon",
        "start": 3070.0,
        "end": 3105.0,
        "preset": "blurred_pillarbox",
        "hook_text": "MAIN GADHA HOON 😂",
        "text_style": {"baseColor": "#FFFFFF", "highlightColor": "#39FF14", "effect": "shiny"}
    }
]

def load_word_captions():
    print(f"[create_mythpat] Parsing full Hindi captions from {SUBS_FILE}...")
    all_words = _parse_youtube_json3(SUBS_FILE)
    if not all_words:
        raise RuntimeError("Failed to parse Hindi word captions from json3 file!")
    print(f"[create_mythpat] Successfully loaded {len(all_words)} word tokens.")
    return all_words

def process_clip(cfg, all_words):
    clip_id = cfg["id"]
    start_sec = cfg["start"]
    end_sec = cfg["end"]
    dur = end_sec - start_sec
    preset = cfg["preset"]
    hook_text = cfg["hook_text"]
    text_style = cfg["text_style"]

    print(f"\n=======================================================")
    print(f"Processing: {clip_id}")
    print(f"Timing: {start_sec}s - {end_sec}s ({dur}s) | Preset: {preset}")
    print(f"Hook: {hook_text}")
    print(f"=======================================================")

    # 1. Download Video Slice
    slice_out_path = os.path.join(SHORTS_DIR, f"{clip_id}_source.mp4")
    if os.path.isfile(slice_out_path) and os.path.getsize(slice_out_path) > 1024 * 100:
        print(f"[create_mythpat] Reusing existing video slice: {slice_out_path}")
    else:
        print(f"[create_mythpat] Slicing video from YouTube ({start_sec}s - {end_sec}s)...")
        download_youtube_video_slice(
            url=YOUTUBE_URL,
            start_sec=start_sec,
            end_sec=end_sec,
            output_path=slice_out_path,
        )

    # Copy to remotion/public/job for web player preview
    os.makedirs(REMOTION_JOB_DIR, exist_ok=True)
    remotion_video_dest = os.path.join(REMOTION_JOB_DIR, f"{clip_id}_source.mp4")
    shutil.copy2(slice_out_path, remotion_video_dest)
    print(f"[create_mythpat] Copied to remotion job dir: {remotion_video_dest}")

    # 2. Extract and slice captions for this window
    sliced_words = []
    for w in all_words:
        w_start = w["start"]
        w_end = w["end"]
        if start_sec <= w_start <= end_sec:
            raw_text = w.get("word", "")
            # Ensure Romanized Hinglish
            hinglish_word = devanagari_to_hinglish(raw_text)
            clean_word = mask_profanity(hinglish_word).upper()
            
            # Relative timestamps
            rel_start = max(0.0, round(w_start - start_sec, 3))
            rel_end = max(rel_start + 0.08, round(w_end - start_sec, 3))
            
            sliced_words.append({
                "word": clean_word,
                "text": clean_word,
                "start": rel_start,
                "end": rel_end,
                "style": "scream" if any(k in clean_word for k in ["BHAI", "BHAG", "POLICE", "MAR", "GADHA", "TAANG"]) else "normal"
            })

    print(f"[create_mythpat] Extracted {len(sliced_words)} words for this short.")
    if sliced_words:
        preview_text = " ".join(w["word"] for w in sliced_words[:12])
        print(f"    Preview: {preview_text}...")

    # 3. Build Manifest (Zero Pre-Effect, Explicit Preset)
    manifest_path = os.path.join(SHORTS_DIR, f"{clip_id}.manifest.json")
    
    pre_effect_dict = {
        "enabled": False,
        "preset": "none",
        "durationSec": 0.0,
        "sourceOffsetSec": 0.0,
        "zoomFrom": 1.0,
        "zoomTo": 1.0,
        "hookText": "",
        "sfx": ""
    }

    manifest = build_clip_manifest(
        source_clip_path=slice_out_path,
        raw_words=sliced_words,
        output_manifest_path=manifest_path,
        hook_text=hook_text,
        game_badge="GTA 6",
        watermark="CLIPHAVOC",
        streamer_name="Mythpat",
        region="in",
        layout_preset=preset,
        text_style=text_style,
        pre_effect=pre_effect_dict,
        mode="stream_clip"
    )

    # 4. Write Companion Metadata for Studio UI
    meta_path = os.path.join(SHORTS_DIR, f"{clip_id}_metadata.json")
    metadata = {
        "output_video": f"output/shorts/{clip_id}.mp4",
        "manifest_used": f"output/shorts/{clip_id}.manifest.json",
        "preset_used": preset,
        "title": cfg["title"],
        "streamer": "Mythpat",
        "timestamps": {"start": start_sec, "end": end_sec, "duration": dur},
        "hook_text": hook_text,
        "approved": True
    }
    with open(meta_path, "w", encoding="utf-8") as mf:
        json.dump(metadata, mf, indent=2)

    print(f"[create_mythpat] Done! Manifest: {manifest_path}")
    return manifest_path

def main():
    os.makedirs(SHORTS_DIR, exist_ok=True)
    all_words = load_word_captions()

    completed = []
    for cfg in CLIPS_CONFIG:
        mf = process_clip(cfg, all_words)
        completed.append(mf)

    print("\n=======================================================")
    print(f"Successfully generated all {len(completed)} Mythpat shorts!")
    for c in completed:
        print(f"  - {c}")
    print("=======================================================\n")

if __name__ == "__main__":
    main()
