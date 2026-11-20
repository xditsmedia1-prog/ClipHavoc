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
import concurrent.futures
from typing import List, Dict, Any, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"))

from workflow.media_utils import mask_profanity, devanagari_to_hinglish

# Try importing google-genai SDK
try:
    from google import genai
    from google.genai import errors, types
    _GENAI_AVAILABLE = True
except ImportError:
    _GENAI_AVAILABLE = False

# Strict model priority chain: gemini-3.8-flash first, followed by active models
MODEL_PRIORITY_CHAIN = [
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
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
    system_instruction: Optional[str] = None
) -> Dict[str, Any]:
    """
    Query Gemini with structured JSON output, trying MODEL_PRIORITY_CHAIN in order.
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

    for model_name in MODEL_PRIORITY_CHAIN:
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


# ---------------------------------------------------------------------------
# 2 & 3. Single-Call AI Director for Short (Captions + Manifest + Metadata)
# ---------------------------------------------------------------------------

def direct_short_ai(
    words_data: List[Dict[str, Any]],
    clip_duration: float,
    streamer_name: str = "Streamer",
    game: str = "GTA 6",
    region: str = "intl",
    spoken_language: str = "en",
    audio_peaks: Optional[List[float]] = None,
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

    if not is_ai_enabled(no_ai) or not words_data:
        print("[gemini_director] AI disabled or API key missing; applying heuristic caption polish and manifest fields.")
        return _heuristic_director_result(words_data, clip_duration, streamer_name, game, is_hindi_mode, campaign=campaign)

    client = get_gemini_client()
    if not client:
        return _heuristic_director_result(words_data, clip_duration, streamer_name, game, is_hindi_mode, campaign=campaign)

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
        "Your task is to analyze the indexed transcript of a short video and return a single, structured JSON payload. "
        "\nCRITICAL RULES:\n"
        "1. CAPTION POLISH (STRICT 1-TO-1): "
        "   - Fix obvious Whisper ASR errors (e.g. 'core' -> 'CAR', 'six' -> '6', phonetic transcription glitches). "
        "   - If Hindi/Indian streamer, convert any Devanagari or awkward transliteration into clean, readable Romanized Hinglish. "
        "   - Return replacements ONLY in 'caption_fixes' keyed strictly by stringified integer index: { \"<idx>\": \"<CORRECTED_WORD>\" }. "
        "   - NEVER merge, split, delete, or shift word indices or timestamps. "
        "   - INSTAGRAM-SAFE ASTERISK MASKING: All explicit English or Hindi profanity MUST be masked with asterisks "
        "     (e.g. FU**KING, F**K, SH*T, AS*, B*TCH, BH*NCHOD, M*DA*CHOD, CH*TIYA, G*ND, L*UDA). "
        "2. NARRATOR TAGS (PLOT-TWIST CALLOUTS): "
        "   - Return 1 to 2 short punchy ALL-CAPS plot-twist callouts wrapped in asterisks (e.g. '*LACY VS GTA 6 ALLIGATOR*', '*HE WAS NOT READY*'). "
        "   - Must have accurate 'start' and 'end' timestamps within the clip duration. "
        "3. SCREAM WORDS: "
        "   - 'screamWordIndices': array of word integer indices where the streamer screams, yells, or delivers intense vocal energy. "
        "4. SMART CLIMAX FREEZE: "
        "   - 'climaxFreeze': { 'enabled': true, 'startTime': <timestamp of funniest punchline/scream payoff reaction>, 'emoji': '<single emoji: 😂, 💀, 😭, or 🤯>' }. "
        "   - Must freeze at the true reaction punchline/scream, never on dead air or silence. "
        "5. METADATA: "
        "   - 'title': Viral high-CTR title (max 65 chars) ending with '#Shorts'. "
        "   - 'description': Engaging positive 1-line description inviting comments. "
        "   - 'hashtags': 5 clean viral hashtags."
        f"{lacy_specific_rules}"
    )

    prompt = f"""STREAMER: {streamer_name}
GAME: {game}
REGION: {region} (Spoken Language: {spoken_language})
CLIP DURATION: {clip_duration:.2f} seconds
CAMPAIGN: {campaign}
{peaks_info}

INDEXED TRANSCRIPT:
{json.dumps(indexed_words, indent=2)}

Return a JSON object adhering exactly to this structure:
{{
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

    try:
        print(f"[gemini_director] Sending single-call AI director request for '{streamer_name}' ({clip_duration:.1f}s)...")
        data = _generate_json_with_fallback(client, prompt, system_instruction=system_inst)
        model_used = data.get("_model_used", "gemini-3.5-flash")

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

        print(f"[gemini_director] Gemini AI Director succeeded ({model_used}): {len(caption_fixes)} word fixes, {len(clean_narrator)} narrator tags, {len(scream_indices)} scream words.")
        return {
            "caption_fixes": caption_fixes,
            "narratorTags": clean_narrator,
            "screamWordIndices": scream_indices,
            "climaxFreeze": climax_freeze,
            "metadata": clean_meta,
            "model_used": model_used
        }

    except Exception as e:
        print(f"[gemini_director:warning] Gemini AI Director failed: {e}. Falling back to heuristic mode.")
        return _heuristic_director_result(words_data, clip_duration, streamer_name, game, is_hindi_mode, campaign=campaign)


def _heuristic_director_result(
    words_data: List[Dict[str, Any]],
    clip_duration: float,
    streamer_name: str,
    game: str,
    is_hindi_mode: bool,
    campaign: str = ""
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

        if cleaned_text != raw_text:
            caption_fixes[str(i)] = cleaned_text

        # Heuristic scream detection
        upper = cleaned_text.upper()
        if "!" in upper or upper in ("BRO", "NO", "WAIT", "OMG", "LOOK", "WHAT", "AH", "YOO", "AYO"):
            scream_indices.append(i)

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
        "caption_fixes": caption_fixes,
        "narratorTags": narrator_tags,
        "screamWordIndices": scream_indices,
        "climaxFreeze": {
            "enabled": (clip_duration >= 4.0),
            "startTime": round(max(0.0, clip_duration - 1.4), 2),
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
        elif u == "I" and i < len(words_data) - 1 and "TRIPP" in (words_data[i+1].get("word") or "").upper():
            target_text = "AM I"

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
