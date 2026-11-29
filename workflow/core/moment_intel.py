"""
Moment intelligence: bilingual exclamation scoring, intent parsing,
whole-transcript LLM moment proposals, and finalist audit gate.

Sprint 4 — 100% clean-room implementation.
"""

from __future__ import annotations

import math
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


# ---------------------------------------------------------------------------
# 1. Bilingual Gaming Exclamation Lexicon (clean-room, hand-authored)
# ---------------------------------------------------------------------------

# Multi-word phrases checked first (lowercased, stripped).
_MULTI_WORD_CUES: Dict[str, float] = {
    # English
    "oh my god": 1.0,
    "oh my gosh": 0.9,
    "no way": 0.95,
    "wait wait": 0.85,
    "bro what": 0.9,
    "what the": 0.75,
    "let's go": 0.8,
    "get out": 0.65,
    "are you kidding": 0.85,
    "you serious": 0.7,
    "holy cow": 0.8,
    "holy moly": 0.75,
    "i can't": 0.6,
    "oh no": 0.7,
    "come on": 0.55,
    "right now": 0.4,
    "shut up": 0.7,
    "get him": 0.65,
    "watch out": 0.6,
    "go go go": 0.9,
    "did you see": 0.6,
    "look at this": 0.55,
    # Hinglish
    "bhaago bhaago": 1.0,
    "mar gaya": 0.95,
    "arre yaar": 0.85,
    "kya baat": 0.8,
    "ruk ruk": 0.8,
    "bhai dekh": 0.75,
    "police aa gayi": 0.95,
    "kya kar raha": 0.6,
    "kya hua": 0.65,
    "hat ja": 0.7,
    "nikal yahan": 0.65,
    "bach gaya": 0.85,
    "maar diya": 0.9,
    "game over": 0.8,
    "khatam tata": 0.85,
    "hasi wale": 0.5,
}

# Single-word cues (lowercased, stripped).
_SINGLE_WORD_CUES: Dict[str, float] = {
    # English
    "clutch": 0.9,
    "headshot": 0.95,
    "wtf": 0.9,
    "insane": 0.85,
    "boom": 0.9,
    "op": 0.75,
    "destroyed": 0.7,
    "eliminated": 0.65,
    "crazy": 0.7,
    "unbelievable": 0.8,
    "wow": 0.75,
    "bruh": 0.7,
    "dude": 0.45,
    "yooo": 0.8,
    "yo": 0.5,
    "nooo": 0.85,
    "yesss": 0.8,
    "yes": 0.4,
    "noooo": 0.9,
    "dead": 0.6,
    "killed": 0.65,
    "triple": 0.6,
    "collateral": 0.65,
    "ace": 0.7,
    "gg": 0.5,
    "ez": 0.45,
    "sheesh": 0.75,
    "damnnn": 0.7,
    "damn": 0.55,
    "legendary": 0.7,
    "godlike": 0.85,
    "rampage": 0.8,
    "unstoppable": 0.8,
    "flick": 0.6,
    "snipe": 0.65,
    "camping": 0.4,
    "rush": 0.5,
    "squad": 0.4,
    "revive": 0.5,
    "respawn": 0.45,
    "toxic": 0.5,
    "rage": 0.65,
    "tilted": 0.55,
    "clip": 0.5,
    "streamer": 0.4,
    "donate": 0.35,
    "sub": 0.35,
    # Hinglish
    "bhaago": 0.85,
    "pakad": 0.75,
    "pagal": 0.7,
    "bachao": 0.85,
    "khatam": 0.75,
    "abe": 0.6,
    "hatt": 0.65,
    "arre": 0.6,
    "yaar": 0.5,
    "bhai": 0.5,
    "oye": 0.6,
    "dhyan": 0.4,
    "maar": 0.75,
    "nikal": 0.6,
    "chal": 0.45,
    "jaldi": 0.55,
    "loot": 0.5,
    "mara": 0.7,
    "dhoom": 0.75,
    "dhamaka": 0.8,
    "zabardast": 0.8,
    "kamaal": 0.7,
    "toofan": 0.7,
    "fatafat": 0.6,
    "phatke": 0.7,
    "gaand": 0.6,
}

# Punctuation bonuses (additive per character).
_PUNCT_BONUS = {"!": 0.3, "?": 0.2}


