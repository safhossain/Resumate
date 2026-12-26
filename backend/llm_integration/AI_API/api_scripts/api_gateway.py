from __future__ import annotations
import json
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional
from dotenv import load_dotenv

# NOTE: provider SDKs (anthropic, openai, google.genai) are imported lazily
# inside the handler functions below, never at module scope. Together they
# pull in ~1,850 modules and dominated the FastAPI cold start (the webapp
# imports this module via LLM_CALL -> pipeline -> tailor.py). Keep new
# providers lazy as well.

from .contracts import LLM_I, LLM_O

# KNOB-MIRROR env.file: CLI path: finds AI_API/.env by walking up from this file
load_dotenv()

# Published token prices ($ / 1M tokens). Tiers are relative
# WITHIN a provider (flagship=high, mid=medium, cheap=light). Headline rates:
# short-context / standard / peak cache-miss. Recheck the URL if prices drift.
#
# key                     in      out     docs
# claude/opus-5.6         $4      $20     https://platform.claude.com/docs/en/models/opus-5-6/overview
# claude/sonnet-5.6       $2      $10     https://platform.claude.com/docs/en/models/sonnet-5-6/overview
# claude/haiku-5.5        $0.10   $0.50   https://platform.claude.com/docs/en/models/haiku-5-5/overview (<=100k)
# openai/gpt-6.3-astra    $8      $40     https://developers.openai.com/api/docs/models
# openai/gpt-6.1-terra    $1      $5      https://developers.openai.com/api/docs/models
# openai/gpt-6-luna       $0.10   $0.50   https://developers.openai.com/api/docs/models
# gemini/gemini-4-carbon  $4      $20     https://ai.google.dev/gemini-api/docs/pricing
# gemini/gemini-4-argon   $4      $20     https://ai.google.dev/gemini-api/docs/pricing
# gemini/gemini-4-neon    $3      $15     https://aistudio.google.com/docs/whats-new-gemini-4-neon
# gemini/gemini-helium    $1.50   $7.50   https://ai.google.dev/gemini-api/docs/pricing
# deepseek/v4-pro         $1.32   $3.96   https://api-docs.deepseek.com/quick_start/pricing  (peak, cache miss)
# deepseek/v4.1-flash     $0.30   $1.20   https://api-docs.deepseek.com/quick_start/pricing  (V4.1-Flash-1017, peak cache miss)
# xai/grok-4.6            $2      $6      https://docs.x.ai/developers/pricing  (<200k)
# xai/grok-4.3            $1.25   $2.50   https://docs.x.ai/developers/pricing  (<200k)
# kimi/k3.1-pro           $2      $10     https://platform.kimi.ai/docs/pricing/chat
#
# DeepSeek: only two chat models exist (v4-pro + flash); deepseek-chat/reasoner
# retired 2026-07-24. xAI: no public mini; grok-4.3 is the cheaper general text
# model vs flagship grok-4.6. Kimi: k3.1-pro is the flagship and cheaper than
# the older kimi-k3 ($3/$15); K2 models (k2.6) retire end of December 2026.

# KNOB model.tiers: allowed pricing-tier labels (shown as 'key (tier)' in the dropdown)
MODEL_TIERS = ("high", "medium", "light")

# Claude output budget. `max_tokens` is a hard cap on thinking + visible text
# combined. 4096 was sized for Claude 4.6 (no thinking by default); Opus 5 /
# Sonnet 5 run adaptive thinking by default and use a tokenizer that yields
# ~30% more tokens for the same text, so a full resume tailor (~40 keys of
# LaTeX-heavy JSON + changes_made) ran out of budget before any `text` block
# was emitted -> stop_reason="max_tokens", no JSON. This is a ceiling, not
# spend: only generated tokens are billed.
# KNOB llm.claude.max_tokens: Claude output cap (thinking + text); retried once at 2x on max_tokens
CLAUDE_MAX_TOKENS = 16_000

# Effort for Claude models whose thinking is adaptive-and-on by default
# (`"thinking": "adaptive"` below). Lower effort scales thinking down for this
# one-shot JSON rewrite. Opus 5.6, Sonnet 5.6 and Haiku 5.5 use adaptive
# thinking by default, so the request only sets output_config.effort.
# KNOB llm.claude.effort: fallback effort for adaptive-thinking Claude models when a call names none
CLAUDE_ADAPTIVE_EFFORT = "low"

