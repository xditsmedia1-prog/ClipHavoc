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
import re
import time
import urllib.request
import urllib.error
from typing import Dict, Any, Optional, Tuple, List

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import dotenv
dotenv.load_dotenv(os.path.join(_REPO_ROOT, ".env"))

# Model defaults by task
DEFAULT_MODELS = {
    "director": os.getenv("DIRECTOR_MODEL", "gemini-3.8-flash"),
    "fast_json": os.getenv("FAST_JSON_MODEL", "gemini-2.5-flash"),
    "vision": os.getenv("VISION_MODEL", "gemini-2.5-flash"),
    "fallback": os.getenv("FALLBACK_MODEL", "llama3.1"),
}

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
        raise ImportError("google.genai SDK not installed")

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

    # Try requested model, and if 404/deprecated, try gemini-3.8-flash / gemini-flash-latest
    candidates = [model]
    for alt in ["gemini-3.8-flash", "gemini-flash-latest"]:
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
    Task-based LLM completion with automatic multi-provider failover:
    Gemini -> Groq / OpenAI -> local Ollama.
    """
    target_model = os.getenv(
        f"{task.upper()}_MODEL",
        DEFAULT_MODELS.get(task, DEFAULT_MODELS["director"])
    )

    errors: List[str] = []

    # 1. Attempt Gemini
    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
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
            errors.append(f"gemini({target_model}): {e}")
            print(f"[llm_router:warning] Gemini call failed ({e}); failing over to next provider...")

    # 2. Attempt Groq / OpenAI-compatible
    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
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
            errors.append(f"groq: {e}")
            print(f"[llm_router:warning] Groq call failed ({e}); failing over to next provider...")

    openai_key = os.getenv("OPENAI_API_KEY")
    if openai_key:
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
            errors.append(f"openai: {e}")
            print(f"[llm_router:warning] OpenAI call failed ({e}); failing over to Ollama...")

    # 3. Attempt Ollama (Local)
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
        errors.append(f"ollama: {e}")

    raise RuntimeError(f"All LLM providers failed. Errors: {'; '.join(errors)}")


def complete_json(
    prompt: str,
    system_prompt: Optional[str] = None,
    task: str = "fast_json"
) -> Dict[str, Any]:
    """Execute LLM completion and parse response as a Python dictionary."""
    raw_text = complete(
        prompt=prompt,
        system_prompt=system_prompt,
        task=task,
        response_json=True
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

    # Sort ascending by average rank (lower rank number = better)
    enriched.sort(key=lambda x: (x["avg_rank"], -float(x.get("score", 0.0))))

    print(
        f"[llm_router:rank_bidirectional] Bi-directional ranking complete for {n} candidates. "
        f"Top pick: {enriched[0]['id']} (avg_rank: {enriched[0]['avg_rank']})"
    )
    return enriched
