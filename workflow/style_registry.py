"""
workflow/style_registry.py

Preset & Brand Kit Registry with Strict Override Validation:
- Loads base preset JSON from presets/ with optional client brand kit overrides.
- Strictly validates, whitelists, and clamps style overrides (dropping invalid fields instead of crashing).
- Supports natural language style prompt translation (Gemini AI with robust heuristic fallback).
"""

import os
import re
import sys
import json
from typing import Dict, Any, Optional, Tuple, List, Union

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.gemini_director import get_gemini_client, is_ai_enabled, _generate_json_with_fallback

# Whitelists and Bounds
VALID_CAPTION_STYLES = {
    "reach_default",
    "reach_zero_logo",
    "viral_pop",
    "glow_pill",
    "minimal_bar",
    "clean_authority",
}

VALID_LAYOUTS = {
    "split_50_50",
    "split_42_58",
    "fullscreen",
    "blurred_pillarbox",
}

VALID_FONT_FAMILIES = {
    "Montserrat, sans-serif",
    "'Montserrat', sans-serif",
    "Inter, sans-serif",
    "'Inter', sans-serif",
    "Roboto, sans-serif",
    "'Roboto', sans-serif",
    "system-ui, sans-serif",
}

HEX_COLOR_REGEX = re.compile(r"^#(?:[0-9a-fA-F]{3}){1,2}$")

FONT_SIZE_MIN = 32
FONT_SIZE_MAX = 140

Y_OFFSET_MIN = -500
Y_OFFSET_MAX = 500