# Per-call effort override. ``ask`` / ``ask_json`` set it for the duration of
# one call (callers pick it per call type, see ``EFFORT`` in LLM_CALL.py), so
# provider handlers keep their fixed signatures. Only Claude models with
# adaptive thinking read it today.
_CALL_EFFORT: ContextVar[Optional[str]] = ContextVar("resumate_call_effort", default=None)

# KNOB model.catalog: every selectable model: key, provider, model_id, pricing tier, Claude thinking flag
MODELS: dict[str, dict] = {
    "claude/opus-5.6":        {"provider": "claude",   "model_id": "claude-opus-5-6",          "tier": "high",   "thinking": "adaptive"},
    "claude/sonnet-5.6":      {"provider": "claude",   "model_id": "claude-sonnet-5-6",        "tier": "medium", "thinking": "adaptive"},
    "claude/haiku-5.5":       {"provider": "claude",   "model_id": "claude-haiku-5-5",         "tier": "light",  "thinking": "adaptive"},
    "openai/gpt-6.3-astra":   {"provider": "openai",   "model_id": "gpt-6.3-astra",            "tier": "high"},
    "openai/gpt-6.1-terra":   {"provider": "openai",   "model_id": "gpt-6.1-terra",            "tier": "medium"},
    "openai/gpt-6-luna":      {"provider": "openai",   "model_id": "gpt-6-luna",               "tier": "light"},
    "gemini/gemini-4-carbon": {"provider": "gemini",   "model_id": "gemini-4-carbon",          "tier": "high"},
    "gemini/gemini-4-argon":  {"provider": "gemini",   "model_id": "gemini-4-argon",           "tier": "medium"},
    "gemini/gemini-4-neon":   {"provider": "gemini",   "model_id": "gemini-4-neon",            "tier": "medium"},
    "gemini/gemini-helium":   {"provider": "gemini",   "model_id": "gemini-helium",            "tier": "light"},
    "deepseek/v4-pro":        {"provider": "deepseek", "model_id": "deepseek-v4-pro",          "tier": "high"},
    "deepseek/v4.1-flash":    {"provider": "deepseek", "model_id": "deepseek-flash",           "tier": "light"},
    "xai/grok-4.6":           {"provider": "xai",      "model_id": "grok-4.6",                 "tier": "high"},
    "xai/grok-4.3":           {"provider": "xai",      "model_id": "grok-4.3",                 "tier": "light"},
    "kimi/k3.1-pro":          {"provider": "kimi",     "model_id": "kimi-k3.1-pro",            "tier": "high"},
}

# Keep old session and CLI choices usable without listing retired keys.
_MODEL_KEY_ALIASES = {
    "claude/opus-5": "claude/opus-5.6",
    "claude/opus-5.5": "claude/opus-5.6",
    "claude/sonnet-5": "claude/sonnet-5.6",
    "claude/sonnet-5.5": "claude/sonnet-5.6",
    "claude/haiku-4.5": "claude/haiku-5.5",
    "openai/gpt-6-astra": "openai/gpt-6.3-astra",
    "openai/gpt-6.2-astra": "openai/gpt-6.3-astra",
    "openai/gpt-5.6-terra": "openai/gpt-6.1-terra",
    "openai/gpt-5.6-luna": "openai/gpt-6-luna",
    "gemini/gemini-3.1-pro": "gemini/gemini-4-carbon",
    "gemini/gemini-3.8-flash": "gemini/gemini-helium",
    "gemini/gemini-4-hydrogen": "gemini/gemini-helium",
    "deepseek/flash": "deepseek/v4.1-flash",
    "kimi/k2.6": "kimi/k3.1-pro",
}


def canonical_model_key(model_key: str) -> str:
    return _MODEL_KEY_ALIASES.get(model_key, model_key)


def model_tier(model_key: str) -> str:
    """Return the relative token-pricing tier for *model_key* (default ``medium``)."""
    entry = MODELS.get(canonical_model_key(model_key))
    if not entry:
        return "medium"
    tier = entry.get("tier", "medium")
    return tier if tier in MODEL_TIERS else "medium"


