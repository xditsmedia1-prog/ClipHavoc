"""
workflow/core/llm_router.py

Task-Based Multi-Provider LLM Router with Automatic Failover:
1. Google GenAI (Gemini Flash)
2. Groq / OpenAI-compatible endpoint
3. Local Ollama (http://127.0.0.1:11434)

Logs provider, model, prompt_tokens, and completion_tokens on every call.
"""

import os
import sys
import json
import logging
import re
import socket

logger = logging.getLogger(__name__)
import time
import urllib.request
import urllib.error
from typing import Dict, Any, Optional, Tuple, List, Set

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"))

# Model defaults by task
DEFAULT_MODELS = {
    "director": os.getenv("DIRECTOR_MODEL", "gemini-3.5-flash-lite"),
    "fast_json": os.getenv("FAST_JSON_MODEL", "gemini-3.5-flash-lite"),
    "vision": os.getenv("VISION_MODEL", "gemini-3.5-flash-lite"),
    "fallback": os.getenv("FALLBACK_MODEL", "llama3.1"),
}

_STABLE_GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest")

# Fast circuit-breaker cooldown tracker for providers hitting 503/429/timeouts
_PROVIDER_COOLDOWN_UNTIL: Dict[str, float] = {}
_PROVIDER_COOLDOWN_SEC = 180.0


def _is_transient_cooldown_error(exc: Exception) -> bool:
    """Return True if exc is an HTTP 503, HTTP 429, or socket/read timeout."""
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.HTTPError) and exc.code in (429, 503):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return True
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code in (429, 503):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "503",
            "service unavailable",
            "overloaded",
            "429",
            "too many requests",
            "rate limit",
            "resource_exhausted",
            "timed out",
            "timeout",
        )
    )


def _is_provider_on_cooldown(provider: str, now: Optional[float] = None) -> bool:
    """Return True if provider is currently within its cooldown window."""
    until = _PROVIDER_COOLDOWN_UNTIL.get(provider, 0.0)
    cur = time.time() if now is None else now
    if until > cur:
        return True
    if provider in _PROVIDER_COOLDOWN_UNTIL:
        _PROVIDER_COOLDOWN_UNTIL.pop(provider, None)
    return False


def _mark_provider_cooldown(provider: str, duration_sec: float = _PROVIDER_COOLDOWN_SEC) -> None:
    """Put provider on cooldown for duration_sec seconds."""
    _PROVIDER_COOLDOWN_UNTIL[provider] = time.time() + max(0.0, float(duration_sec))


def _load_preferred_llm_provider() -> str:
    """Read default_llm_provider from profiles/studio_settings.json if configured."""
    settings_path = os.path.join(_REPO_ROOT, "profiles", "studio_settings.json")
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                pref = str(data.get("default_llm_provider") or "auto").strip().lower()
                if pref in ("auto", "gemini", "groq", "openai", "ollama"):
                    return pref
        except Exception as exc:
            logger.warning("Failed reading LLM provider preference from %s: %s", settings_path, exc)
    return "auto"

# Optional genai import
try:
    from google import genai
    from google.genai import types, errors as genai_errors
    _HAS_GENAI = True
except ImportError:
    _HAS_GENAI = False