def compute_exclamation_curve(
    words: List[Dict[str, Any]],
    total_duration_sec: float,
) -> np.ndarray:
    """Return a 1-second resolution exclamation signal array normalised to 0..1.

    ``words`` is a list of dicts with keys ``word`` (str) and ``start`` (float, seconds).
    ``total_duration_sec`` must be > 0.  Returns ``np.zeros(n_bins)`` if inputs are
    degenerate.
    """
    n_bins = max(1, int(math.ceil(total_duration_sec)))
    curve = np.zeros(n_bins, dtype=np.float64)

    if not words or total_duration_sec <= 0:
        return curve

    # Build a lowercased text stream with per-word timestamps.
    lc_words = []
    for w in words:
        txt = str(w.get("word", "")).strip()
        t = float(w.get("start", 0.0))
        if txt:
            lc_words.append((txt.lower(), t))

    # Score multi-word phrases greedily, then single words.
    consumed = set()  # indices consumed by multi-word matches
    for phrase, weight in _MULTI_WORD_CUES.items():
        tokens = phrase.split()
        plen = len(tokens)
        for i in range(len(lc_words) - plen + 1):
            if any((i + k) in consumed for k in range(plen)):
                continue
            # Strip punctuation for matching.
            candidate = [re.sub(r"[^a-z0-9]", "", lc_words[i + k][0]) for k in range(plen)]
            if candidate == [re.sub(r"[^a-z0-9]", "", t) for t in tokens]:
                ts = lc_words[i][1]
                idx = min(int(ts), n_bins - 1)
                curve[idx] = max(curve[idx], weight)
                for k in range(plen):
                    consumed.add(i + k)

    for i, (raw_txt, ts) in enumerate(lc_words):
        if i in consumed:
            continue
        clean = re.sub(r"[^a-z0-9]", "", raw_txt)
        # Also match elongated forms (e.g. "noooooo" -> "nooo").
        score = 0.0
        if clean in _SINGLE_WORD_CUES:
            score = _SINGLE_WORD_CUES[clean]
        else:
            # Collapse repeated chars and re-check.
            collapsed = re.sub(r"(.)\1{2,}", r"\1\1", clean)
            if collapsed in _SINGLE_WORD_CUES:
                score = _SINGLE_WORD_CUES[collapsed]

        # Punctuation bonuses from the raw text.
        for ch, bonus in _PUNCT_BONUS.items():
            score += raw_txt.count(ch) * bonus

        if score > 0:
            idx = min(max(0, int(ts)), n_bins - 1)
            curve[idx] = max(curve[idx], min(score, 2.0))

    # Normalise to 0..1.
    peak = curve.max()
    if peak > 0:
        curve = curve / peak
    return curve


# ---------------------------------------------------------------------------
# 2. Natural-Language Intent Parser
# ---------------------------------------------------------------------------

_TS_RE = re.compile(
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?",
)
_RANGE_RE = re.compile(
    r"(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:se|to|-|–)\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:tak|$|\s)",
    re.IGNORECASE,
)
_AROUND_RE = re.compile(
    r"(?:around|near|ke\s*paas|ke\s*aas\s*paas)\s+(\d{1,2}:\d{2}(?::\d{2})?)",
    re.IGNORECASE,
)
_RELATIVE_END_RE = re.compile(
    r"(?:end\s*mein|last\s+(\d+)\s*(?:min(?:ute)?s?|sec(?:ond)?s?))",
    re.IGNORECASE,
)


def _ts_to_sec(ts_str: str) -> float:
    """Convert ``H:MM:SS`` or ``MM:SS`` to seconds."""
    parts = ts_str.strip().split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    return 0.0


