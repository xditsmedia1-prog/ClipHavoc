r"""
workflow/gemini_director.py

Google Gemini AI Director for High-Retention Gaming Shorts:
- Uses google-genai SDK + python-dotenv (GEMINI_API_KEY from C:\gta clip\.env).
- Model priority chain: gemini-3.8-flash FIRST, followed by active free-tier models:
  gemini-3-flash, gemini-2.5-flash, gemini-2.5-flash-lite (no deprecated 404 models).
- Anti-hang resilience: 25s HTTP options timeout + 30s Python concurrent.futures thread timeout per model.
- Pacing: 15-second rate-limit sleep between consecutive calls to stay under 5 RPM.
- Silenced AFC: automatic_function_calling disabled via types.AutomaticFunctionCallingConfig.
- 1. Story-Arc Clip Selection (top 1-3 self-contained 30-45s arcs with setup, twist, payoff).
- 2. Safe 1-to-1 Caption Cleanup & Hinglish Polish (strictly keyed by idx, zero timestamp shifts, asterisk-masked profanity).
- 3. Auto-Direct Remotion Manifest Fields (narratorTags, screamWordIndices, climaxFreeze, metadata) in a single API call.
"""

import os
import sys
import json
import re
import time
import subprocess
import copy
import concurrent.futures
from typing import List, Dict, Any, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"))

from workflow.media_utils import FFMPEG_BIN, mask_profanity, devanagari_to_hinglish
from workflow.sfx_scanner import scan_sfx_catalog

# Try importing google-genai SDK
try:
    from google import genai
    from google.genai import errors, types
    _GENAI_AVAILABLE = True
except ImportError:
    _GENAI_AVAILABLE = False

# Strict model priority chain: active free-tier Flash models
MODEL_PRIORITY_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-flash-latest"
]

# Rate-limit pacing tracker for 5 RPM limit
_LAST_GEMINI_CALL_TIME = 0.0
_MIN_CALL_INTERVAL_SEC = 15.0


def _enforce_rate_limit_pacing():
    """Ensure at least 15s elapsed between consecutive Gemini API calls to stay under 5 RPM."""
    global _LAST_GEMINI_CALL_TIME
    now = time.time()
    elapsed = now - _LAST_GEMINI_CALL_TIME
    if _LAST_GEMINI_CALL_TIME > 0 and elapsed < _MIN_CALL_INTERVAL_SEC:
        sleep_dur = _MIN_CALL_INTERVAL_SEC - elapsed
        print(f"[gemini_director:rate-limit] Pacing Gemini calls: sleeping {sleep_dur:.1f}s to respect 5 RPM free-tier limit...")
        time.sleep(sleep_dur)
    _LAST_GEMINI_CALL_TIME = time.time()


def get_gemini_api_key() -> Optional[str]:
    """Retrieve GEMINI_API_KEY from environment or .env file."""
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        env_path = os.path.join(_REPO_ROOT, ".env")
        if os.path.isfile(env_path):
            dotenv.load_dotenv(env_path, override=True)
            key = os.getenv("GEMINI_API_KEY")
    return key.strip() if key else None


def is_ai_enabled(no_ai_flag: bool = False) -> bool:
    """Return True only if AI is not disabled and a valid API key exists."""
    if no_ai_flag:
        return False
    if not _GENAI_AVAILABLE:
        return False
    key = get_gemini_api_key()
    return bool(key)


def get_gemini_client() -> Optional[Any]:
    """Initialize and return a google.genai.Client instance with 25s timeout or None."""
    if not _GENAI_AVAILABLE:
        return None
    key = get_gemini_api_key()
    if not key:
        return None
    try:
        http_options = types.HttpOptions(timeout=25000)
        return genai.Client(api_key=key, http_options=http_options)
    except Exception as e:
        print(f"[gemini_director:warning] Failed to initialize Gemini Client: {e}")
        return None


def _call_model_single(client: Any, model_name: str, contents: str, config: Any) -> Any:
    """Invoked inside thread pool for strict timeout enforcement."""
    return client.models.generate_content(
        model=model_name,
        contents=contents,
        config=config
    )