def _log_usage(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> None:
    """Log standardized token usage line."""
    print(
        f"[llm_router] provider={provider} model={model} "
        f"prompt_tokens={prompt_tokens} completion_tokens={completion_tokens}"
    )


def _call_gemini_rest(
    prompt: str,
    system_prompt: Optional[str],
    model: str,
    response_json: bool,
    temperature: float,
    max_tokens: int,
    api_key: str,
) -> Tuple[str, int, int]:
    """Pure-stdlib REST fallback when google.genai SDK is unavailable."""
    candidates = [model]
    for alt in _STABLE_GEMINI_MODELS:
        if alt not in candidates:
            candidates.append(alt)

    gen_cfg: Dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": max_tokens,
    }
    if response_json:
        gen_cfg["responseMimeType"] = "application/json"

    body: Dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    if system_prompt:
        body["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    req_bytes = json.dumps(body).encode("utf-8")
    last_err: Optional[Exception] = None

    for cand in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand}:generateContent"
        req = urllib.request.Request(
            url,
            data=req_bytes,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cands = data.get("candidates", [])
            parts = cands[0].get("content", {}).get("parts", []) if cands else []
            text = "".join(str(p.get("text", "")) for p in parts)
            usage = data.get("usageMetadata", {})
            return text, int(usage.get("promptTokenCount", 0) or 0), int(usage.get("candidatesTokenCount", 0) or 0)
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 404:
                continue
            raise
        except Exception as e:
            last_err = e
            raise

    raise last_err or RuntimeError("Gemini REST call failed")


def _call_gemini(
    prompt: str,
    system_prompt: Optional[str],
    model: str,
    response_json: bool,
    temperature: float,
    max_tokens: int
) -> Tuple[str, int, int]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not configured")

    if not _HAS_GENAI:
        return _call_gemini_rest(
            prompt=prompt,
            system_prompt=system_prompt,
            model=model,
            response_json=response_json,
            temperature=temperature,
            max_tokens=max_tokens,
            api_key=api_key,
        )

    client = genai.Client(api_key=api_key)
    cfg_kwargs: Dict[str, Any] = {
        "temperature": temperature,
        "max_output_tokens": max_tokens,
        "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)
    }
    if system_prompt:
        cfg_kwargs["system_instruction"] = system_prompt
    if response_json:
        cfg_kwargs["response_mime_type"] = "application/json"

    config = types.GenerateContentConfig(**cfg_kwargs)

    # Try requested model, and if 404/deprecated, fall back to standard stable Gemini models
    candidates = [model]
    for alt in _STABLE_GEMINI_MODELS:
        if alt not in candidates:
            candidates.append(alt)

    last_err = None
    for cand_model in candidates:
        try:
            resp = client.models.generate_content(
                model=cand_model,
                contents=prompt,
                config=config
            )
            text = resp.text or ""
            p_tok = getattr(resp.usage_metadata, "prompt_token_count", 0) or 0
            c_tok = getattr(resp.usage_metadata, "candidates_token_count", 0) or 0
            return text, p_tok, c_tok
        except Exception as e:
            last_err = e
            err_str = str(e).lower()
            if "not_found" in err_str or "404" in err_str:
                continue
            raise e

    raise last_err or RuntimeError("Gemini models failed")


def _call_openai_compatible(
    prompt: str,
    system_prompt: Optional[str],
    model: str,
    response_json: bool,
    temperature: float,
    max_tokens: int,
    endpoint: str,
    api_key: str,
    provider_name: str
) -> Tuple[str, int, int]:
    messages: List[Dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if response_json:
        payload["response_format"] = {"type": "json_object"}

    req_data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=req_data,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }
    )

    with urllib.request.urlopen(req, timeout=45) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))

    choices = res_data.get("choices", [])
    text = choices[0].get("message", {}).get("content", "") if choices else ""
    usage = res_data.get("usage", {})
    p_tok = usage.get("prompt_tokens", 0) or 0
    c_tok = usage.get("completion_tokens", 0) or 0
    return text, p_tok, c_tok


def _call_groq(
    prompt: str,
    system_prompt: Optional[str],
    model: str,
    response_json: bool,
    temperature: float,
    max_tokens: int
) -> Tuple[str, int, int]:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise ValueError("GROQ_API_KEY not configured")

    endpoint = os.getenv("GROQ_API_BASE", "https://api.groq.com/openai/v1/chat/completions")
    groq_model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    return _call_openai_compatible(
        prompt=prompt,
        system_prompt=system_prompt,
        model=groq_model,
        response_json=response_json,
        temperature=temperature,
        max_tokens=max_tokens,
        endpoint=endpoint,
        api_key=api_key,
        provider_name="groq"
    )


