"""Provider-agnostic access to the LLM.

The rest of the app never talks to OpenAI or Anthropic directly — it calls
`complete_json()` here. Switching providers is a one-line change in
`config.LLM_PROVIDER`; adding/renaming models is done in `config.LLM_OPTIONS`.

Every call the app makes is a structured-output (JSON-schema) request, so this
module exposes a single primitive:

    complete_json(option, system, user, schema) -> (parsed_dict, usage)

where `option` is one of the dicts from `config.LLM_OPTIONS` and `usage` is
`{"input": int, "output": int, "cost": float}`.
"""
import json
import time

from . import config
from .log import get_logger

log = get_logger("llm_client")


def is_available() -> bool:
    """True if the configured provider has an API key set."""
    if config.LLM_PROVIDER == "anthropic":
        return bool(config.ANTHROPIC_API_KEY)
    return bool(config.OPENAI_API_KEY)  # default provider is openai


def estimate_cost(option: dict, in_tok: int, out_tok: int) -> float:
    """Approximate USD cost from an option's per-1M-token pricing."""
    return in_tok / 1_000_000 * option.get("price_in", 0.0) + \
        out_tok / 1_000_000 * option.get("price_out", 0.0)


def complete_json(
    option: dict,
    system: str,
    user: str,
    schema: dict,
    max_tokens: int = 16000,
    schema_name: str = "result",
) -> tuple[dict, dict]:
    """Run one structured-output completion and return (parsed_json, usage)."""
    t0 = time.perf_counter()
    try:
        if config.LLM_PROVIDER == "anthropic":
            parsed, usage = _anthropic_json(option, system, user, schema, max_tokens)
        else:
            parsed, usage = _openai_json(option, system, user, schema, max_tokens, schema_name)
    except Exception:
        log.exception("completion FAILED model=%s schema=%s after %.1fs",
                      option.get("model"), schema_name, time.perf_counter() - t0)
        raise
    usage["cost"] = estimate_cost(option, usage["input"], usage["output"])
    log.info("completion ok model=%s schema=%s dur=%.1fs tokens=%d/%d cost=$%.4f",
             option.get("model"), schema_name, time.perf_counter() - t0,
             usage["input"], usage["output"], usage["cost"])
    return parsed, usage


# ---------------------------------------------------------------------------
# OpenAI backend
# ---------------------------------------------------------------------------

def _openai_json(option, system, user, schema, max_tokens, schema_name):
    from openai import OpenAI

    client = OpenAI(api_key=config.OPENAI_API_KEY)

    # Base params. Some model families reject certain params (e.g. `max_tokens`
    # vs `max_completion_tokens`, or `reasoning_effort`); we strip and retry on
    # a complaint so the same code works across model types.
    params = {
        "model": option["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": schema, "strict": True},
        },
        "max_completion_tokens": max_tokens,
    }
    if option.get("effort"):
        params["reasoning_effort"] = option["effort"]

    resp = _openai_call_adaptive(client, params)

    text = resp.choices[0].message.content or "{}"
    parsed = json.loads(text)
    u = resp.usage
    return parsed, {
        "input": getattr(u, "prompt_tokens", 0) or 0,
        "output": getattr(u, "completion_tokens", 0) or 0,
    }


# Params we know how to drop if a model rejects them (keyed by a substring that
# tends to appear in the API's error message).
_OPENAI_FALLBACKS = [
    ("max_completion_tokens", "max_tokens"),  # older models want max_tokens
    ("reasoning_effort", None),               # non-reasoning models reject it
]


def _openai_call_adaptive(client, params):
    """Call chat.completions, adapting away params the model doesn't accept."""
    from openai import BadRequestError

    attempt = dict(params)
    last_error = None
    for _ in range(1 + len(_OPENAI_FALLBACKS) + 1):
        try:
            return client.chat.completions.create(**attempt)
        except BadRequestError as exc:
            last_error = exc
            msg = str(exc).lower()
            changed = False
            # max_completion_tokens rejected -> rename to max_tokens.
            if "max_completion_tokens" in msg and "max_completion_tokens" in attempt:
                attempt["max_tokens"] = attempt.pop("max_completion_tokens")
                changed = True
            elif "max_tokens" in msg and "max_tokens" in attempt:
                attempt["max_completion_tokens"] = attempt.pop("max_tokens")
                changed = True
            # reasoning_effort (or temperature) rejected -> drop it.
            for param in ("reasoning_effort", "temperature"):
                if param in msg and param in attempt:
                    attempt.pop(param, None)
                    changed = True
            if not changed:
                raise
    if last_error:
        raise last_error


# ---------------------------------------------------------------------------
# Anthropic backend (kept so the app can switch back with LLM_PROVIDER)
# ---------------------------------------------------------------------------

def _anthropic_json(option, system, user, schema, max_tokens):
    from anthropic import Anthropic

    client = Anthropic(api_key=config.ANTHROPIC_API_KEY)
    model = option["model"]

    output_config = {"format": {"type": "json_schema", "schema": schema}}
    # Claude Haiku rejects `effort`; other Claude models accept it.
    if option.get("effort") and not model.startswith("claude-haiku"):
        output_config["effort"] = option["effort"]

    resp = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user}],
        output_config=output_config,
    )
    text = next(b.text for b in resp.content if b.type == "text")
    u = getattr(resp, "usage", None)

    def g(name):
        return (getattr(u, name, 0) or 0) if u else 0

    return json.loads(text), {
        "input": g("input_tokens") + g("cache_read_input_tokens") + g("cache_creation_input_tokens"),
        "output": g("output_tokens"),
    }