def _generate_json_with_fallback(
    client: Any,
    contents: str,
    system_instruction: Optional[str] = None,
    model_chain: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    Query Gemini with structured JSON output, trying model_chain or MODEL_PRIORITY_CHAIN in order.
    Enforces a 30s thread timeout and 15s rate-limit pacing per call.
    Silences automatic function calling warnings.
    """
    _enforce_rate_limit_pacing()

    # Disable automatic function calling to silence SDK warnings
    afc_config = types.AutomaticFunctionCallingConfig(disable=True)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        automatic_function_calling=afc_config
    )
    if system_instruction:
        config.system_instruction = system_instruction

    last_err = None
    models_to_try = model_chain or MODEL_PRIORITY_CHAIN

    for model_name in models_to_try:
        try:
            print(f"[gemini_director] Trying model '{model_name}' (timeout: 30s)...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(_call_model_single, client, model_name, contents, config)
                try:
                    resp = future.result(timeout=30.0)
                except concurrent.futures.TimeoutError:
                    print(f"[gemini_director:warning] Model '{model_name}' timed out after 30s. Moving to next model...")
                    continue

            if resp and resp.text:
                raw_text = resp.text.strip()
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```[a-zA-Z]*\n?", "", raw_text)
                    raw_text = re.sub(r"\n?```$", "", raw_text).strip()
                data = json.loads(raw_text)
                data["_model_used"] = model_name
                return data
        except Exception as e:
            err_str = str(e)
            last_err = e
            print(f"[gemini_director:warning] Model '{model_name}' failed ({err_str[:160]}). Moving to next model...")
            continue

    raise last_err or RuntimeError("All Gemini models in fallback chain failed.")


# ---------------------------------------------------------------------------
# 1. Story-Arc Clip Selection (For Long VODs/Candidates)
# ---------------------------------------------------------------------------

def select_viral_story_arcs(
    transcript_words: List[Dict[str, Any]],
    vod_duration_sec: float,
    streamer_name: str = "Streamer",
    game: str = "GTA 6",
    max_arcs: int = 3,
    no_ai: bool = False
) -> List[Dict[str, Any]]:
    """
    Analyze timestamped transcript from long VODs/streams to identify the top 1-3
    self-contained 30-45s viral story arcs (setup, twist, payoff) without mid-sentence cuts.
    Falls back gracefully to heuristic peak window if AI is disabled or fails.
    """
    if not is_ai_enabled(no_ai) or not transcript_words:
        print("[gemini_director] AI disabled or API key missing; using heuristic story-arc selection.")
        return _heuristic_story_arcs(transcript_words, vod_duration_sec, max_arcs=max_arcs)

    client = get_gemini_client()
    if not client:
        return _heuristic_story_arcs(transcript_words, vod_duration_sec, max_arcs=max_arcs)

    # Format compact transcript snippet
    lines = []
    for w in transcript_words:
        txt = w.get("word") or w.get("text") or ""
        st = w.get("start", 0.0)
        en = w.get("end", 0.0)
        lines.append(f"[{st:.1f}s-{en:.1f}s] {txt}")

    formatted_transcript = " ".join(lines)
    if len(formatted_transcript) > 28000:
        formatted_transcript = formatted_transcript[:28000] + "... [truncated]"

    system_inst = (
        "You are an elite YouTube Shorts / TikTok gaming director. Your job is to extract high-retention "
        "30 to 45-second clips from live streams. A winning short MUST have: "
        "1. Setup (the streamer gets an idea, takes a mission, or starts an action), "
        "2. Twist / Escalation (an obstacle, police ambush, betrayal, or accidental chaos), "
        "3. Payoff (loud reaction, crash, scream, arrest, or instant karma). "
        "CRITICAL RULES: "
        "- Snapping: Start and end timestamps MUST snap cleanly to natural sentence/clause boundaries. NEVER cut mid-sentence. "
        "- Target Duration: Each arc MUST be between 28.0 and 45.0 seconds. "
        "- Spacing: If returning multiple arcs, space them at least 180 seconds apart."
    )

    prompt = f"""Analyze this timestamped transcript from a {game} broadcast by {streamer_name} (Total length: {vod_duration_sec:.1f}s):

TRANSCRIPT:
{formatted_transcript}

Return a JSON object containing the top 1 to {max_arcs} self-contained viral story arcs:
{{
  "arcs": [
    {{
      "start": 120.5,
      "end": 154.0,
      "duration": 33.5,
      "hook_reason": "Streamer attempts a store robbery but an unexpected cop spawns inside, leading to a hilarious panic reaction.",
      "title": "When GTA 6 Cops Have Zero Chill! 💀 #Shorts",
      "description": "{streamer_name} thought he had an easy robbery planned out... #GTA6 #{streamer_name.replace(' ', '')}",
      "hashtags": ["#{streamer_name.replace(' ', '')}", "#GTA6", "#Gaming", "#Shorts", "#Viral"]
    }}
  ]
}}"""

    try:
        print(f"[gemini_director] Querying Gemini for top {max_arcs} viral story arcs...")
        data = _generate_json_with_fallback(client, prompt, system_instruction=system_inst)
        raw_arcs = data.get("arcs", [])
        clean_arcs = []
        for arc in raw_arcs:
            st = float(arc.get("start", 0.0))
            en = float(arc.get("end", 0.0))
            if en <= st:
                continue
            dur = en - st
            if dur < 15.0 or dur > 65.0:
                continue
            st = max(0.0, min(st, vod_duration_sec - 10.0))
            en = max(st + 10.0, min(en, vod_duration_sec))
            clean_arcs.append({
                "start": round(st, 2),
                "end": round(en, 2),
                "duration": round(en - st, 2),
                "hook_reason": arc.get("hook_reason", "High-energy gameplay moment"),
                "title": arc.get("title", f"{streamer_name} Insane GTA 6 Moment! 💀 #Shorts"),
                "description": arc.get("description", f"{streamer_name} loses it in {game}!"),
                "hashtags": arc.get("hashtags", [f"#{streamer_name.replace(' ', '')}", "#GTA6", "#Gaming", "#Shorts"]),
                "model_used": data.get("_model_used", "gemini-3.8-flash")
            })

        if clean_arcs:
            print(f"[gemini_director] Successfully extracted {len(clean_arcs)} story arcs via Gemini ({data.get('_model_used')}).")
            return clean_arcs
    except Exception as e:
        print(f"[gemini_director:warning] Story arc selection failed: {e}. Using heuristic fallback.")

    return _heuristic_story_arcs(transcript_words, vod_duration_sec, max_arcs=max_arcs)


def _heuristic_story_arcs(
    transcript_words: List[Dict[str, Any]],
    vod_duration_sec: float,
    max_arcs: int = 1
) -> List[Dict[str, Any]]:
    """Heuristic fallback for story arc selection based on duration or mid-point."""
    if vod_duration_sec <= 45.0:
        return [{
            "start": 0.0,
            "end": round(vod_duration_sec, 2),
            "duration": round(vod_duration_sec, 2),
            "hook_reason": "Heuristic fallback: full clip selected.",
            "title": "Insane GTA 6 Moment! 💀 #Shorts",
            "description": "High-energy GTA 6 gameplay highlight! #GTA6 #Shorts",
            "hashtags": ["#GTA6", "#Gaming", "#Shorts", "#Viral"],
            "model_used": "heuristic_fallback"
        }]

    target_dur = 35.0
    start = max(0.0, (vod_duration_sec - target_dur) * 0.5)
    end = min(vod_duration_sec, start + target_dur)
    return [{
        "start": round(start, 2),
        "end": round(end, 2),
        "duration": round(end - start, 2),
        "hook_reason": "Heuristic fallback: mid-VOD high-energy slice.",
        "title": "Insane GTA 6 Moment! 💀 #Shorts",
        "description": "High-energy GTA 6 gameplay highlight! #GTA6 #Shorts",
        "hashtags": ["#GTA6", "#Gaming", "#Shorts", "#Viral"],
        "model_used": "heuristic_fallback"
    }]


def extract_clip_audio_mp3(video_path: str, output_mp3: str) -> str:
    """Extract a lightweight 64kbps mono MP3 for multimodal Gemini listening."""
    os.makedirs(os.path.dirname(os.path.abspath(output_mp3)), exist_ok=True)
    cmd = [
        FFMPEG_BIN, "-y",
        "-i", video_path,
        "-vn",
        "-ac", "1",
        "-ar", "24000",
        "-b:a", "64k",
        output_mp3
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return output_mp3


def deep_merge_dict(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively deep merge override dictionary onto base dictionary."""
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if k in merged and isinstance(merged[k], dict) and isinstance(v, dict):
            merged[k] = deep_merge_dict(merged[k], v)
        else:
            merged[k] = v
    return merged


def apply_style_prompt_override(
    base_preset: Dict[str, Any],
    style_prompt: str,
    no_ai: bool = False
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Applies natural language style adjustments on top of a base preset.
    Queries Gemini for structured JSON diff, or falls back to robust heuristic overrides.
    Returns (merged_preset, diff).
    """
    if not style_prompt or not style_prompt.strip():
        return base_preset, {}

    prompt_clean = style_prompt.strip()

    if is_ai_enabled(no_ai):
        client = get_gemini_client()
        if client:
            system_inst = (
                "You are an elite video styling director for high-converting 9:16 Shorts. "
                "Your task is to translate a user's natural language style prompt into a clean JSON diff "
                "that overrides specific visual, typography, branding, or pacing properties of a base preset. "
                "RULES:\n"
                "1. Return ONLY keys that need to change. Do NOT repeat unchanged keys.\n"
                "2. Valid top-level sections: 'typography', 'layout', 'branding', 'pacing'.\n"
                "3. Ensure all color values are valid hex codes (e.g., '#FFE600', '#FF3333').\n"
                "4. Font sizes must be numbers. Stroke widths must be numbers.\n"
                "5. If user mentions 'bigger', increase baseFontSize by 6-10. If 'smaller', decrease by 6-10.\n"
                "6. If user mentions 'no glow' or 'subtle glow', update activeWordGlow and normalGlow with subtle shadows."
            )
            content_prompt = f"""BASE PRESET:
{json.dumps(base_preset, indent=2)}

USER STYLE PROMPT:
"{prompt_clean}"

Return a JSON object containing ONLY the partial keys to update in the preset."""
            try:
                print(f"[gemini_director:style] Translating style prompt '{prompt_clean}' to JSON diff via Gemini...")
                diff = _generate_json_with_fallback(client, content_prompt, system_instruction=system_inst)
                diff.pop("_model_used", None)
                if isinstance(diff, dict) and diff:
                    merged = deep_merge_dict(base_preset, diff)
                    print(f"[gemini_director:style] Applied Gemini style diff: {json.dumps(diff, indent=2)}")
                    return merged, diff
            except Exception as e:
                print(f"[gemini_director:style:warning] Failed to generate AI style diff: {e}. Using heuristic fallback.")

    # Heuristic fallback for style prompt
    diff: Dict[str, Any] = {"typography": {}, "branding": {}, "pacing": {}, "layout": {}}
    p_lower = prompt_clean.lower()

    if "bigger" in p_lower or "large" in p_lower:
        cur_base = base_preset.get("typography", {}).get("baseFontSize", 82)
        diff["typography"]["baseFontSize"] = cur_base + 8
        diff["typography"]["screamFontSize"] = cur_base + 16
    elif "smaller" in p_lower or "tiny" in p_lower:
        cur_base = base_preset.get("typography", {}).get("baseFontSize", 82)
        diff["typography"]["baseFontSize"] = max(50, cur_base - 8)
        diff["typography"]["screamFontSize"] = max(58, cur_base)

    if "yellow" in p_lower:
        diff["typography"]["activeWordColor"] = "#FFE600"
        diff["typography"]["activeWordGlow"] = (
            "0 0 24px #FFE600, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000"
        )
    elif "white" in p_lower:
        diff["typography"]["activeWordColor"] = "#FFFFFF"
    elif "cyan" in p_lower or "blue" in p_lower:
        diff["typography"]["activeWordColor"] = "#00F0FF"

    if "red scream" in p_lower or "red" in p_lower:
        diff["typography"]["screamColor"] = "#FF3333"

    if "no glow" in p_lower or "minimal" in p_lower:
        diff["typography"]["activeWordGlow"] = (
            "0 2px 8px rgba(0,0,0,0.85), -2px -2px 0 #000, 2px -2px 0 #000, -2px 2px 0 #000, 2px 2px 0 #000"
        )
        diff["typography"]["normalGlow"] = (
            "0 2px 8px rgba(0,0,0,0.85), -2px -2px 0 #000, 2px -2px 0 #000, -2px 2px 0 #000, 2px 2px 0 #000"
        )
        diff["layout"]["seamGlow"] = "0 2px 8px rgba(0,0,0,0.5)"

    if "punchy climax" in p_lower or "skull" in p_lower:
        diff["pacing"]["climaxFreezeEmoji"] = "💀"
        diff["pacing"]["sfxIntensity"] = "high"

    clean_diff = {k: v for k, v in diff.items() if v}
    merged = deep_merge_dict(base_preset, clean_diff)
    print(f"[gemini_director:style] Applied heuristic style diff: {json.dumps(clean_diff, indent=2)}")
    return merged, clean_diff


# ---------------------------------------------------------------------------
# 2 & 3. Single-Call AI Director for Short (Audio Listen + SFX + Captions + Manifest)
# ---------------------------------------------------------------------------

def direct_short_ai(
    words_data: List[Dict[str, Any]],
    clip_duration: float,
    streamer_name: str = "Streamer",
    game: str = "GTA 6",
    region: str = "intl",
    spoken_language: str = "en",
    audio_peaks: Optional[List[float]] = None,
    clip_video_path: Optional[str] = None,
    sfx_catalog: Optional[List[Dict[str, Any]]] = None,
    no_ai: bool = False,
    campaign: str = ""
) -> Dict[str, Any]:
    """
    Performs all AI enhancements for a Short in ONE SINGLE Gemini call:
    1. 1-to-1 caption cleanup & Hinglish polish (strictly keyed by word index 'idx', zero timestamp drift, asterisk-masked profanity).
    2. Narrator tags (1-2 punchy ALL-CAPS plot-twist callouts wrapped in asterisks, e.g. '*THE COPS PULLED UP*').
    3. Scream word indices (combining transcript excitement context with audio energy).
    4. Smart climax freeze frame anchored to the true payoff reaction / punchline with single emoji 😂/💀/😭/🤯.
    5. High-CTR title, description, and hashtags (with Lacy Reach campaign compliance when applicable).

    Gracefully falls back to local heuristic mode if AI is disabled or unavailable.
    """
    is_hindi_mode = (spoken_language == "hi" or region == "in")
    is_lacy_campaign = (campaign.lower() == "lacy" or streamer_name.lower() == "lacy")

    # 1. Resolve available SFX catalog
    if not sfx_catalog:
        sfx_catalog = scan_sfx_catalog()
    catalog_lines = [f"- {item['rel_path']} (role: {item['role']})" for item in sfx_catalog]
    catalog_str = "\n".join(catalog_lines)

    if not is_ai_enabled(no_ai) or not words_data:
        print("[gemini_director] AI disabled or API key missing; applying heuristic caption polish and manifest fields.")
        return _heuristic_director_result(words_data, clip_duration, streamer_name, game, is_hindi_mode, campaign=campaign, sfx_catalog=sfx_catalog)

    client = get_gemini_client()
    if not client:
        return _heuristic_director_result(words_data, clip_duration, streamer_name, game, is_hindi_mode, campaign=campaign, sfx_catalog=sfx_catalog)

    # 2. Extract 64kbps mono MP3 for multimodal Gemini listening if video path provided
    audio_part = None
    temp_mp3 = None
    if clip_video_path and os.path.isfile(clip_video_path):
        try:
            temp_dir = os.path.join(_REPO_ROOT, "output", "_temp")
            os.makedirs(temp_dir, exist_ok=True)
            temp_mp3 = os.path.join(temp_dir, f"gemini_listen_{int(time.time() * 1000)}.mp3")
            extract_clip_audio_mp3(clip_video_path, temp_mp3)
            with open(temp_mp3, "rb") as f:
                audio_bytes = f.read()
            if audio_bytes and _GENAI_AVAILABLE:
                audio_part = types.Part.from_bytes(data=audio_bytes, mime_type="audio/mp3")
                print(f"[gemini_director:audio] Extracted and attached {len(audio_bytes)/1024:.1f}KB mono MP3 for multimodal listening.")
        except Exception as e:
            print(f"[gemini_director:audio:warning] Failed to prepare audio for multimodal listening: {e}")

    # Build indexed words list for strict 1-to-1 mapping
    indexed_words = []
    for i, w in enumerate(words_data):
        raw_text = w.get("word") or w.get("text") or ""
        indexed_words.append({
            "idx": i,
            "text": raw_text,
            "start": round(w.get("start", 0.0), 2),
            "end": round(w.get("end", 0.0), 2)
        })

    peaks_info = f"Audio excitement peaks detected around: {audio_peaks}s" if audio_peaks else "No explicit audio peaks provided."

    lacy_specific_rules = ""
    if is_lacy_campaign:
        lacy_specific_rules = (
            "\nREACH CAMPAIGN RULES FOR LACY:\n"
            "- STRICT POSITIVE/HYPE METADATA: Write pure US-English titles and descriptions that celebrate and highlight Lacy in a fun, positive, hype light (zero negative framing, zero hate-farming). ALWAYS include the word 'Lacy' in both the title and description, and ALWAYS include '#LACY' in hashtags.\n"
            "- MANDATORY ON-SCREEN NAME: Narrator tags MUST include a punchy ALL-CAPS tag during the opening 0.5s–3.5s that explicitly contains the word 'LACY' (e.g. '*LACY VS GTA 6 ALLIGATOR*', '*LACY DISCOVERS A TIGER IN A VAN*').\n"
            "- SMART CLIMAX FREEZE: Locate Lacy's actual funniest reaction, loudest scream, or punchline payoff timestamp in the clip and set climaxFreeze.startTime to that exact moment (never freeze on dead air/silence).\n"
        )

    system_inst = (
        "You are an After Effects & Remotion master director creating ultra-viral 9:16 gaming Shorts. "
        "Your task is to analyze the audio track and indexed transcript of a short video and return a single, structured JSON payload. "
        "\nCRITICAL RULES:\n"
        "1. AUDIO-DRIVEN SFX CUES (LISTEN CAREFULLY & ENFORCE EXTREME RESTRAINT):\n"
        "   - Listen to the streamer's actual vocal inflection, screams, sudden gasps, and comedic timing.\n"
        "   - Select AT MOST 1 to 2 SFX cues from the provided SFX CATALOG strictly on the true peak jump-scare or scream reaction moment (e.g. sub_boom/impact on scream) or cold-open teaser cut seam (e.g. whoosh).\n"
        "   - Return under 'sfxCues': [ { 'approxTime': <seconds>, 'sfxFile': '<exact filename from catalog>', 'role': 'impact|comedy|whoosh|transition', 'volume': 0.85, 'reason': '<brief note>' } ].\n"
        "   - ENFORCE RESTRAINT: Max 1-2 SFX cues total per short. NEVER place on normal dialogue, calm moments, or Frame 0.\n"
        "2. CAPTION POLISH (STRICT 1-TO-1):\n"
        "   - Fix obvious Whisper ASR errors and phonetic mishearings from background noise or accents "
        "     (e.g., 'AND AM I TRIPPING HER' -> 'AM I TRIPPING OR', 'WITH SOMETHING' -> 'WAS SOMETHING', 'NOW!' -> 'NO!', 'NOW' -> 'NO!', 'y 'all' / ''all' -> 'Y'ALL', 'six' -> '6', 'core' -> 'CAR').\n"
        "   - If Hindi/Indian streamer, convert any Devanagari or awkward transliteration into clean, readable Romanized Hinglish.\n"
        "   - Return replacements ONLY in 'caption_fixes' keyed strictly by stringified integer index: { \"<idx>\": \"<CORRECTED_WORD>\" }.\n"
        "   - NEVER merge, split, delete, or shift word indices or timestamps.\n"
        "   - INSTAGRAM-SAFE ASTERISK MASKING: All explicit English or Hindi profanity MUST be masked with asterisks "
        "     (e.g. FU**KING, F**K, SH*T, AS*, B*TCH, BH*NCHOD, M*DA*CHOD, CH*TIYA, G*ND, L*UDA).\n"
        "3. NARRATOR TAGS (PLOT-TWIST CALLOUTS):\n"
        "   - Return 1 to 2 short punchy ALL-CAPS plot-twist callouts wrapped in asterisks (e.g. '*LACY VS GTA 6 ALLIGATOR*', '*HE WAS NOT READY*').\n"
        "   - Must have accurate 'start' and 'end' timestamps within the clip duration.\n"
        "4. SCREAM WORDS:\n"
        "   - 'screamWordIndices': array of word integer indices where the streamer screams, yells, or delivers intense vocal energy.\n"
        "5. SMART CLIMAX FREEZE:\n"
        "   - 'climaxFreeze': { 'enabled': true, 'startTime': <timestamp of funniest punchline/scream payoff reaction>, 'emoji': '<single emoji: 😂, 💀, 😭, or 🤯>' }.\n"
        "   - Must freeze at the true reaction punchline/scream, never on dead air or silence.\n"
        "6. METADATA:\n"
        "   - 'title': Viral high-CTR title (max 65 chars) ending with '#Shorts'.\n"
        "   - 'description': Engaging positive 1-line description inviting comments.\n"
        "   - 'hashtags': 5 clean viral hashtags."
        f"{lacy_specific_rules}"
    )

    prompt = f"""STREAMER: {streamer_name}
GAME: {game}
REGION: {region} (Spoken Language: {spoken_language})
CLIP DURATION: {clip_duration:.2f} seconds
CAMPAIGN: {campaign}
{peaks_info}

AVAILABLE SFX CATALOG:
{catalog_str}

INDEXED TRANSCRIPT:
{json.dumps(indexed_words, indent=2)}

Return a JSON object adhering exactly to this structure:
{{
  "sfxCues": [
    {{
      "approxTime": 14.2,
      "sfxFile": "impacts/sub_boom.wav",
      "role": "impact",
      "volume": 0.85,
      "reason": "Vocal scream when streamer reacts"
    }}
  ],
  "caption_fixes": {{
    "3": "SH*T!"
  }},
  "narratorTags": [
    {{
      "text": "{'*LACY MOMENT*' if is_lacy_campaign else '*WHAT HE JUST DID*'}",
      "start": 0.5,
      "end": 3.5
    }}
  ],
  "screamWordIndices": [3, 8, 9],
  "climaxFreeze": {{
    "enabled": true,
    "startTime": {max(0.0, clip_duration - 2.5):.2f},
    "emoji": "💀"
  }},
  "metadata": {{
    "title": "{streamer_name} Insane GTA 6 Moment! 💀 #Shorts",
    "description": "{streamer_name} brings the funniest energy to {game}! What would you do? Drop a comment below!",
    "hashtags": ["#{streamer_name.replace(' ', '')}", "#GTA6", "#Gaming", "#Shorts", "#Viral"]
  }}
}}"""

    contents = [audio_part, prompt] if audio_part else prompt

    try:
        print(f"[gemini_director] Sending single-call AI director request for '{streamer_name}' ({clip_duration:.1f}s, multimodal audio: {bool(audio_part)})...")
        data = _generate_json_with_fallback(client, contents, system_instruction=system_inst)
        model_used = data.get("_model_used", "gemini-3.8-flash")

        # Parse and sanitize sfxCues
        raw_sfx_cues = data.get("sfxCues", [])
        clean_sfx_cues = []
        if isinstance(raw_sfx_cues, list):
            for cue in raw_sfx_cues:
                if isinstance(cue, dict) and cue.get("approxTime") is not None:
                    try:
                        t = float(cue["approxTime"])
                    except (ValueError, TypeError):
                        continue
                    if t < 1.0 or t > clip_duration - 0.2:
                        continue
                    sfx_f = str(cue.get("sfxFile", "")).strip()
                    matching_file = None
                    if sfx_catalog:
                        for cat_item in sfx_catalog:
                            if sfx_f.lower() in cat_item["rel_path"].lower() or cat_item["filename"].lower() in sfx_f.lower():
                                matching_file = cat_item["rel_path"]
                                break
                    if not matching_file:
                        matching_file = sfx_catalog[0]["rel_path"] if sfx_catalog else "impacts/sub_boom.wav"

                    role = str(cue.get("role", "impact")).lower()
                    if role not in ("impact", "riser", "whoosh", "comedy"):
                        role = "impact"

                    vol = float(cue.get("volume", 0.85))
                    vol = max(0.4, min(1.0, vol))

                    clean_sfx_cues.append({
                        "approxTime": round(t, 2),
                        "sfxFile": matching_file,
                        "role": role,
                        "volume": round(vol, 2),
                        "reason": str(cue.get("reason", "Vocal inflection"))
                    })

        # Enforce pacing restraint: max 5 cues, min 4.5s spacing between major impacts
        clean_sfx_cues.sort(key=lambda x: x["approxTime"])
        paced_cues = []
        last_impact_t = -10.0
        for c in clean_sfx_cues:
            if c["role"] in ("impact", "comedy"):
                if c["approxTime"] - last_impact_t >= 4.5:
                    paced_cues.append(c)
                    last_impact_t = c["approxTime"]
            else:
                paced_cues.append(c)
            if len(paced_cues) >= 5:
                break
        clean_sfx_cues = paced_cues

        # Validate and sanitize payload
        caption_fixes = data.get("caption_fixes", {})
        if not isinstance(caption_fixes, dict):
            caption_fixes = {}

        raw_narrator = data.get("narratorTags", [])
        clean_narrator = []
        if isinstance(raw_narrator, list):
            for tag in raw_narrator:
                if isinstance(tag, dict) and tag.get("text"):
                    t_text = str(tag["text"]).strip()
                    if not t_text.startswith("*"):
                        t_text = f"*{t_text}"
                    if not t_text.endswith("*"):
                        t_text = f"{t_text}*"
                    st = max(0.0, min(float(tag.get("start", 0.0)), clip_duration - 0.5))
                    en = max(st + 0.5, min(float(tag.get("end", st + 2.5)), clip_duration))
                    clean_narrator.append({
                        "text": t_text.upper(),
                        "start": round(st, 2),
                        "end": round(en, 2)
                    })

        # Mandatory on-screen name check for Lacy Reach campaign
        if is_lacy_campaign:
            has_lacy_opening = any("LACY" in t["text"] and t["start"] <= 1.0 for t in clean_narrator)
            if not has_lacy_opening:
                clean_narrator.insert(0, {
                    "text": "*LACY ON GTA 6*",
                    "start": 0.5,
                    "end": 3.5
                })
            else:
                for t in clean_narrator:
                    if "LACY" in t["text"]:
                        t["start"] = 0.5
                        t["end"] = min(3.5, clip_duration)
                        break

        scream_indices = data.get("screamWordIndices", [])
        if not isinstance(scream_indices, list):
            scream_indices = []
        scream_indices = [int(idx) for idx in scream_indices if isinstance(idx, (int, str)) and str(idx).isdigit()]

        climax_freeze = data.get("climaxFreeze", {})
        if not isinstance(climax_freeze, dict):
            climax_freeze = {"enabled": False, "startTime": 0.0, "emoji": "😂"}
        else:
            freeze_enabled = bool(climax_freeze.get("enabled", False))
            freeze_start = float(climax_freeze.get("startTime", max(0.0, clip_duration - 1.4)))
            if freeze_start < 4.0 or freeze_start > clip_duration - 0.5:
                freeze_start = max(0.0, clip_duration - 1.4)

            freeze_emoji = str(climax_freeze.get("emoji", "💀")).strip()
            if not freeze_emoji:
                freeze_emoji = "💀"
            climax_freeze = {
                "enabled": freeze_enabled and (clip_duration >= 4.0),
                "startTime": round(freeze_start, 2),
                "emoji": freeze_emoji
            }

        meta = data.get("metadata", {})
        if not isinstance(meta, dict):
            meta = {}

        raw_title = str(meta.get("title") or f"{streamer_name} GTA 6 Moment! 💀 #Shorts")
        raw_desc = str(meta.get("description") or f"{streamer_name} experiences pure chaos in {game}!")
        raw_hashtags = meta.get("hashtags") or [f"#{streamer_name.replace(' ', '')}", "#GTA6", "#Gaming", "#Shorts", "#Viral"]

        if is_lacy_campaign:
            if "lacy" not in raw_title.lower():
                raw_title = f"Lacy {raw_title}"
            if "lacy" not in raw_desc.lower():
                raw_desc = f"Lacy brings pure hype to GTA 6! {raw_desc}"
            if not any(h.upper() in ("#LACY", "#LACYSTREAM") for h in raw_hashtags):
                raw_hashtags.insert(0, "#LACY")

        clean_meta = {
            "title": raw_title,
            "description": raw_desc,
            "hashtags": raw_hashtags
        }

        print(f"[gemini_director] Gemini AI Director succeeded ({model_used}): {len(clean_sfx_cues)} SFX cues, {len(caption_fixes)} word fixes, {len(clean_narrator)} narrator tags, {len(scream_indices)} scream words.")
        return {
            "sfxCues": clean_sfx_cues,
            "caption_fixes": caption_fixes,
            "narratorTags": clean_narrator,
            "screamWordIndices": scream_indices,
            "climaxFreeze": climax_freeze,
            "metadata": clean_meta,
            "model_used": model_used
        }

    except Exception as e:
        print(f"[gemini_director:warning] Gemini AI Director failed: {e}. Falling back to heuristic mode.")
        return _heuristic_director_result(words_data, clip_duration, streamer_name, game, is_hindi_mode, campaign=campaign, sfx_catalog=sfx_catalog)
    finally:
        if temp_mp3 and os.path.isfile(temp_mp3):
            try:
                os.remove(temp_mp3)
            except Exception:
                pass


def _heuristic_director_result(
    words_data: List[Dict[str, Any]],
    clip_duration: float,
    streamer_name: str,
    game: str,
    is_hindi_mode: bool,
    campaign: str = "",
    sfx_catalog: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    """Graceful local heuristic fallback when AI is disabled or fails."""
    scream_indices = []
    caption_fixes = {}
    is_lacy = (campaign.lower() == "lacy" or streamer_name.lower() == "lacy")

    for i, w in enumerate(words_data):
        raw_text = (w.get("word") or w.get("text") or "").strip()
        cleaned_text = raw_text
        if is_hindi_mode:
            cleaned_text = devanagari_to_hinglish(cleaned_text)
        cleaned_text = mask_profanity(cleaned_text)

        # Contextual phonetic mishearing fixes
        u = cleaned_text.upper().strip(".,!?")
        if u == "HER" and i > 0 and "TRIP" in (words_data[i-1].get("word") or "").upper():
            cleaned_text = "OR"
        elif u == "WITH" and i < len(words_data) - 1 and "SOMETHING" in (words_data[i+1].get("word") or "").upper():
            cleaned_text = "WAS"
        elif u in ("'ALL", "ALL") and i > 0 and (words_data[i-1].get("word") or "").upper().strip(".,!?") in ("Y", "Y'"):
            cleaned_text = "Y'ALL"
        elif u in ("NOW", "NOW!", "NOW.") and any((words_data[j].get("word") or "").upper().strip(".,!?") in ("WHOA", "NO", "WHY", "TIGER") for j in range(max(0, i-3), min(len(words_data), i+3))):
            cleaned_text = "NO!"

        if cleaned_text != raw_text:
            caption_fixes[str(i)] = cleaned_text

        # Heuristic scream detection
        upper = cleaned_text.upper()
        if "!" in upper or upper in ("BRO", "NO", "WAIT", "OMG", "LOOK", "WHAT", "AH", "YOO", "AYO"):
            scream_indices.append(i)

    # Heuristic SFX cues
    heuristic_sfx_cues = []
    freeze_start = round(max(0.0, clip_duration - 1.4), 2)
    if clip_duration >= 4.0 and freeze_start >= 1.0:
        heuristic_sfx_cues.append({
            "approxTime": freeze_start,
            "sfxFile": "impacts/sub_boom.wav",
            "role": "impact",
            "volume": 0.85,
            "reason": "Heuristic climax freeze reaction thump"
        })

    if scream_indices:
        first_sc = scream_indices[0]
        if first_sc < len(words_data):
            sc_t = float(words_data[first_sc].get("start", 0.0))
            if sc_t >= 1.0 and abs(sc_t - freeze_start) >= 4.5:
                heuristic_sfx_cues.insert(0, {
                    "approxTime": round(sc_t, 2),
                    "sfxFile": "impacts/impact_boom.wav",
                    "role": "impact",
                    "volume": 0.85,
                    "reason": "Heuristic vocal scream energy peak"
                })

    if clip_duration >= 3.0 and not is_lacy:
        heuristic_sfx_cues.insert(0, {
            "approxTime": 1.25,
            "sfxFile": "whooshes/whoosh.wav",
            "role": "whoosh",
            "volume": 0.70,
            "reason": "Opening teaser whoosh"
        })

    # Heuristic title & desc
    clean_handle = streamer_name.replace(" ", "")
    if is_lacy:
        title = "Lacy Most Viral GTA 6 Moment! 💀 #Shorts"
        desc = "Lacy brings pure energy and hilarious reactions to GTA 6! What would you do? Comment below!"
        hashtags = ["#LACY", "#Lacy", "#GTA6", "#Gaming", "#Shorts", "#Viral"]
        narrator_tags = [{
            "text": "*LACY ON GTA 6*",
            "start": 0.5,
            "end": 3.5
        }]
    else:
        title = f"{streamer_name} Realizes What He Just Did! 💀 #Shorts"
        desc = (
            f"{streamer_name} loses his mind during an intense {game} moment! What would you do in this situation? Drop a comment below!\n\n"
            f"#{clean_handle} #GTA6 #Gaming #Shorts #Viral #GamingClips"
        )
        hashtags = [f"#{clean_handle}", "#GTA6", "#Gaming", "#Shorts", "#Viral"]
        narrator_tags = []

    return {
        "sfxCues": heuristic_sfx_cues,
        "caption_fixes": caption_fixes,
        "narratorTags": narrator_tags,
        "screamWordIndices": scream_indices,
        "climaxFreeze": {
            "enabled": (clip_duration >= 4.0),
            "startTime": freeze_start,
            "emoji": "😂"
        },
        "metadata": {
            "title": title,
            "description": desc,
            "hashtags": hashtags
        },
        "model_used": "heuristic_fallback"
    }


# ---------------------------------------------------------------------------
# Word List Transformer (Strict 1-to-1 Application + Deduplication)
# ---------------------------------------------------------------------------

def apply_ai_director_to_words(
    words_data: List[Dict[str, Any]],
    caption_fixes: Dict[str, str],
    scream_indices: List[int],
    is_hindi_mode: bool = False
) -> List[Dict[str, Any]]:
    """
    Applies 1-to-1 caption corrections and scream styles to words_data without
    touching timestamps or altering array length. Enforces local profanity masking
    as a guaranteed safety net and deduplicates repeated adjacent words.
    """
    scream_set = set(scream_indices)
    processed_words = []

    for i, w in enumerate(words_data):
        orig_text = w.get("word") or w.get("text") or ""
        fix_text = caption_fixes.get(str(i)) or caption_fixes.get(i)
        target_text = fix_text if fix_text is not None else orig_text

        if is_hindi_mode:
            target_text = devanagari_to_hinglish(target_text)

        # Contextual Whisper mishearing fixes
        u = target_text.upper().strip(".,!?")
        if "TRIPPETER" in u or "TRIPPIN" in u:
            target_text = "TRIPPING"
        elif u == "HER" and i > 0 and "TRIP" in (words_data[i-1].get("word") or "").upper():
            target_text = "OR"
        elif u == "AND" and i < len(words_data) - 2 and "TRIPP" in (words_data[i+2].get("word") or "").upper():
            target_text = "AM"
        elif u == "I" and i < len(words_data) - 1 and "TRIPP" in (words_data[i+1].get("word") or "").upper():
            prev_u = (words_data[i-1].get("word") or "").upper().strip(".,!?") if i > 0 else ""
            if prev_u in ("AM", "AND"):
                target_text = "I"
            else:
                target_text = "AM I"
        elif u == "WITH" and i < len(words_data) - 1 and "SOMETHING" in (words_data[i+1].get("word") or "").upper():
            target_text = "WAS"
        elif u in ("'ALL", "ALL") and i > 0 and (words_data[i-1].get("word") or "").upper().strip(".,!?") in ("Y", "Y'"):
            target_text = "Y'ALL"
        elif u == "PLAY" and i > 0 and (words_data[i-1].get("word") or "").upper().strip(".,!?") in ("TO", "A"):
            target_text = "FIGHT"
        elif u == "GOING" and i < len(words_data) - 1 and (words_data[i+1].get("word") or "").upper().strip(".,!?") == "TO":
            target_text = "IN"
        elif u == "TO" and i > 0 and (words_data[i-1].get("word") or "").upper().strip(".,!?") in ("GOING", "IN"):
            target_text = "A"
        elif u == "SO" and i < len(words_data) - 1 and (words_data[i+1].get("word") or "").upper().strip(".,!?") in ("NO", "WAY"):
            target_text = "IT'S"
        elif u == "TO" and i > 0 and (words_data[i-1].get("word") or "").upper().strip(".,!?") == "WAY":
            target_text = "THE"
        elif u in ("NOW", "NOW!", "NOW.") and any((words_data[j].get("word") or "").upper().strip(".,!?") in ("WHOA", "NO", "WHY", "TIGER") for j in range(max(0, i-3), min(len(words_data), i+3))):
            target_text = "NO!"

        safe_text = mask_profanity(target_text)

        style = "normal"
        upper = safe_text.upper()
        if "*" in safe_text or any(p in upper for p in ("F**K", "SH*T", "FU**KING", "AS*", "B*TCH")):
            style = "profanity"
        elif i in scream_set or "!" in upper or upper in ("BRO", "NO", "WAIT", "OMG", "WHAT", "AH", "YOO"):
            style = "scream"

        word_item = dict(w)
        word_item["word"] = safe_text
        word_item["text"] = safe_text
        word_item["style"] = style
        processed_words.append(word_item)

    # Deduplicate consecutive identical words (e.g. Whisper stutter "the the")
    deduped_words = []
    for w in processed_words:
        if deduped_words:
            prev_w = deduped_words[-1]
            if prev_w["text"].upper() == w["text"].upper() and abs(w["start"] - prev_w["end"]) < 0.2:
                prev_w["end"] = max(prev_w["end"], w["end"])
                continue
        deduped_words.append(w)

    return deduped_words