def _call_ollama(
    prompt: str,
    system_prompt: Optional[str],
    model: str,
    response_json: bool,
    temperature: float,
    max_tokens: int
) -> Tuple[str, int, int]:
    base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    endpoint = f"{base_url}/api/generate"

    ollama_model = os.getenv("OLLAMA_MODEL", DEFAULT_MODELS.get("fallback", "llama3.1"))

    full_prompt = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
    payload: Dict[str, Any] = {
        "model": ollama_model,
        "prompt": full_prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
        }
    }
    if response_json:
        payload["format"] = "json"

    req_data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=req_data,
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(req, timeout=60) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))

    text = res_data.get("response", "")
    p_tok = res_data.get("prompt_eval_count", 0) or 0
    c_tok = res_data.get("eval_count", 0) or 0
    return text, p_tok, c_tok


def complete(
    prompt: str,
    system_prompt: Optional[str] = None,
    task: str = "director",
    response_json: bool = False,
    temperature: float = 0.7,
    max_tokens: int = 2048
) -> str:
    """
    Task-based LLM completion with automatic multi-provider failover,
    honoring default_llm_provider in profiles/studio_settings.json.
    """
    target_model = os.getenv(
        f"{task.upper()}_MODEL",
        DEFAULT_MODELS.get(task, DEFAULT_MODELS["director"])
    )

    pref = _load_preferred_llm_provider()
    base_order = ["gemini", "groq", "openai", "ollama"]
    provider_order = (
        [pref] + [p for p in base_order if p != pref]
        if pref in base_order
        else base_order
    )

    errors: List[str] = []

    for provider in provider_order:
        if _is_provider_on_cooldown(provider):
            remaining = int(max(1.0, _PROVIDER_COOLDOWN_UNTIL.get(provider, 0.0) - time.time()))
            errors.append(f"{provider}: cooldown ({remaining}s)")
            continue

        if provider == "gemini":
            gemini_key = os.getenv("GEMINI_API_KEY")
            if not gemini_key:
                continue
            try:
                text, p_tok, c_tok = _call_gemini(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    model=target_model,
                    response_json=response_json,
                    temperature=temperature,
                    max_tokens=max_tokens
                )
                _log_usage("gemini", target_model, p_tok, c_tok)
                return text
            except Exception as e:
                if _is_transient_cooldown_error(e):
                    _mark_provider_cooldown("gemini")
                errors.append(f"gemini({target_model}): {e}")
                print(f"[llm_router:warning] Gemini call failed ({e}); failing over to next provider...")

        elif provider == "groq":
            groq_key = os.getenv("GROQ_API_KEY")
            if not groq_key:
                continue
            try:
                groq_m = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
                text, p_tok, c_tok = _call_groq(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    model=groq_m,
                    response_json=response_json,
                    temperature=temperature,
                    max_tokens=max_tokens
                )
                _log_usage("groq", groq_m, p_tok, c_tok)
                return text
            except Exception as e:
                if _is_transient_cooldown_error(e):
                    _mark_provider_cooldown("groq")
                errors.append(f"groq: {e}")
                print(f"[llm_router:warning] Groq call failed ({e}); failing over to next provider...")

        elif provider == "openai":
            openai_key = os.getenv("OPENAI_API_KEY")
            if not openai_key:
                continue
            try:
                endpoint = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
                oai_m = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
                text, p_tok, c_tok = _call_openai_compatible(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    model=oai_m,
                    response_json=response_json,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    endpoint=endpoint,
                    api_key=openai_key,
                    provider_name="openai"
                )
                _log_usage("openai", oai_m, p_tok, c_tok)
                return text
            except Exception as e:
                if _is_transient_cooldown_error(e):
                    _mark_provider_cooldown("openai")
                errors.append(f"openai: {e}")
                print(f"[llm_router:warning] OpenAI call failed ({e}); failing over to next provider...")

        elif provider == "ollama":
            try:
                ollama_m = os.getenv("OLLAMA_MODEL", DEFAULT_MODELS.get("fallback", "llama3.1"))
                text, p_tok, c_tok = _call_ollama(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    model=ollama_m,
                    response_json=response_json,
                    temperature=temperature,
                    max_tokens=max_tokens
                )
                _log_usage("ollama", ollama_m, p_tok, c_tok)
                return text
            except Exception as e:
                if _is_transient_cooldown_error(e):
                    _mark_provider_cooldown("ollama")
                errors.append(f"ollama: {e}")

    raise RuntimeError(f"All LLM providers failed. Errors: {'; '.join(errors)}")