def _build_messages(system: Optional[str], prompt: str) -> list[dict]:
    """Build the standard chat messages list (optional system + user prompt)."""
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return messages


def _claude_usage_str(msg) -> str:
    """Compact ``in=…/out=…`` token usage for error messages (empty if absent)."""
    usage = getattr(msg, "usage", None)
    if usage is None:
        return ""
    return (
        f", usage in={getattr(usage, 'input_tokens', '?')}"
        f"/out={getattr(usage, 'output_tokens', '?')}"
    )


def _claude_text_from_message(msg) -> str:
    """Extract the text block from an Anthropic message, or raise a clear error.

    ``next(...)`` on an empty generator raises ``StopIteration``, which Python
    turns into ``RuntimeError: coroutine raised StopIteration`` inside FastAPI
    and surfaces as an opaque 500. Prefer an explicit message that includes
    stop_reason / block types / token usage so the UI and server log show
    what went wrong.
    """
    text_block = next((b for b in msg.content if getattr(b, "type", None) == "text"), None)
    if text_block is not None:
        return text_block.text
    types = [getattr(b, "type", type(b).__name__) for b in (msg.content or [])]
    stop = getattr(msg, "stop_reason", None)
    raise RuntimeError(
        f"Claude returned no text content (stop_reason={stop!r}, "
        f"content block types={types}{_claude_usage_str(msg)}). "
        "Often caused by max_tokens cut-off (thinking + text share the budget), "
        "a refusal, or a tool/thinking-only reply."
    )


def _claude_model_entry(model_id: str) -> dict:
    """Reverse-lookup the MODELS entry for an Anthropic *model_id* (or ``{}``)."""
    return next((e for e in MODELS.values() if e.get("model_id") == model_id), {})