def parse_moment_intent(
    intent_prompt: Optional[str],
    total_duration_sec: Optional[float] = None,
) -> Dict[str, Any]:
    """Parse an English/Hinglish intent prompt into structured fields.

    Returns ``{ exact_ranges, focus_timestamps, keywords, llm_guidance }``.
    Never raises on bad input.
    """
    result: Dict[str, Any] = {
        "exact_ranges": [],
        "focus_timestamps": [],
        "keywords": [],
        "llm_guidance": "",
    }

    if not intent_prompt or not isinstance(intent_prompt, str):
        return result

    text = intent_prompt.strip()
    if not text:
        return result

    # --- Exact ranges: ``1:35:00 se 1:36:00 tak``, ``12:30 to 13:00`` ---
    for m in _RANGE_RE.finditer(text):
        s = _ts_to_sec(m.group(1))
        e = _ts_to_sec(m.group(2))
        if e > s:
            result["exact_ranges"].append((s, e))

    # --- Focus timestamps: ``around 12:30``, ``12:30 ke paas`` ---
    for m in _AROUND_RE.finditer(text):
        result["focus_timestamps"].append(_ts_to_sec(m.group(1)))

    # Bare timestamps not in ranges/around also become focus points.
    range_spans = set()
    for m in _RANGE_RE.finditer(text):
        range_spans.add(m.span())
    for m in _AROUND_RE.finditer(text):
        range_spans.add(m.span())
    for m in _TS_RE.finditer(text):
        # Skip if inside a known range/around match.
        if any(s <= m.start() < e for s, e in range_spans):
            continue
        result["focus_timestamps"].append(_ts_to_sec(m.group(0)))

    # --- Relative end references: ``end mein``, ``last 10 minutes`` ---
    for m in _RELATIVE_END_RE.finditer(text):
        dur = total_duration_sec or 0.0
        amount = m.group(1)
        if amount:
            unit_secs = 60.0 if "min" in m.group(0).lower() else 1.0
            offset = int(amount) * unit_secs
            start = max(0.0, dur - offset)
            if dur > 0:
                result["exact_ranges"].append((start, dur))
        elif dur > 0:
            # "end mein" — last 5 minutes
            result["exact_ranges"].append((max(0.0, dur - 300.0), dur))

    # --- Keywords: strip timestamps/noise, split into tokens ---
    cleaned = _RANGE_RE.sub("", text)
    cleaned = _AROUND_RE.sub("", cleaned)
    cleaned = _RELATIVE_END_RE.sub("", cleaned)
    cleaned = _TS_RE.sub("", cleaned)
    cleaned = re.sub(r"[^a-zA-Z0-9\u0900-\u097F ]+", " ", cleaned)
    tokens = [t.lower() for t in cleaned.split() if len(t) >= 2]
    # Remove common filler words.
    _STOPWORDS = {
        "the", "and", "for", "with", "from", "that", "this", "are",
        "was", "were", "has", "have", "had", "will", "can", "but",
        "not", "all", "any", "some", "just", "also", "mein", "hai",
        "ke", "ka", "ki", "se", "tak", "ko", "wale", "wala",
    }
    result["keywords"] = [t for t in tokens if t not in _STOPWORDS]

    # --- LLM guidance: pass original prompt cleaned up ---
    result["llm_guidance"] = text

    return result


# ---------------------------------------------------------------------------
# 3. Whole-Transcript Windowed LLM Proposals
# ---------------------------------------------------------------------------

_WINDOW_DURATION_SEC = 780.0  # ~13 minutes per window
_OLLAMA_MAX_DURATION = 1800.0  # 30 min cap for local Ollama