def is_valid_hex(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    return bool(HEX_COLOR_REGEX.match(val.strip()))


def normalize_hex(val: str) -> str:
    v = val.strip().upper()
    if len(v) == 4:  # #RGB -> #RRGGBB
        return f"#{v[1]}{v[1]}{v[2]}{v[2]}{v[3]}{v[3]}"
    return v


def validate_overrides(raw_dict: Dict[str, Any]) -> Dict[str, Any]:
    """
    Strictly validates and whitelists style overrides.
    Clamps numeric values to safe bounds, verifies hex codes and enum choices.
    Drops unknown, malformed, or out-of-bounds fields instead of crashing.
    Works on both flat override dicts and full/nested preset dictionaries.
    """
    if not isinstance(raw_dict, dict):
        return {}

    validated: Dict[str, Any] = {}

    # Flatten nested preset structure if present
    flat = dict(raw_dict)
    if "caption_style" not in flat and "captionStyle" in flat:
        flat["caption_style"] = flat["captionStyle"]

    if "typography" in raw_dict and isinstance(raw_dict["typography"], dict):
        typo = raw_dict["typography"]
        if "font_family" not in flat and "fontFamily" in typo:
            flat["font_family"] = typo["fontFamily"]
        if "font_size" not in flat and "baseFontSize" in typo:
            flat["font_size"] = typo["baseFontSize"]
        if "accent_hex" not in flat and "activeWordColor" in typo:
            flat["accent_hex"] = typo["activeWordColor"]
        if "base_hex" not in flat and "inactiveWordColor" in typo:
            flat["base_hex"] = typo["inactiveWordColor"]
        if "alpha_reveal" not in flat and "alphaSlotReveal" in typo:
            flat["alpha_reveal"] = typo["alphaSlotReveal"]

    if "layout" in raw_dict:
        lay = raw_dict["layout"]
        if isinstance(lay, str) and "layout" not in flat:
            flat["layout"] = lay
        elif isinstance(lay, dict):
            if "name" in lay and "layout" not in flat:
                flat["layout"] = lay["name"]
            elif "splitRatio" in lay and "layout" not in flat:
                flat["layout"] = "split_50_50"

    # 1. caption_style
    raw_style = flat.get("caption_style") or flat.get("captionStyle")
    if raw_style and isinstance(raw_style, str):
        clean_style = raw_style.strip().lower()
        if clean_style in VALID_CAPTION_STYLES:
            validated["caption_style"] = clean_style
        elif clean_style.replace("-", "_") in VALID_CAPTION_STYLES:
            validated["caption_style"] = clean_style.replace("-", "_")

    # 2. layout
    raw_layout = flat.get("layout")
    if raw_layout and isinstance(raw_layout, str):
        clean_layout = raw_layout.strip().lower().replace("-", "_")
        if clean_layout in VALID_LAYOUTS:
            validated["layout"] = clean_layout
        elif clean_layout == "split":
            validated["layout"] = "split_50_50"
        elif clean_layout in ("pillarbox", "blurred"):
            validated["layout"] = "blurred_pillarbox"

    # 3. font_family
    raw_font = flat.get("font_family") or flat.get("fontFamily")
    if raw_font and isinstance(raw_font, str):
        rf_clean = raw_font.strip()
        rf_lower = rf_clean.lower()
        if "inter" in rf_lower:
            validated["font_family"] = "Inter, sans-serif"
        elif "montserrat" in rf_lower:
            validated["font_family"] = "Montserrat, sans-serif"
        elif "roboto" in rf_lower:
            validated["font_family"] = "Roboto, sans-serif"
        elif "system-ui" in rf_lower or "sans-serif" in rf_lower:
            validated["font_family"] = "system-ui, sans-serif"
        elif rf_clean in VALID_FONT_FAMILIES:
            validated["font_family"] = rf_clean

    # 4. font_size
    raw_size = flat.get("font_size") or flat.get("fontSize") or flat.get("baseFontSize")
    if raw_size is not None:
        try:
            val = float(raw_size)
            clamped = max(FONT_SIZE_MIN, min(FONT_SIZE_MAX, round(val)))
            validated["font_size"] = int(clamped)
        except (ValueError, TypeError):
            pass

    # 5. accent_hex
    raw_accent = flat.get("accent_hex") or flat.get("accentColor") or flat.get("activeWordColor")
    if is_valid_hex(raw_accent):
        validated["accent_hex"] = normalize_hex(str(raw_accent))

    # 6. base_hex
    raw_base = flat.get("base_hex") or flat.get("baseColor") or flat.get("inactiveWordColor")
    if is_valid_hex(raw_base):
        validated["base_hex"] = normalize_hex(str(raw_base))

    # 7. alpha_reveal
    raw_alpha = flat.get("alpha_reveal")
    if raw_alpha is None:
        raw_alpha = flat.get("alphaSlotReveal")
    if raw_alpha is not None:
        if isinstance(raw_alpha, bool):
            validated["alpha_reveal"] = raw_alpha
        elif isinstance(raw_alpha, str):
            validated["alpha_reveal"] = raw_alpha.strip().lower() in ("true", "1", "yes", "on")

    # 8. y_offset
    raw_y = flat.get("y_offset") or flat.get("yOffset")
    if raw_y is not None:
        try:
            val_y = float(raw_y)
            clamped_y = max(Y_OFFSET_MIN, min(Y_OFFSET_MAX, round(val_y)))
            validated["y_offset"] = int(clamped_y)
        except (ValueError, TypeError):
            pass

    return validated


def apply_overrides_to_preset(base_preset: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    """
    Applies validated overrides cleanly onto a base preset dictionary.
    """
    preset = json.loads(json.dumps(base_preset))

    if "caption_style" in overrides:
        preset["caption_style"] = overrides["caption_style"]

    if "layout" in overrides:
        if not isinstance(preset.get("layout"), dict):
            preset["layout"] = {}
        preset["layout"]["name"] = overrides["layout"]
        if overrides["layout"] == "split_42_58":
            preset["layout"]["splitRatio"] = "42/58"
        elif overrides["layout"] == "split_50_50":
            preset["layout"]["splitRatio"] = "50/50"

    if "typography" not in preset or not isinstance(preset["typography"], dict):
        preset["typography"] = {}

    if "font_family" in overrides:
        preset["typography"]["fontFamily"] = overrides["font_family"]

    if "font_size" in overrides:
        fs = overrides["font_size"]
        preset["typography"]["baseFontSize"] = fs
        preset["typography"]["screamFontSize"] = fs + 8

    if "accent_hex" in overrides:
        hex_c = overrides["accent_hex"]
        preset["typography"]["activeWordColor"] = hex_c
        preset["typography"]["accentColor"] = hex_c
        # Update active glow with new accent color
        preset["typography"]["activeWordGlow"] = (
            f"0 0 20px {hex_c}, 0 4px 12px rgba(0,0,0,0.95), -3px -3px 0 #000, 3px -3px 0 #000, -3px 3px 0 #000, 3px 3px 0 #000"
        )

    if "base_hex" in overrides:
        preset["typography"]["inactiveWordColor"] = overrides["base_hex"]

    if "alpha_reveal" in overrides:
        preset["typography"]["alphaSlotReveal"] = overrides["alpha_reveal"]

    if "y_offset" in overrides:
        if not isinstance(preset.get("layout"), dict):
            preset["layout"] = {}
        cur_y = preset["layout"].get("captionY", 960)
        preset["layout"]["captionY"] = max(200, min(1800, cur_y + overrides["y_offset"]))

    return preset


def load_preset(preset_name: str = "reach_zero_logo", brand_kit_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Loads base preset JSON from presets/<preset_name>.json or direct path.
    Optionally merges validated brand kit overrides.
    """
    presets_dir = os.path.join(_REPO_ROOT, "presets")
    clean_name = os.path.splitext(os.path.basename(preset_name))[0].lower()

    target_path = preset_name if os.path.isfile(preset_name) else os.path.join(presets_dir, f"{clean_name}.json")
    if not os.path.isfile(target_path):
        target_path = os.path.join(presets_dir, "reach_zero_logo.json")

    preset_data: Dict[str, Any] = {}
    if os.path.isfile(target_path):
        with open(target_path, "r", encoding="utf-8") as f:
            preset_data = json.load(f)
    else:
        preset_data = {
            "name": clean_name,
            "caption_style": "reach_default",
            "typography": {
                "fontFamily": "Montserrat, sans-serif",
                "baseFontSize": 82,
                "activeWordColor": "#FFE600",
                "inactiveWordColor": "#FFFFFF",
                "alphaSlotReveal": False
            },
            "layout": {
                "name": "split_50_50",
                "captionY": 960
            }
        }

    # Ensure caption_style key is populated
    if "caption_style" not in preset_data:
        preset_data["caption_style"] = preset_data.get("name", "reach_default")

    # Optional brand kit merge
    if brand_kit_path and os.path.isfile(brand_kit_path):
        try:
            with open(brand_kit_path, "r", encoding="utf-8") as bf:
                brand_data = json.load(bf)
            validated_brand = validate_overrides(brand_data)
            if validated_brand:
                preset_data = apply_overrides_to_preset(preset_data, validated_brand)
                print(f"[style_registry] Applied brand kit overrides: {validated_brand}")
        except Exception as e:
            print(f"[style_registry:warning] Could not load brand kit {brand_kit_path}: {e}")

    return preset_data


def apply_style_prompt_ai(
    base_preset: Dict[str, Any],
    style_prompt: str,
    no_ai: bool = False
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Translates natural language style adjustments into strictly validated overrides.
    Uses Gemini AI when enabled, with robust heuristic fallback.
    Returns (merged_preset, validated_overrides).
    """
    if not style_prompt or not style_prompt.strip():
        return base_preset, {}

    prompt_clean = style_prompt.strip()
    raw_overrides: Dict[str, Any] = {}

    if is_ai_enabled(no_ai):
        client = get_gemini_client()
        if client:
            system_inst = (
                "You are an elite short-form video styling director. "
                "Translate the user's natural language style prompt into a JSON object containing ONLY whitelisted style overrides.\n"
                "WHITELISTED KEYS:\n"
                "- caption_style: 'reach_default', 'viral_pop', 'glow_pill', 'minimal_bar', or 'clean_authority'\n"
                "- layout: 'split_50_50', 'split_42_58', 'fullscreen', or 'blurred_pillarbox'\n"
                "- font_family: 'Montserrat, sans-serif', 'Inter, sans-serif', or 'Roboto, sans-serif'\n"
                "- font_size: integer between 32 and 140\n"
                "- accent_hex: valid hex string e.g. '#FFE600', '#00F0FF', '#FF2A2A', '#38BDF8'\n"
                "- base_hex: valid hex string e.g. '#FFFFFF', '#D1D5DB'\n"
                "- alpha_reveal: boolean (true for word-by-word reveal, false for whole-block pop)\n"
                "- y_offset: integer between -500 and +500\n"
                "Return JSON ONLY with keys that are being changed."
            )
            content_prompt = f"""BASE PRESET:
{json.dumps(base_preset, indent=2)}

USER STYLE PROMPT:
"{prompt_clean}"

Return a JSON object containing ONLY the partial whitelisted override keys to update."""
            try:
                print(f"[style_registry] Querying Gemini for style prompt '{prompt_clean}'...")
                ai_resp = _generate_json_with_fallback(client, content_prompt, system_instruction=system_inst)
                ai_resp.pop("_model_used", None)
                if isinstance(ai_resp, dict) and ai_resp:
                    raw_overrides = ai_resp
            except Exception as e:
                print(f"[style_registry:warning] AI style prompt translation failed: {e}. Using heuristic fallback.")

    # Heuristic fallback if AI was disabled or failed to return overrides
    if not raw_overrides:
        p_lower = prompt_clean.lower()
        if "viral" in p_lower or "punch" in p_lower:
            raw_overrides["caption_style"] = "viral_pop"
        elif "pill" in p_lower or "glow" in p_lower or "glass" in p_lower:
            raw_overrides["caption_style"] = "glow_pill"
        elif "minimal" in p_lower or "bar" in p_lower:
            raw_overrides["caption_style"] = "minimal_bar"
        elif "authority" in p_lower or "agency" in p_lower or "clean" in p_lower:
            raw_overrides["caption_style"] = "clean_authority"

        if "bigger" in p_lower or "large" in p_lower:
            cur_fs = base_preset.get("typography", {}).get("baseFontSize", 82)
            raw_overrides["font_size"] = cur_fs + 10
        elif "smaller" in p_lower or "tiny" in p_lower:
            cur_fs = base_preset.get("typography", {}).get("baseFontSize", 82)
            raw_overrides["font_size"] = cur_fs - 10

        if "yellow" in p_lower:
            raw_overrides["accent_hex"] = "#FFE600"
        elif "cyan" in p_lower or "blue" in p_lower:
            raw_overrides["accent_hex"] = "#00F0FF"
        elif "red" in p_lower:
            raw_overrides["accent_hex"] = "#FF2A2A"
        elif "green" in p_lower:
            raw_overrides["accent_hex"] = "#22C55E"
        elif "white" in p_lower:
            raw_overrides["accent_hex"] = "#FFFFFF"

        if "reveal" in p_lower or "slot" in p_lower or "typewriter" in p_lower:
            raw_overrides["alpha_reveal"] = True

        if "fullscreen" in p_lower:
            raw_overrides["layout"] = "fullscreen"
        elif "pillarbox" in p_lower or "blur" in p_lower:
            raw_overrides["layout"] = "blurred_pillarbox"

    validated_diff = validate_overrides(raw_overrides)
    merged_preset = apply_overrides_to_preset(base_preset, validated_diff)
    print(f"[style_registry] Overrides validated and applied: {validated_diff}")
    return merged_preset, validated_diff


if __name__ == "__main__":
    # Self-test: verify all 5 presets
    presets_to_test = ["reach_zero_logo", "viral_pop", "glow_pill", "minimal_bar", "clean_authority"]
    print("Testing 5 presets through validate_overrides()...")
    for p_name in presets_to_test:
        preset = load_preset(p_name)
        val = validate_overrides(preset)
        print(f"  Preset '{p_name}': caption_style={preset.get('caption_style')} -> validated={val}")