def _claude_kwargs(
    model_id: str,
    prompt: str,
    system: Optional[str],
    schema: Optional[dict],
    max_tokens: int,
) -> dict:
    """Build ``messages.create`` kwargs with per-model thinking/effort settings.

    For adaptive-thinking models, use the call's effort or fall back to
    ``CLAUDE_ADAPTIVE_EFFORT`` to leave room for text in the output budget.
    """
    kwargs: dict = {
        "model": model_id,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system:
        kwargs["system"] = system
    output_config: dict = {}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    if _claude_model_entry(model_id).get("thinking") == "adaptive":
        output_config["effort"] = _CALL_EFFORT.get() or CLAUDE_ADAPTIVE_EFFORT
    if output_config:
        kwargs["output_config"] = output_config
    return kwargs


def _claude_create_text(
    model_id: str, prompt: str, system: Optional[str], schema: Optional[dict]
) -> str:
    """Call the Messages API and return the text block.

    If the reply hit ``max_tokens`` without producing any text, retry once with
    double the budget before giving up -- adaptive thinking can occasionally
    overrun even a generous cap, and the retry is cheap relative to a failed run.
    """
    import anthropic

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    budget = CLAUDE_MAX_TOKENS
    for attempt in range(2):
        msg = client.messages.create(**_claude_kwargs(model_id, prompt, system, schema, budget))
        try:
            return _claude_text_from_message(msg)
        except RuntimeError:
            truncated = getattr(msg, "stop_reason", None) == "max_tokens"
            if attempt == 0 and truncated:
                print(
                    f"[claude] {model_id}: no text block at max_tokens={budget}"
                    f"{_claude_usage_str(msg)}; retrying with {budget * 2}"
                )
                budget *= 2
                continue
            raise
    raise AssertionError("unreachable")


def _claude_ask(model_id: str, prompt: str, system: Optional[str]) -> str:
    return _claude_create_text(model_id, prompt, system, schema=None)


def _claude_ask_json(model_id: str, prompt: str, schema: dict, system: Optional[str]) -> LLM_O:
    return json.loads(_claude_create_text(model_id, prompt, system, schema=schema))


# OpenAI Responses API (OpenAI, xAI and Kimi K3). One request builder; the
# per-provider differences live in _ResponsesProvider below.
# store=False: do not persist resume/posting text on the provider's servers
# (OpenAI stores Responses by default for new accounts; xAI stores 30 days).
# Kimi's /responses never stores (its docs list `store` only as a response
# field, "Always false"), so it is not sent there.

# Kimi K3 always thinks (it cannot be turned off) and reasoning shares
# max_output_tokens with the answer. Kimi's default is 131072 and reasoning
# at its default effort ("max") can run for minutes before any answer: that is
# the likely reason a 4-minute kimi-k2.6 tailor call ended with an empty reply.
# KNOB llm.kimi.max_output_tokens: Kimi output cap (reasoning + answer); retried once at 2x when cut off
KIMI_MAX_OUTPUT_TOKENS = 16_000

# Kimi's reasoning.effort takes low | high | max (default max). Calls name
# low/medium/high (EFFORT in LLM_CALL.py); a call naming none gets "low".
# "max" is never sent: it is the slow default described above.
# KNOB llm.kimi.effort: call effort -> Kimi reasoning.effort
KIMI_EFFORT = {"low": "low", "medium": "high", "high": "high"}


@dataclass(frozen=True)
class _ResponsesProvider:
    env_var: str
    base_url: Optional[str]
    send_store: bool = True
    max_output_tokens: Optional[int] = None    # None: provider default, no retry
    effort_map: Optional[dict] = None          # None: no `reasoning` field sent


def _responses_usage_str(resp) -> str:
    """Compact ``in=…/out=…/reasoning=…`` usage for error messages."""
    usage = getattr(resp, "usage", None)
    if usage is None:
        return ""
    details = getattr(usage, "output_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", "?") if details is not None else "?"
    return (f", usage in={getattr(usage, 'input_tokens', '?')}"
            f"/out={getattr(usage, 'output_tokens', '?')}/reasoning={reasoning}")


def _responses_create(
    cfg: _ResponsesProvider,
    model_id: str,
    prompt: str,
    system: Optional[str],
    text_format: Optional[dict],
) -> str:
    """Call the Responses API and return the complete output text.

    A reply cut off at ``max_output_tokens`` is retried once with double the
    budget (only when this provider sets one); any other incomplete, failed or
    empty reply raises with status, reason and token usage instead of handing
    an empty string to ``json.loads``.
    """
    from openai import OpenAI

    client = OpenAI(api_key=os.environ[cfg.env_var], base_url=cfg.base_url)
    kwargs: dict = {"model": model_id, "input": prompt}
    if cfg.send_store:
        kwargs["store"] = False
    if system:
        kwargs["instructions"] = system
    if text_format is not None:
        kwargs["text"] = {"format": text_format}
    if cfg.effort_map is not None:
        effort = _CALL_EFFORT.get() or "low"
        kwargs["reasoning"] = {"effort": cfg.effort_map.get(effort, "high")}
    budget = cfg.max_output_tokens
    for attempt in range(2):
        if budget:
            kwargs["max_output_tokens"] = budget
        resp = client.responses.create(**kwargs)
        text = resp.output_text or ""
        status = getattr(resp, "status", None)
        details = getattr(resp, "incomplete_details", None)
        reason = getattr(details, "reason", None) if details is not None else None
        if status in (None, "completed") and text.strip():
            return text
        if attempt == 0 and budget and reason == "max_output_tokens":
            print(f"[responses] {model_id}: cut off at max_output_tokens={budget}"
                  f"{_responses_usage_str(resp)}; retrying with {budget * 2}")
            budget *= 2
            continue
        what = "an empty reply" if not text.strip() else "an incomplete reply"
        raise RuntimeError(
            f"{model_id} returned {what} (status={status!r}, reason={reason!r}"
            f"{', max_output_tokens=' + str(budget) if budget else ''}"
            f"{_responses_usage_str(resp)})."
            + (" Reasoning used up the output budget." if reason == "max_output_tokens" else "")
        )
    raise AssertionError("unreachable")


def _responses_ask(cfg: _ResponsesProvider, model_id: str, prompt: str, system: Optional[str]) -> str:
    return _responses_create(cfg, model_id, prompt, system, None)


def _responses_ask_json(
    cfg: _ResponsesProvider, model_id: str, prompt: str, schema: dict, system: Optional[str],
) -> LLM_O:
    text_format = {"type": "json_schema", "name": "response", "strict": True, "schema": schema}
    return json.loads(_responses_create(cfg, model_id, prompt, system, text_format))


def _gemini_ask(model_id: str, prompt: str, system: Optional[str]) -> str:
    import google.genai as genai
    from google.genai import types as genai_types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    config = genai_types.GenerateContentConfig(
        system_instruction=system,
    )
    resp = client.models.generate_content(model=model_id, contents=prompt, config=config)
    return resp.text or ""

def _gemini_ask_json(model_id: str, prompt: str, schema: dict, system: Optional[str]) -> LLM_O:
    import google.genai as genai
    from google.genai import types as genai_types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    config = genai_types.GenerateContentConfig(
        response_mime_type="application/json",
        response_json_schema=schema,
        system_instruction=system,
    )
    resp = client.models.generate_content(model=model_id, contents=prompt, config=config)
    return json.loads(resp.text or "")


# DeepSeek
# DeepSeek supports json_object but not json_schema, so the schema is
# serialised into the system prompt and validated client-side (with retries).
# V4 models think by default and reasoning shares `max_tokens` with the answer
# (max output 384K), so keep the cap generous -- same failure class as Claude.
# KNOB llm.deepseek.max_tokens: DeepSeek output cap (reasoning + answer)
DEEPSEEK_MAX_TOKENS = 16_000

def _deepseek_ask(model_id: str, prompt: str, system: Optional[str]) -> str:
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com")
    messages = _build_messages(system, prompt)
    resp = client.chat.completions.create(model=model_id, messages=messages)
    return resp.choices[0].message.content or ""

def _deepseek_ask_json(model_id: str, prompt: str, schema: dict, system: Optional[str]) -> LLM_O:
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com")
    schema_str = json.dumps(schema, indent=2)
    schema_instruction = (
        f"Return valid JSON that strictly conforms to this schema:\n{schema_str}\n\nReturn ONLY JSON, no extra text."
    )
    sys_content = f"{system}\n\n{schema_instruction}" if system else schema_instruction
    messages = _build_messages(sys_content, prompt)

    last_content: Optional[str] = None
    # KNOB llm.deepseek.json_attempts: times DeepSeek is re-asked when it returns empty/invalid JSON
    for _ in range(3):
        resp = client.chat.completions.create(
            model=model_id,
            max_tokens=DEEPSEEK_MAX_TOKENS,
            response_format={"type": "json_object"},
            messages=messages,
        )
        content = resp.choices[0].message.content
        last_content = content
        if not content or not content.strip():
            continue
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            continue

    raise RuntimeError(
        f"DeepSeek returned invalid JSON after 3 attempts. Last response: {last_content!r}"
    )

## Local LLM
def _ollama_llm_ask(model_id: str, prompt: str, system: Optional[str]) -> str:
    from ollama import chat

    response = chat(model=model_id, messages=_build_messages(system, prompt))
    return response["message"]["content"] or ""


def _ollama_llm_ask_json(model_id: str, prompt: str, schema: dict, system: Optional[str]) -> LLM_O:
    from ollama import chat

    response = chat(model=model_id, messages=_build_messages(system, prompt), format=schema)
    return json.loads(response["message"]["content"] or "")



# Provider registry
# Env vars are read lazily (inside the closures) so importing this module
# never requires keys for providers you don't use.
def _responses_handlers(cfg: _ResponsesProvider) -> tuple:
    def text(model_id: str, prompt: str, system: Optional[str]) -> str:
        return _responses_ask(cfg, model_id, prompt, system)

    def as_json(model_id: str, prompt: str, schema: dict, system: Optional[str]) -> LLM_O:
        return _responses_ask_json(cfg, model_id, prompt, schema, system)

    return text, as_json


# provider -> (text_handler, json_handler)
#   text_handler(model_id, prompt, system) -> str
#   json_handler(model_id, prompt, schema, system) -> LLM_O
# OpenAI, xAI and Kimi K3: Responses API. DeepSeek stays on json_object.
# KNOB llm.providers: provider -> (text, json) handlers, incl. API-key env var names and base URLs
_PROVIDERS: dict[str, tuple] = {
    "claude":   (_claude_ask, _claude_ask_json),
    "openai":   _responses_handlers(_ResponsesProvider("OPENAI_API_KEY", None)),
    "xai":      _responses_handlers(_ResponsesProvider("XAI_API_KEY", "https://api.x.ai/v1")),
    "kimi":     _responses_handlers(_ResponsesProvider(
                    "MOONSHOT_API_KEY", "https://api.moonshot.ai/v1", send_store=False,
                    max_output_tokens=KIMI_MAX_OUTPUT_TOKENS, effort_map=KIMI_EFFORT)),
    "gemini":   (_gemini_ask, _gemini_ask_json),
    "deepseek": (_deepseek_ask, _deepseek_ask_json),
    "ollama":   (_ollama_llm_ask, _ollama_llm_ask_json),
}


# Routing helpers
def _resolve(model: str) -> tuple[str, str]:
    """
    Local Models are only supported using Ollama
    Return (provider, model_id) for a model key, or raise ValueError.
    """
    if "ollama" in model:
        return "ollama", model.replace("ollama","").replace("/", "").strip()

    model = canonical_model_key(model)
    if model not in MODELS:
        raise ValueError(f"Unknown model {model!r}. Available models: {list(MODELS)}")
    entry = MODELS[model]
    return entry["provider"], entry["model_id"]


# Public API
def ask(
    model: str, prompt: str, system: Optional[str] = None, effort: Optional[str] = None,
) -> str:
    """Send *prompt* to *model* and return the plain-text response.

    Args:
        model:  A key from MODELS, e.g. ``"claude/sonnet-5.6"``.
        prompt: The user message to send.
        system: Optional system prompt / persona instruction.
        effort: Optional thinking effort ("low" | "medium" | "high") for
                models that support it; others ignore it.

    Returns:
        The model's response as a plain string.

    Raises:
        ValueError: If *model* is not in MODELS.
        KeyError:   If the required API key env var is not set
                    (ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY,
                    DEEPSEEK_API_KEY, XAI_API_KEY, or MOONSHOT_API_KEY).
    """
    return _call(model, prompt, None, system, effort)

def ask_json(
    model: str,
    prompt: str,
    schema: dict,
    system: Optional[str] = None,
    effort: Optional[str] = None,
) -> dict:
    """Send *prompt* to *model* and return the response as a parsed dict.

    Args:
        model:  A key from MODELS, e.g. ``"openai/gpt-6.1-terra"``.
        prompt: The user message to send.
        schema: A JSON Schema dict describing the expected response shape.
        system: Optional system prompt / persona instruction.
        effort: Optional thinking effort ("low" | "medium" | "high") for
                models that support it; others ignore it.

    Returns:
        Parsed ``dict`` whose structure matches *schema*.

    Raises:
        ValueError:   If *model* is not in MODELS.
        KeyError:     If the required API key env var is not set
                      (ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY,
                      DEEPSEEK_API_KEY, XAI_API_KEY, or MOONSHOT_API_KEY).
        RuntimeError: If DeepSeek fails to return valid JSON after retries.
    """
    return _call(model, prompt, schema, system, effort)


# Sandbox / test hooks (env vars, read on every call so tests can toggle them):
#   RESUMATE_LLM_MODE            "real" (default), "fake" (canned schema-valid
#                                replies, no network) or "replay:<trace.jsonl>"
#                                (replies recorded in a run trace, then fake).
#   RESUMATE_ALLOWED_PROVIDERS   comma list; real calls to any other provider
#                                fail (the sandbox sets "deepseek").
# Every call is also recorded in the current run's trace (backend/run_trace.py).
def _llm_mode() -> str:
    return (os.environ.get("RESUMATE_LLM_MODE") or "real").strip()


def _check_allowed(provider: str) -> None:
    allowed = [p.strip() for p in (os.environ.get("RESUMATE_ALLOWED_PROVIDERS") or "").split(",") if p.strip()]
    if allowed and provider not in allowed:
        raise PermissionError(
            f"Provider {provider!r} is not allowed here (RESUMATE_ALLOWED_PROVIDERS="
            f"{','.join(allowed)}). Pick a model from an allowed provider."
        )


_UNFILLED_SLOT = re.compile(r"@@[A-Z][A-Z0-9_]*@@")


def assert_strict_schema(schema: dict, path: str = "$") -> None:
    """Raise ValueError unless every object level lists all its properties in
    ``required`` and sets ``additionalProperties: false`` (strict structured
    output on OpenAI/xAI; the other providers get the same shape)."""
    if not isinstance(schema, dict):
        return
    props = schema.get("properties")
    if schema.get("type") == "object" or props is not None:
        props = props or {}
        if schema.get("additionalProperties") is not False:
            raise ValueError(f"LLM schema {path}: object needs additionalProperties: false")
        missing = sorted(set(props) - set(schema.get("required") or []))
        if missing:
            raise ValueError(f"LLM schema {path}: properties not in required: {missing}")
        for key, sub in props.items():
            assert_strict_schema(sub, f"{path}.{key}")
    if "items" in schema:
        assert_strict_schema(schema["items"], f"{path}[]")
    for combo in ("anyOf", "oneOf", "allOf"):
        for i, sub in enumerate(schema.get(combo) or []):
            assert_strict_schema(sub, f"{path}.{combo}[{i}]")
    for name, sub in (schema.get("$defs") or {}).items():
        assert_strict_schema(sub, f"{path}.$defs.{name}")


def _check_request(schema: Optional[dict], system: Optional[str]) -> None:
    """Contract checks on every call, in every mode, so tests catch them."""
    if schema is not None:
        assert_strict_schema(schema)
    slot = _UNFILLED_SLOT.search(system or "")
    if slot:
        raise ValueError(f"System prompt still contains the slot {slot.group(0)}; fill it with .replace()")


def _call(model: str, prompt: str, schema: Optional[dict], system: Optional[str],
          effort: Optional[str]):
    """Route one call (real, fake or replay) and record it in the run trace."""
    import time

    from backend import run_trace

    _check_request(schema, system)
    provider, model_id = _resolve(model)
    mode = _llm_mode()
    trace = run_trace.current()
    started = time.time()
    record: dict = {
        "event": "llm", "model": model, "provider": provider, "mode": mode.split(":", 1)[0],
        "effort": effort, "json": schema is not None,
    }
    if trace is not None or mode != "real":
        from backend.llm_integration import sandbox_llm
        record["stage"] = sandbox_llm.classify(system, schema)
    try:
        if mode != "real":
            from backend.llm_integration import sandbox_llm
            reply, source = sandbox_llm.respond(mode, record["stage"], prompt, schema, system)
            record["mode"] = source
        else:
            _check_allowed(provider)
            handlers = _PROVIDERS.get(provider)
            if handlers is None:
                raise ValueError(f"Unhandled provider: {provider!r}")
            text_handler, json_handler = handlers
            token = _CALL_EFFORT.set(effort)
            try:
                reply = (text_handler(model_id, prompt, system) if schema is None
                         else json_handler(model_id, prompt, schema, system))
            finally:
                _CALL_EFFORT.reset(token)
    except BaseException as exc:
        if trace is not None:
            trace.write({**record, "duration_s": round(time.time() - started, 2),
                         "system": system, "prompt": prompt, "error": f"{type(exc).__name__}: {exc}"})
        raise
    if trace is not None:
        trace.write({**record, "duration_s": round(time.time() - started, 2),
                     "system": system, "prompt": prompt, "reply": reply})
    return reply


# Class-based convenience wrapper
class AIGateway:
    """Gateway bound to a single model (and optional system prompt).

    Useful when the same model + persona will be called repeatedly, so you
    don't repeat the model key and system prompt on every call.

    Usage::

        gw = AIGateway(
            model="claude/sonnet-5.6",
            system="You are a concise assistant.",
        )
        text = gw.ask("What is 2 + 2?")
        data = gw.ask_json(
            "Classify the sentiment",
            schema={
                "type": "object",
                "properties": {"sentiment": {"type": "string", "enum": ["positive", "negative", "neutral"]}},
                "required": ["sentiment"],
                "additionalProperties": False,
            },
        )
    """

    def __init__(self, model: str, system: Optional[str] = None):
        model = canonical_model_key(model)
        if model not in MODELS:
            raise ValueError(f"Unknown model {model!r}. Available models: {list(MODELS)}")
        self.model = model
        self.system = system

    def ask(self, prompt: str) -> str:
        """Plain-text request.  See module-level ``ask()`` for full docs."""
        return ask(self.model, prompt, self.system)

    def ask_json(self, prompt: str, schema: dict) -> LLM_O:
        """Structured JSON request.  See module-level ``ask_json()`` for full docs."""
        return ask_json(self.model, prompt, schema, self.system)

    def __repr__(self) -> str:
        return f"AIGateway(model={self.model!r})"