def _format_timestamped_lines(
    words: List[Dict[str, Any]],
    start_offset: float = 0.0,
    energy_curve: Optional[np.ndarray] = None,
    heatmap_curve: Optional[np.ndarray] = None,
) -> str:
    """Group words into timestamped lines (~12 words each) with [LOUD]/[HEAT] markers."""
    lines: List[str] = []
    buf: List[str] = []
    line_start = -1.0

    for w in words:
        t = float(w.get("start", 0.0))
        txt = str(w.get("word", "")).strip()
        if not txt:
            continue
        if line_start < 0:
            line_start = t
        buf.append(txt)

        if len(buf) >= 12:
            markers = ""
            sec = int(line_start)
            if energy_curve is not None and sec < len(energy_curve) and energy_curve[sec] > 0.7:
                markers += " [LOUD]"
            if heatmap_curve is not None and sec < len(heatmap_curve) and heatmap_curve[sec] > 0.7:
                markers += " [HEAT]"

            ts_abs = line_start + start_offset
            h = int(ts_abs // 3600)
            m = int((ts_abs % 3600) // 60)
            s = int(ts_abs % 60)
            if h > 0:
                ts_label = f"[{h}:{m:02d}:{s:02d}]"
            else:
                ts_label = f"[{m}:{s:02d}]"

            lines.append(f"{ts_label}{markers} {' '.join(buf)}")
            buf = []
            line_start = -1.0

    # Flush remainder.
    if buf and line_start >= 0:
        ts_abs = line_start + start_offset
        h = int(ts_abs // 3600)
        m = int((ts_abs % 3600) // 60)
        s = int(ts_abs % 60)
        if h > 0:
            ts_label = f"[{h}:{m:02d}:{s:02d}]"
        else:
            ts_label = f"[{m}:{s:02d}]"
        lines.append(f"{ts_label} {' '.join(buf)}")

    return "\n".join(lines)


def _is_local_ollama_provider() -> bool:
    """Check if the effective LLM provider is local Ollama (no cloud keys)."""
    try:
        from workflow.core.llm_router import _load_preferred_llm_provider
        pref = _load_preferred_llm_provider()
        if pref == "ollama":
            return True
        # If preferred is auto/unset, check for cloud keys.
        for key_name in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY"):
            if os.environ.get(key_name, "").strip():
                return False
        return True  # No cloud keys -> would fall back to Ollama.
    except Exception:
        return False


def propose_transcript_moments(
    words: List[Dict[str, Any]],
    total_duration_sec: float,
    energy_curve: Optional[np.ndarray] = None,
    heatmap_curve: Optional[np.ndarray] = None,
    intent_guidance: str = "",
    no_ai: bool = False,
) -> List[Dict[str, Any]]:
    """Ask the LLM to propose quiet funny / banter / story moments from the transcript.

    Returns a list of dicts with keys:
        ``start``, ``end``, ``title``, ``reason``, ``hook``, ``engagement``,
        ``value``, ``shareability``, ``source`` (= ``"transcript_llm"``).

    Returns ``[]`` when ``no_ai``, < 25 words, or on any LLM error.
    """
    if no_ai or len(words) < 25 or total_duration_sec <= 0:
        return []

    # Determine effective duration cap for Ollama.
    effective_dur = total_duration_sec
    is_ollama = _is_local_ollama_provider()
    if is_ollama and total_duration_sec > _OLLAMA_MAX_DURATION:
        effective_dur = _OLLAMA_MAX_DURATION

    # Split words into windows.
    windows: List[Tuple[float, float, List[Dict[str, Any]]]] = []
    win_words: List[Dict[str, Any]] = []
    win_start = 0.0

    for w in words:
        t = float(w.get("start", 0.0))
        if t > effective_dur:
            break
        if t - win_start >= _WINDOW_DURATION_SEC and win_words:
            windows.append((win_start, t, win_words))
            win_words = []
            win_start = t
        win_words.append(w)
    if win_words:
        windows.append((win_start, min(effective_dur, total_duration_sec), win_words))

    all_moments: List[Dict[str, Any]] = []

    for w_start, w_end, w_words in windows:
        transcript_text = _format_timestamped_lines(
            w_words,
            start_offset=0.0,
            energy_curve=energy_curve,
            heatmap_curve=heatmap_curve,
        )
        if not transcript_text.strip():
            continue

        guidance_line = ""
        if intent_guidance:
            guidance_line = f"\nCreator guidance: {intent_guidance}\n"

        prompt = f"""Analyze this gaming/streaming transcript and identify the best 2-4 viral short-form moments.
Look for: quiet funny banter, comedic reactions, plot twists, storytelling payoffs, NPC interactions, intense clutch plays, and unexpected events.
{guidance_line}
Transcript ({w_start:.0f}s - {w_end:.0f}s of total {total_duration_sec:.0f}s):
{transcript_text}

Return a JSON object with key "moments" containing an array. Each moment must have:
- "start": start time in seconds (float)
- "end": end time in seconds (float)
- "title": short catchy title (string, max 60 chars)
- "reason": why this would go viral (string, max 120 chars)
- "hook": hook strength 0-100 (int)
- "engagement": viewer engagement potential 0-100 (int)
- "value": content value 0-100 (int)
- "shareability": share/repost likelihood 0-100 (int)

Only return moments you are confident about. Timestamps must be within [{w_start:.0f}, {w_end:.0f}]."""

        try:
            from workflow.core.llm_router import complete_json
            resp = complete_json(
                prompt,
                schema_hint='{"moments": [{"start": 0, "end": 30, "title": "...", "reason": "...", "hook": 80, "engagement": 75, "value": 70, "shareability": 85}]}',
                temperature=0.2,
            )
            if not resp or not isinstance(resp, dict):
                continue
            moments = resp.get("moments", [])
            if not isinstance(moments, list):
                continue

            for mo in moments:
                if not isinstance(mo, dict):
                    continue
                try:
                    s = float(mo.get("start", 0))
                    e = float(mo.get("end", 0))
                    if e <= s or e - s < 5.0:
                        continue
                    # Clamp to valid range.
                    s = max(0.0, min(s, total_duration_sec))
                    e = max(s + 5.0, min(e, total_duration_sec))
                    all_moments.append({
                        "start": round(s, 2),
                        "end": round(e, 2),
                        "title": str(mo.get("title", ""))[:60],
                        "reason": str(mo.get("reason", ""))[:120],
                        "hook": max(0, min(100, int(mo.get("hook", 50)))),
                        "engagement": max(0, min(100, int(mo.get("engagement", 50)))),
                        "value": max(0, min(100, int(mo.get("value", 50)))),
                        "shareability": max(0, min(100, int(mo.get("shareability", 50)))),
                        "source": "transcript_llm",
                    })
                except (ValueError, TypeError):
                    continue
        except Exception as exc:
            print(f"[moment_intel] LLM proposal error for window {w_start:.0f}-{w_end:.0f}: {exc}")
            continue

    # Deduplicate overlapping moments (keep higher aggregate score).
    all_moments.sort(key=lambda m: -(m["hook"] + m["engagement"] + m["value"] + m["shareability"]))
    kept: List[Dict[str, Any]] = []
    for mo in all_moments:
        overlap = False
        for k in kept:
            if mo["start"] < k["end"] and mo["end"] > k["start"]:
                # Overlapping — check if > 50% overlap.
                ov_start = max(mo["start"], k["start"])
                ov_end = min(mo["end"], k["end"])
                ov_dur = ov_end - ov_start
                mo_dur = mo["end"] - mo["start"]
                if ov_dur / mo_dur > 0.5:
                    overlap = True
                    break
        if not overlap:
            kept.append(mo)
    return kept


# ---------------------------------------------------------------------------
# 4. Finalist Audit Gate
# ---------------------------------------------------------------------------

def audit_finalist_clips(
    candidates: List[Dict[str, Any]],
    words: List[Dict[str, Any]],
    no_ai: bool = False,
) -> List[Dict[str, Any]]:
    """Run a lightweight LLM audit on shortlisted candidates.

    Attaches ``audit_flags: list[str]`` and ``audit_ok: bool`` to each candidate.
    Never raises.  Falls back to ``audit_ok=True`` with empty flags on any error.
    """
    for c in candidates:
        c.setdefault("audit_flags", [])
        c.setdefault("audit_ok", True)

    if no_ai or not candidates:
        return candidates

    # Build a compact summary of each candidate for audit.
    summaries = []
    for i, c in enumerate(candidates[:10]):  # Audit at most 10.
        s = {
            "index": i,
            "id": c.get("id", f"clip_{i}"),
            "start": c.get("start", 0),
            "end": c.get("end", 0),
            "title": c.get("title", ""),
            "score": c.get("score", 0),
        }
        # Include a few words from the clip range.
        clip_words = [
            w.get("word", "")
            for w in words
            if s["start"] <= float(w.get("start", 0)) <= s["end"]
        ][:30]
        s["text_preview"] = " ".join(clip_words)
        summaries.append(s)

    prompt = f"""You are a viral content quality auditor. Review these {len(summaries)} candidate short-form clips and flag any issues.

Candidates:
{_format_audit_summaries(summaries)}

For each candidate, check for:
1. "dead_start" — Does it begin with filler/silence/boring content?
2. "incomplete_payoff" — Does the clip cut off before the punchline/reaction?
3. "weak_hook" — Does it lack a strong opening hook in the first 3 seconds?
4. "repetitive" — Is the content repetitive or drawn out?

Return a JSON object with key "audits" containing an array of objects, one per candidate:
{{"audits": [{{"index": 0, "flags": ["dead_start"], "ok": false}}, ...]}}

An empty "flags" array and "ok": true means the candidate passes."""

    try:
        from workflow.core.llm_router import complete_json
        resp = complete_json(
            prompt,
            schema_hint='{"audits": [{"index": 0, "flags": [], "ok": true}]}',
            temperature=0.1,
        )
        if resp and isinstance(resp, dict):
            audits = resp.get("audits", [])
            if isinstance(audits, list):
                for a in audits:
                    if not isinstance(a, dict):
                        continue
                    idx = a.get("index")
                    if isinstance(idx, int) and 0 <= idx < len(candidates):
                        flags = a.get("flags", [])
                        if isinstance(flags, list):
                            candidates[idx]["audit_flags"] = [str(f) for f in flags]
                        ok = a.get("ok", True)
                        candidates[idx]["audit_ok"] = bool(ok)
    except Exception as exc:
        print(f"[moment_intel] Audit gate error (non-fatal): {exc}")

    return candidates


def _format_audit_summaries(summaries: List[Dict[str, Any]]) -> str:
    """Format candidate summaries for the audit prompt."""
    lines = []
    for s in summaries:
        lines.append(
            f"[{s['index']}] id={s['id']} ({s['start']:.1f}s-{s['end']:.1f}s) "
            f"title=\"{s['title']}\" score={s['score']}\n"
            f"    Preview: {s['text_preview'][:200]}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 5. Viral Score & Moment Features Helper
# ---------------------------------------------------------------------------

def compute_viral_score_and_features(
    candidate: Dict[str, Any],
    exclamation_curve: Optional[np.ndarray] = None,
    heatmap_curve: Optional[np.ndarray] = None,
    words: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[int, Dict[str, int], Dict[str, float]]:
    """Compute a deterministic 0-99 viral score, breakdown, and normalised features.

    Returns ``(viral_score, score_breakdown, moment_features)``.
    """
    start = float(candidate.get("start", 0))
    end = float(candidate.get("end", start + 30))
    dur = max(end - start, 1.0)
    si = max(0, int(start))
    ei = max(si + 1, int(end))

    # --- Moment features (0..1) ---
    energy = float(candidate.get("energy", candidate.get("score", 0.0)))
    energy = max(0.0, min(1.0, energy))

    shout = float(candidate.get("shout_ratio", 0.0))
    shout = max(0.0, min(1.0, shout))

    bang = float(candidate.get("bang", 0.0))
    bang = max(0.0, min(1.0, bang))

    exclamation = 0.0
    if exclamation_curve is not None and len(exclamation_curve) > 0:
        sl = exclamation_curve[si:ei]
        if len(sl) > 0:
            exclamation = float(sl.mean())

    heatmap = float(candidate.get("heatmap", 0.0))
    if heatmap_curve is not None and len(heatmap_curve) > 0:
        sl = heatmap_curve[si:ei]
        if len(sl) > 0:
            heatmap = max(heatmap, float(sl.mean()))
    heatmap = max(0.0, min(1.0, heatmap))

    speech_density = 0.0
    if words:
        clip_word_count = sum(
            1 for w in words
            if start <= float(w.get("start", 0)) <= end
        )
        speech_density = min(1.0, clip_word_count / (dur * 0.5))  # ~0.5 words/sec = baseline

    llm_score = 0.0
    if "avg_rank" in candidate:
        # Lower rank is better; convert to 0..1 score.
        avg_r = float(candidate["avg_rank"])
        total = max(float(candidate.get("_total_candidates", 1)), 1.0)
        llm_score = max(0.0, min(1.0, 1.0 - (avg_r - 1.0) / total))

    moment_features = {
        "energy": round(energy, 4),
        "shout": round(shout, 4),
        "bang": round(bang, 4),
        "exclamation": round(exclamation, 4),
        "heatmap": round(heatmap, 4),
        "speech_density": round(speech_density, 4),
        "llm_score": round(llm_score, 4),
    }

    # --- Score breakdown (0..100 sub-scores) ---
    # Use LLM sub-scores if available (from transcript proposals), else derive.
    hook = candidate.get("hook")
    engagement = candidate.get("engagement")
    value = candidate.get("value")
    shareability = candidate.get("shareability")

    if hook is None:
        hook = int(min(100, 100 * (0.4 * energy + 0.3 * shout + 0.3 * exclamation)))
    if engagement is None:
        engagement = int(min(100, 100 * (0.3 * energy + 0.25 * heatmap + 0.25 * exclamation + 0.2 * speech_density)))
    if value is None:
        value = int(min(100, 100 * (0.3 * speech_density + 0.3 * exclamation + 0.2 * energy + 0.2 * bang)))
    if shareability is None:
        shareability = int(min(100, 100 * (0.35 * exclamation + 0.25 * shout + 0.2 * energy + 0.2 * heatmap)))

    hook = max(0, min(100, int(hook)))
    engagement = max(0, min(100, int(engagement)))
    value = max(0, min(100, int(value)))
    shareability = max(0, min(100, int(shareability)))

    score_breakdown = {
        "hook": hook,
        "engagement": engagement,
        "value": value,
        "shareability": shareability,
    }

    # --- Composite viral score 0..99 ---
    viral_score = int(min(99, (hook * 0.30 + engagement * 0.30 + value * 0.20 + shareability * 0.20)))

    return viral_score, score_breakdown, moment_features
