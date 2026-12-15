"""Model router: one entry point for every LLM call, with automatic fallback.

Order for conversation calls: Groq main model -> Groq backup model (separate quota) -> Gemini.
A provider that fails is put on cooldown ("circuit breaker") so the next calls skip it
instead of waiting for it to fail again. Every call is logged with latency, tokens and cost.
"""
import json
import re
import time
from dataclasses import dataclass, field

import httpx

from . import config
from .db import LLMCall, get_setting, session_scope


class LLMUnavailable(Exception):
    """Every provider failed or is cooling down."""


@dataclass
class Candidate:
    provider: str  # "groq" | "gemini"
    model: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass
class LLMResult:
    content: str
    tool_calls: list = field(default_factory=list)  # [{"id", "name", "arguments": dict, "extra_content"}]
    provider: str = ""
    model: str = ""
    latency_ms: int = 0
    was_fallback: bool = False


# Which models to try, in order, for each kind of task.
TIERS = {
    "main": lambda: [Candidate("groq", config.GROQ_MAIN_MODEL), Candidate("groq", config.GROQ_BACKUP_MODEL),
                     Candidate("gemini", config.GEMINI_MODEL), Candidate("gemini", config.GEMINI_BACKUP_MODEL)],
    # Cheap tasks (summaries, classification, follow-up text) use the small model,
    # which has its own quota, so they don't eat into the main conversation model's daily limit.
    "small": lambda: [Candidate("groq", config.GROQ_SMALL_MODEL), Candidate("gemini", config.GEMINI_BACKUP_MODEL),
                      Candidate("gemini", config.GEMINI_MODEL), Candidate("groq", config.GROQ_BACKUP_MODEL)],
    # The evaluation judge uses a different model family from the agent to avoid grading its own work.
    # Gemini 3.5 Flash allows only 20 free requests/day, so the Flash-Lite models back it up.
    "judge": lambda: [Candidate("gemini", config.GEMINI_JUDGE_MODEL), Candidate("gemini", config.GEMINI_BACKUP_MODEL),
                      Candidate("gemini", config.GEMINI_MODEL), Candidate("groq", config.GROQ_MAIN_MODEL)],
}

_cooldown_until: dict[str, float] = {}  # candidate key -> unix time when it may be tried again
_COOLDOWN = {"rate_limited": 300, "auth": 1800, "not_found": 1800, "timeout": 60, "server": 60, "simulated": 0}


def provider_status() -> list[dict]:
    now = time.time()
    out = []
    for tier, make in TIERS.items():
        for c in make():
            until = _cooldown_until.get(c.key, 0)
            out.append({"tier": tier, "provider": c.provider, "model": c.model,
                        "configured": bool(_api_key(c.provider)),
                        "cooling_down_seconds": max(0, int(until - now))})
    return out


def reset_cooldowns() -> None:
    _cooldown_until.clear()


def _api_key(provider: str) -> str:
    return config.GROQ_API_KEY if provider == "groq" else config.GEMINI_API_KEY


def _base_url(provider: str) -> str:
    return config.GROQ_BASE_URL if provider == "groq" else config.GEMINI_BASE_URL


def _cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    price = config.PRICE_PER_M_TOKENS.get(model) or (
        config.PRICE_PER_M_TOKENS["gemini"] if "gemini" in model else (0.15, 0.60))
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000


def _log(db, purpose, c: Candidate, ok, err, fallback, latency, pt, ct, lead_id, is_test):
    """Record the call. With `db` (the caller's open session) the row is written in the same transaction:
    a second connection would wait on the caller's write lock in SQLite."""
    row = LLMCall(lead_id=lead_id, purpose=purpose, provider=c.provider, model=c.model, success=ok,
                  error=(err or "")[:300] or None, was_fallback=fallback, latency_ms=latency,
                  prompt_tokens=pt, completion_tokens=ct, cost_usd=_cost(c.model, pt, ct), is_test=is_test)
    try:
        if db is not None:
            db.add(row)
        else:
            with session_scope() as s:
                s.add(row)
    except Exception:
        pass  # logging must never break a customer conversation


def _error_detail(r: httpx.Response) -> str:
    """The provider's own error message, without account ids, so a log line says which limit was hit
    (e.g. 'tokens per minute (TPM)' or 'requests per day (RPD)') within the column's 300 characters."""
    try:
        body = r.json()
        body = body[0] if isinstance(body, list) and body else body
        detail = str(body.get("error", {}).get("message") or r.text)
    except (ValueError, AttributeError):
        detail = r.text
    detail = re.sub(r"\s*in organization `[^`]*`", "", detail)
    detail = re.sub(r"\s*service tier `[^`]*`", "", detail)
    return re.sub(r"\s+", " ", detail).strip()


SIMULATION_MINUTES = 15  # a failure simulation started from the dashboard ends by itself after this


def failures_in_effect(providers: list | None, until: float | None, now: float) -> list:
    return [] if (until is not None and now >= until) else list(providers or [])


def simulated_failures(db=None) -> list:
    def read(s):
        return failures_in_effect(get_setting(s, "simulate_failure", []), get_setting(s, "simulate_failure_until"), time.time())
    try:
        if db is not None:
            return read(db)
        with session_scope() as s:
            return read(s)
    except Exception:
        return []