def complete_json(
    prompt: str,
    system_prompt: Optional[str] = None,
    task: str = "fast_json",
    temperature: float = 0.7,
) -> Dict[str, Any]:
    """Execute LLM completion and parse response as a Python dictionary."""
    raw_text = complete(
        prompt=prompt,
        system_prompt=system_prompt,
        task=task,
        response_json=True,
        temperature=temperature,
    )
    # Strip markdown code blocks if returned
    clean_text = raw_text.strip()
    if clean_text.startswith("```"):
        clean_text = re.sub(r"^```[a-zA-Z0-9_-]*\n", "", clean_text)
        clean_text = re.sub(r"\n```$", "", clean_text).strip()

    try:
        return json.loads(clean_text)
    except json.JSONDecodeError:
        # Fallback regex search for JSON object or array
        match = re.search(r"(\{.*\}|\[.*\])", clean_text, re.DOTALL)
        if match:
            return json.loads(match.group(1))
        raise


def rank_candidates_bidirectional(
    candidates: List[Dict[str, Any]],
    task_prompt: str = "Rank moments by viral hook strength, pacing, and retention.",
    intent_guidance: str = "",
) -> List[Dict[str, Any]]:
    """
    Evaluate finalist clips in forward order, then reversed order, and average
    their ranks to eliminate LLM positional and recency bias.

    Returns the candidates list sorted by avg_rank ascending (best = rank 1.0).
    """
    if len(candidates) <= 1:
        for idx, c in enumerate(candidates):
            c["avg_rank"] = 1.0
            c["forward_rank"] = 1
            c["reverse_rank"] = 1
            c["signal_rank"] = 1
            c["anchored_rank"] = 1.0
        return candidates

    # Ensure every candidate has an explicit identifier
    enriched = []
    for idx, c in enumerate(candidates):
        item = dict(c)
        if "id" not in item:
            item["id"] = f"candidate_{idx + 1}"
        enriched.append(item)

    n = len(enriched)

    def _format_candidate_summary(cand: Dict[str, Any]) -> str:
        cid = cand.get("id")
        start = cand.get("start", 0.0)
        end = cand.get("end", 0.0)
        dur = cand.get("duration", round(end - start, 1))
        score = cand.get("score", cand.get("rms", 0.0))
        bang = cand.get("bang", cand.get("bang_score", 0.0))
        words_snippet = cand.get("text_snippet") or cand.get("transcript") or ""
        if not words_snippet and "words" in cand:
            words_snippet = " ".join(w.get("word") or w.get("text") or "" for w in cand["words"][:12])
        return (
            f"- [{cid}] {start:.1f}s to {end:.1f}s (dur: {dur:.1f}s) | "
            f"Loudness Score: {score:.2f} | Bang Score: {bang:.2f} | Content: \"{words_snippet[:80]}\""
        )

    system_prompt = (
        "You are an impartial elite short-form video editor. "
        "Evaluate the candidate video moments and rank every candidate ID from best (rank 1) "
        "to worst. Return strict JSON with a 'ranking' array of candidate IDs."
    )

    # 1. Forward Pass
    fwd_summaries = "\n".join(_format_candidate_summary(c) for c in enriched)
    fwd_prompt = f"""{task_prompt}

Candidate Moments:
{fwd_summaries}

Rank all {n} candidate IDs from best (rank 1) to worst (rank {n}).
Return JSON:
{{
  "ranking": ["candidate_X", "candidate_Y", ...]
}}"""

    fwd_ranks: Dict[str, int] = {}
    try:
        fwd_res = complete_json(fwd_prompt, system_prompt=system_prompt, task="fast_json")
        ranking = fwd_res.get("ranking") if isinstance(fwd_res, dict) else None
        if isinstance(ranking, list):
            for rank_idx, cid in enumerate(ranking):
                clean_cid = str(cid).strip()
                if clean_cid not in fwd_ranks:
                    fwd_ranks[clean_cid] = rank_idx + 1
    except Exception as exc:
        print(f"[llm_router:rank_bidirectional] Forward pass failed ({exc}); using fallback.")

    # 2. Reversed Pass (presents items in reverse order to cancel positional bias)
    rev_summaries = "\n".join(_format_candidate_summary(c) for c in reversed(enriched))
    rev_prompt = f"""{task_prompt}

Candidate Moments:
{rev_summaries}

Rank all {n} candidate IDs from best (rank 1) to worst (rank {n}).
Return JSON:
{{
  "ranking": ["candidate_X", "candidate_Y", ...]
}}"""

    rev_ranks: Dict[str, int] = {}
    try:
        rev_res = complete_json(rev_prompt, system_prompt=system_prompt, task="fast_json")
        ranking = rev_res.get("ranking") if isinstance(rev_res, dict) else None
        if isinstance(ranking, list):
            for rank_idx, cid in enumerate(ranking):
                clean_cid = str(cid).strip()
                if clean_cid not in rev_ranks:
                    rev_ranks[clean_cid] = rank_idx + 1
    except Exception as exc:
        print(f"[llm_router:rank_bidirectional] Reverse pass failed ({exc}); using fallback.")

    # 3. Compute Bi-directional Averages
    for idx, c in enumerate(enriched):
        cid = c["id"]
        # Fallback rank defaults to initial score ordering if unranked
        r_fwd = fwd_ranks.get(cid, idx + 1)
        r_rev = rev_ranks.get(cid, idx + 1)
        c["forward_rank"] = r_fwd
        c["reverse_rank"] = r_rev
        c["avg_rank"] = round((r_fwd + r_rev) / 2.0, 2)

    # 4. Anchored Ranking: blend pre-LLM signal_rank with LLM avg_rank
    # Sort by pre-LLM composite score descending to get signal_rank (1..N).
    signal_sorted = sorted(enriched, key=lambda x: -float(x.get("score", 0.0)))
    for rank_idx, c in enumerate(signal_sorted, start=1):
        c["signal_rank"] = rank_idx
    for c in enriched:
        c["anchored_rank"] = round(0.60 * c["signal_rank"] + 0.40 * c["avg_rank"], 3)

    # Sort ascending by anchored_rank, then avg_rank, then -score for determinism.
    enriched.sort(key=lambda x: (x["anchored_rank"], x["avg_rank"], -float(x.get("score", 0.0))))

    print(
        f"[llm_router:rank_bidirectional] Anchored ranking complete for {n} candidates. "
        f"Top pick: {enriched[0]['id']} (anchored_rank: {enriched[0]['anchored_rank']}, avg_rank: {enriched[0]['avg_rank']})"
    )
    return enriched


# ---------------------------------------------------------------------------
# Anti-Hallucination Gate for AI Hook & Highlight Word Generation
# ---------------------------------------------------------------------------

_HOOK_NUMBER_WORDS: Dict[str, Set[str]] = {
    "0": {"0", "zero", "shunya"},
    "1": {"1", "one", "ek"},
    "2": {"2", "two", "do"},
    "3": {"3", "three", "teen"},
    "4": {"4", "four", "chaar", "char"},
    "5": {"5", "five", "paanch", "panch"},
    "6": {"6", "six", "chhe", "che"},
    "7": {"7", "seven", "saat"},
    "8": {"8", "eight", "aath"},
    "9": {"9", "nine", "nau"},
    "10": {"10", "ten", "das"},
    "20": {"20", "twenty", "bees"},
    "25": {"25", "twenty five", "pachis", "pachchis"},
    "50": {"50", "fifty", "pachas"},
    "100": {"100", "hundred", "sau"},
    "1000": {"1000", "thousand", "hazaar", "hazar"},
}


def _normalize_for_match(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", (text or "").lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _build_clip_text_variants(clip_words: List[Dict[str, Any]]) -> Tuple[str, str, Set[str]]:
    """
    Build normalized raw text, Romanized Hinglish text, and combined spoken token set
    from clip_words so quotes and numbers can be checked across both raw and Romanized forms.
    """
    from workflow.core.hinglish_captions import transliterate_token_to_hinglish

    raw_tokens: List[str] = []
    roman_tokens: List[str] = []
    for w in clip_words:
        tok = str(w.get("word") or w.get("text") or "").strip()
        if not tok:
            continue
        raw_tokens.append(tok)
        roman_tokens.append(transliterate_token_to_hinglish(tok))

    norm_raw = _normalize_for_match(" ".join(raw_tokens))
    norm_roman = _normalize_for_match(" ".join(roman_tokens))
    token_set = set(norm_raw.split()) | set(norm_roman.split())
    return norm_raw, norm_roman, token_set


def _extract_real_spoken_line(clip_words: List[Dict[str, Any]], max_words: int = 6) -> str:
    """Deterministic fallback: extract a clean real spoken phrase from the clip."""
    from workflow.core.hinglish_captions import sanitize_caption_text, transliterate_token_to_hinglish

    clean_tokens: List[str] = []
    for w in clip_words:
        raw = str(w.get("word") or w.get("text") or "").strip()
        rom = sanitize_caption_text(transliterate_token_to_hinglish(raw))
        if rom and re.search(r"[a-zA-Z0-9]", rom):
            clean_tokens.append(rom)

    if not clean_tokens:
        return "WAIT FOR THIS MOMENT"

    # Prefer a short punchy window near an exclamation or early dialogue
    for i, tok in enumerate(clean_tokens[:25]):
        if "!" in tok or "?" in tok:
            start_i = max(0, i - 3)
            phrase = " ".join(clean_tokens[start_i : start_i + max_words])
            return phrase.strip().upper()

    return " ".join(clean_tokens[:max_words]).strip().upper()


def verify_hook_and_highlights(
    hook: str,
    evidence: str,
    highlight_words: Optional[List[str]],
    clip_words: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Anti-hallucination gate for AI-generated hooks & highlight words:
      1. Requires a non-empty verbatim `evidence` quote that appears in the clip text
         (checked across both raw and Romanized forms).
      2. Verifies every number in `hook` appears in the clip text (raw or Romanized).
      3. Falls back to an extracted real spoken line if evidence or numbers are unsupported.
      4. Filters `highlight_words` so only words actually spoken in the clip remain.
    """
    norm_raw, norm_roman, spoken_tokens = _build_clip_text_variants(clip_words)
    combined_text = f"{norm_raw} {norm_roman}".strip()

    norm_evidence = _normalize_for_match(evidence)
    evidence_tokens = norm_evidence.split()
    evidence_valid = False
    if len(norm_evidence) >= 3 and len(evidence_tokens) >= 1:
        if norm_evidence in norm_raw or norm_evidence in norm_roman:
            evidence_valid = True
        elif len(evidence_tokens) >= 2:
            # Allow minor whitespace/punctuation variance if all evidence words appear in order
            if all(t in spoken_tokens for t in evidence_tokens):
                evidence_valid = True

    hook_clean = (hook or "").strip()
    numbers_valid = True
    if hook_clean:
        hook_nums = re.findall(r"\b\d+\b", hook_clean)
        for num in hook_nums:
            equivalents = _HOOK_NUMBER_WORDS.get(num, {num})
            if not any(
                (eq in spoken_tokens) or (f" {eq} " in f" {combined_text} ")
                for eq in equivalents
            ):
                numbers_valid = False
                break
    else:
        numbers_valid = False

    verified = bool(hook_clean and evidence_valid and numbers_valid)
    final_hook = hook_clean if verified else _extract_real_spoken_line(clip_words)

    # Filter highlight_words strictly to words actually spoken in the clip
    filtered_highlights: List[str] = []
    seen_hl: Set[str] = set()
    for hw in (highlight_words or []):
        hw_str = str(hw).strip()
        hw_norm = _normalize_for_match(hw_str)
        if not hw_norm:
            continue
        hw_parts = hw_norm.split()
        if all(p in spoken_tokens for p in hw_parts) and hw_norm not in seen_hl:
            seen_hl.add(hw_norm)
            filtered_highlights.append(hw_str)

    return {
        "hook": final_hook,
        "evidence": evidence if verified else "",
        "highlight_words": filtered_highlights,
        "verified": verified,
        "evidence_valid": evidence_valid,
        "numbers_valid": numbers_valid,
        "used_fallback": not verified,
    }


def generate_verified_hook(
    clip_words: List[Dict[str, Any]],
    game_hint: str = "",
    llm_fn: Optional[Any] = None,
    no_ai: bool = False,
    route: str = "hinglish",
) -> Dict[str, Any]:
    """
    Generate a punchy short-form hook + highlight words via llm_router and enforce
    the anti-hallucination gate before returning.
    Adapts prompt tone to English vs Romanized Hinglish based on resolved route.
    """
    if not clip_words:
        return {
            "hook": "WAIT FOR THIS MOMENT",
            "evidence": "",
            "highlight_words": [],
            "verified": False,
            "used_fallback": True,
        }

    _, norm_roman, _ = _build_clip_text_variants(clip_words)
    if no_ai:
        fallback = _extract_real_spoken_line(clip_words)
        return verify_hook_and_highlights(fallback, fallback, [], clip_words)

    eff_route = (route or "hinglish").strip().lower()
    if eff_route == "english":
        system_prompt = (
            "You write crisp, punchy 3-7 word native English hooks for gaming Shorts based STRICTLY on the spoken clip transcript. "
            "Use sharp native English gamer phrasing without adding Hindi slang or translating words. "
            "NEVER invent events, names, or numbers not present in the transcript. "
            "Return strict JSON: {\"hook\": \"...\", \"evidence\": \"verbatim quote from transcript\", \"highlight_words\": [\"word1\", \"word2\"]}."
        )
    else:
        system_prompt = (
            "You write punchy 3-7 word Romanized Hinglish chat-style hooks for gaming Shorts based STRICTLY on the spoken clip transcript. "
            "Match natural Hinglish creator energy (Latin script only, zero Devanagari) without inventing events, names, or numbers not in the transcript. "
            "Return strict JSON: {\"hook\": \"...\", \"evidence\": \"verbatim quote from transcript\", \"highlight_words\": [\"word1\", \"word2\"]}."
        )
    hint_line = f"Game Context: {game_hint}\n" if game_hint else ""
    user_prompt = (
        f"{hint_line}"
        f"Caption Route: {eff_route}\n"
        f"Clip Transcript:\n\"{norm_roman[:1200]}\"\n\n"
        "Return JSON with hook, verbatim evidence quote from the transcript above, and up to 4 highlight_words spoken in the clip."
    )

    try:
        if llm_fn is not None:
            res = llm_fn(user_prompt, system_prompt)
        else:
            res = complete_json(user_prompt, system_prompt=system_prompt, task="fast_json")
        if isinstance(res, dict):
            return verify_hook_and_highlights(
                hook=str(res.get("hook", "")),
                evidence=str(res.get("evidence", "")),
                highlight_words=res.get("highlight_words") if isinstance(res.get("highlight_words"), list) else [],
                clip_words=clip_words,
            )
    except Exception as exc:
        print(f"[llm_router:verified_hook] Fallback to spoken line ({exc}).")

    fallback = _extract_real_spoken_line(clip_words)
    return verify_hook_and_highlights(fallback, fallback, [], clip_words)