# Gemini 3 attaches a "thought signature" to every tool call and rejects a follow-up request that does not send it
# back. Tool calls made by another model (Groq, before a mid-turn failover) have none; Google documents this
# placeholder for that case.
_GEMINI_PLACEHOLDER_SIGNATURE = "skip_thought_signature_validator"


def _clean_messages(messages: list[dict], provider: str) -> list[dict]:
    """Keep only the fields each OpenAI-compatible provider accepts."""
    out = []
    for m in messages:
        item = {"role": m["role"], "content": m.get("content")}
        if m.get("tool_calls"):
            calls = []
            for tc in m["tool_calls"]:
                call = {"id": tc["id"], "type": "function", "function": tc["function"]}
                if provider == "gemini":
                    call["extra_content"] = tc.get("extra_content") or {
                        "google": {"thought_signature": _GEMINI_PLACEHOLDER_SIGNATURE}}
                calls.append(call)
            item["tool_calls"] = calls
        if m["role"] == "tool":
            item["tool_call_id"] = m["tool_call_id"]
        out.append(item)
    return out


def chat(messages: list[dict], *, tools: list | None = None, tier: str = "main", purpose: str = "chat",
         temperature: float = 0.4, max_tokens: int = 900, lead_id: int | None = None,
         is_test: bool = False, db=None) -> LLMResult:
    simulated = simulated_failures(db)
    errors = []
    candidates = TIERS[tier]()
    for i, c in enumerate(candidates):
        if not _api_key(c.provider):
            errors.append(f"{c.key}: no API key")
            continue
        if _cooldown_until.get(c.key, 0) > time.time():
            errors.append(f"{c.key}: cooling down")
            continue
        was_fallback = i > 0
        start = time.perf_counter()
        if c.provider in simulated:
            _log(db, purpose, c, False, "simulated outage (admin toggle)", was_fallback, 0, 0, 0, lead_id, is_test)
            errors.append(f"{c.key}: simulated outage")
            continue
        body = {"model": c.model, "messages": _clean_messages(messages, c.provider), "temperature": temperature,
                "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if "gpt-oss" in c.model:
            body["reasoning_effort"] = "low"  # fewer hidden reasoning tokens: faster, and fits the 8k tokens/min limit
        timeout = 60 if tier == "judge" else config.LLM_TIMEOUT_SECONDS
        try:
            r = httpx.post(f"{_base_url(c.provider)}/chat/completions", json=body,
                           headers={"Authorization": f"Bearer {_api_key(c.provider)}"}, timeout=timeout)
            latency = int((time.perf_counter() - start) * 1000)
            if r.status_code != 200:
                kind = ("rate_limited" if r.status_code == 429 else "auth" if r.status_code in (401, 403)
                        else "not_found" if r.status_code == 404 else "server" if r.status_code >= 500 else "bad_request")
                if kind in _COOLDOWN:
                    wait = _COOLDOWN[kind]
                    if kind == "rate_limited":
                        try:
                            wait = max(30, min(3600, int(float(r.headers.get("retry-after", wait)))))
                        except ValueError:
                            pass
                    _cooldown_until[c.key] = time.time() + wait
                msg = f"HTTP {r.status_code} {kind}: {_error_detail(r)}"[:290]
                _log(db, purpose, c, False, msg, was_fallback, latency, 0, 0, lead_id, is_test)
                errors.append(f"{c.key}: {msg}")
                continue
            data = r.json()
            choice = data["choices"][0]["message"]
            usage = data.get("usage") or {}
            calls = []
            for tc in choice.get("tool_calls") or []:
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                calls.append({"id": tc.get("id") or f"call_{len(calls)}", "name": tc["function"]["name"],
                              "arguments": args, "extra_content": tc.get("extra_content")})
            # Some models (e.g. Qwen) can put their reasoning inside <think> tags; never show that to a customer.
            content = re.sub(r"<think>.*?</think>", "", choice.get("content") or "", flags=re.S).strip()
            if not content and not calls:
                raise ValueError("empty response")
            _log(db, purpose, c, True, None, was_fallback, latency, usage.get("prompt_tokens", 0),
                 usage.get("completion_tokens", 0), lead_id, is_test)
            return LLMResult(content, calls, c.provider, c.model, latency, was_fallback)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            latency = int((time.perf_counter() - start) * 1000)
            kind = "timeout" if isinstance(e, httpx.TimeoutException) else "server"
            _cooldown_until[c.key] = time.time() + _COOLDOWN[kind]
            _log(db, purpose, c, False, f"{kind}: {e}", was_fallback, latency, 0, 0, lead_id, is_test)
            errors.append(f"{c.key}: {kind}: {e}")
    raise LLMUnavailable("; ".join(errors))


def chat_json(messages: list[dict], **kw) -> dict:
    """Ask for a JSON object and parse it (tolerates code fences or text around the JSON)."""
    res = chat(messages, **kw)
    text = res.content
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"model did not return JSON: {text[:200]}")
    return json.loads(m.group(0))
