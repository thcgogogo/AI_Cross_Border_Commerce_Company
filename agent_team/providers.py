"""
providers.py — One router that reaches EVERY model the catalog lists.

The team is multi-provider, but the rest of the app never has to care. This file
exposes a `ModelRouter` with the SAME interface as llm.LLMClient (`complete()`,
`complete_with_tools()`, a `.cost_listener` attribute), so the Orchestrator can
swap one for the other with no other changes. The router just looks at
`config.provider_for(model)` and dispatches:

  - Anthropic models  -> the official Anthropic SDK (llm.LLMClient) — the native,
                         fully-featured path (web search, file tools, thinking…).
  - Everything else   -> ONE OpenAI-compatible adapter (`_openai_chat`). OpenAI,
                         Google Gemini, xAI, DeepSeek, Qwen, MiniMax and Moonshot
                         all speak the OpenAI Chat Completions API, so a single
                         adapter pointed at the right base_url + key covers them all.

It also exposes `gateway_chat()` — the same dispatch, but taking a raw
OpenAI-style `messages` list — which powers Fusion in app.py.

SECURITY: provider keys come from environment variables (put them in .env), or from
the account a call is made for (`own_keys`; model_keys.py stores those). This module
never writes one to disk, never logs one and never returns one to a browser. A model
whose key is absent fails with a clear "add KEY to .env" message instead of silently
doing nothing.
"""

import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar

from . import config
from .llm import (LLMClient, LLMError, WEB_SEARCH_TOOL, _serialize_blocks,  # noqa: F401
                  _text_of, _count_tokens)


class ProviderKeyMissing(LLMError):
    """Raised when a model's provider key is not present in the environment."""


_REQUEST_DEADLINE = ContextVar("fusion_request_deadline", default=None)


@contextmanager
def request_deadline(deadline):
    token = _REQUEST_DEADLINE.set(deadline)
    try:
        yield
    finally:
        _REQUEST_DEADLINE.reset(token)


# One account's own keys, {provider id: (key, base URL)}, for the calls made on its behalf.
_OWN_KEYS = ContextVar("own_model_keys", default=None)


@contextmanager
def own_keys(keys):
    """Inside, these keys go before the server's, each with its own address. A background
    thread starts without them: open this again there."""
    token = _OWN_KEYS.set(keys)
    try:
        yield
    finally:
        _OWN_KEYS.reset(token)


def own_providers():
    """The providers the current account has its own key for."""
    return set(_OWN_KEYS.get() or {})


def _request_options():
    deadline = _REQUEST_DEADLINE.get()
    if deadline is None:
        return {}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise LLMError("Step deadline exceeded")
    return {"timeout": remaining, "max_retries": 0}


# ---------------------------------------------------------------------------
# Provider lookup + key handling
# ---------------------------------------------------------------------------
def _provider_cfg(model_id):
    """(provider_id, provider_dict) for a model id."""
    pid = config.provider_for(model_id)
    return pid, config.PROVIDERS.get(pid, {})


# Some reasoning models (e.g. MiniMax-M3) emit their chain-of-thought INLINE as a
# leading <think>…</think> block in `content` rather than a separate reasoning_content
# field. Strip a block at the very start so the agent's real answer isn't prefixed with
# raw reasoning (which would pollute deliverables / break SOURCES_JSON parsing). Only a
# leading, closed block is removed — genuine later mentions of the tag are left intact.
_THINK_RE = re.compile(r"\A\s*<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)


def _strip_reasoning(text):
    if not text:
        return text
    return _THINK_RE.sub("", text, count=1).strip()


def server_key(pid):
    """A provider's API key from the environment, cleaned — or None if absent.

    Strips the whitespace/quotes a key often picks up when pasted into .env."""
    env = config.PROVIDERS.get(pid, {}).get("env_key")
    raw = os.environ.get(env, "") if env else ""
    return (raw or "").strip().strip('"').strip("'").strip() or None


def hide_keys(text):
    """`text` without any key a call could have used: a provider's error can quote one."""
    keys = [own[0] for own in (_OWN_KEYS.get() or {}).values()]
    for key in keys + [server_key(pid) for pid in config.PROVIDERS]:
        if key and len(key) >= 8:
            text = text.replace(key, "[已隐藏]")
    return text


def _base_url(pid):
    own = (_OWN_KEYS.get() or {}).get(pid)
    return own[1] if own else config.provider_base_url(pid)


def provider_key(model_id):
    """The key a call to this model uses: the account's own (`own_keys`), else the server's.

    We return None (not "") so callers can do a simple truthiness check."""
    pid = config.provider_for(model_id)
    own = (_OWN_KEYS.get() or {}).get(pid)
    cleaned = own[0] if own else server_key(pid)
    # Ollama's local server ignores the API key; return a placeholder when unset so the
    # OpenAI-compatible adapter doesn't raise ProviderKeyMissing (loopback, no real secret).
    # This does NOT weaken the missing-key behaviour for any real provider.
    if not cleaned and pid == "ollama":
        return "ollama-local"
    return cleaned or None


def model_available(model_id):
    """True if this model can actually run right now (its provider key is set)."""
    return provider_key(model_id) is not None


def _missing_key_message(model_id):
    pid, p = _provider_cfg(model_id)
    label = p.get("label", pid)
    env = p.get("env_key", "the provider key")
    return (f"{label} model '{model_id}' needs {env} in your .env to run. "
            f"Add it and try again — nothing else changes.")


# ---------------------------------------------------------------------------
# OpenAI-compatible adapter (OpenAI, Google, xAI, DeepSeek, Qwen, MiniMax, Moonshot)
# ---------------------------------------------------------------------------
def _qwen_options(model_id, web_search):
    """What Alibaba takes beyond the OpenAI parameters: its web search, and answering at once."""
    body = {}
    if web_search and config.provider_for(model_id) == "qwen":
        body["enable_search"] = True
    if model_id in config.MODELS_TOLD_NOT_TO_THINK:
        body["enable_thinking"] = False
    return {"extra_body": body} if body else {}


def _openai_chat(model_id, messages, max_tokens, max_retries=3, web_search=False):
    """Call a non-Anthropic, OpenAI-compatible provider and return a result dict.

    Returns {"text", "input_tokens", "output_tokens"}. Raises ProviderKeyMissing
    if the provider key is absent, or LLMError on an API failure. Uses the official
    `openai` SDK pointed at the provider's base_url (per config.PROVIDERS). With
    web_search=True on a DashScope (Qwen) model, flips on DashScope's `enable_search`
    so the model can browse the live web; ignored for providers without a switch."""
    pid, p = _provider_cfg(model_id)
    key = provider_key(model_id)
    if not key:
        raise ProviderKeyMissing(_missing_key_message(model_id))

    try:
        import openai
    except ImportError:
        raise LLMError(
            "The 'openai' package is required to call non-Anthropic models. "
            "Install it in this app's virtual environment: pip install openai"
        )

    client = openai.OpenAI(
        api_key=key,
        base_url=_base_url(pid),
        **(_request_options() or {"timeout": 120.0, "max_retries": max_retries}),
    )
    kwargs = {"model": model_id, "messages": messages, "max_tokens": max_tokens,
              **_qwen_options(model_id, web_search)}
    try:
        resp = client.chat.completions.create(**kwargs)
    except openai.BadRequestError as e:
        # Some newer models reject `max_tokens` and require `max_completion_tokens`.
        if "max_tokens" in str(e) or "max_completion_tokens" in str(e):
            kwargs.pop("max_tokens", None)
            kwargs["max_completion_tokens"] = max_tokens
            try:
                resp = client.chat.completions.create(**kwargs)
            except openai.OpenAIError as e2:
                raise LLMError(f"{p.get('label', pid)} API error: {e2}")
        else:
            raise LLMError(f"{p.get('label', pid)} API error: {e}")
    except openai.OpenAIError as e:
        raise LLMError(f"{p.get('label', pid)} API error: {e}")

    choice = (resp.choices or [None])[0]
    msg = getattr(choice, "message", None) if choice else None
    text = _strip_reasoning(((getattr(msg, "content", "") if msg else "") or "").strip())
    usage = getattr(resp, "usage", None)
    return {
        "text": text or "(The model returned no text.)",
        "stop_reason": getattr(choice, "finish_reason", None),
        "input_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
    }


# ---------------------------------------------------------------------------
# Anthropic adapter for the gateway (raw messages -> Claude)
# ---------------------------------------------------------------------------
def _anthropic_image_block(url):
    """An Anthropic image content block from an OpenAI image_url. Handles a base64 data URL
    (data:<media_type>;base64,<data>) and a plain http(s) URL. Returns None if unusable."""
    if not url:
        return None
    if url.startswith("data:"):
        try:
            header, data = url.split(",", 1)
            media_type = header[5:].split(";")[0] or "image/png"   # strip leading 'data:'
        except ValueError:
            return None
        return {"type": "image",
                "source": {"type": "base64", "media_type": media_type, "data": data}}
    if url.startswith("http://") or url.startswith("https://"):
        return {"type": "image", "source": {"type": "url", "url": url}}
    return None


def _anthropic_blocks(parts):
    """Convert OpenAI content-parts (text + image_url) to Anthropic content blocks, KEEPING
    images (the gateway's vision path). Returns a blocks list, or '' if nothing usable."""
    blocks = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            if part.get("text"):
                blocks.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            url = (part.get("image_url") or {}).get("url", "") if isinstance(
                part.get("image_url"), dict) else ""
            block = _anthropic_image_block(url)
            if block:
                blocks.append(block)
    return blocks or ""


def _anthropic_chat(model_id, messages, max_tokens, web_search=False):
    """Call Claude with an OpenAI-style `messages` list (used by the gateway).

    Splits out system messages, maps the rest to Anthropic's user/assistant
    turns, streams the response, and returns {"text", "input_tokens",
    "output_tokens"} using the real usage the API reports. With web_search=True,
    adds Claude's native web-search tool and resumes the turn while a search is
    still running (stop_reason='pause_turn')."""
    import anthropic

    key = provider_key(model_id)  # reads ANTHROPIC_API_KEY for the anthropic provider
    if not key:
        raise ProviderKeyMissing(_missing_key_message(model_id))

    # Separate the system prompt(s) from the conversational turns.
    system_parts, convo = [], []
    for m in messages or []:
        role = (m.get("role") or "user").strip()
        content = m.get("content") or ""
        if role == "system":
            # System can't carry images — flatten any parts to plain text.
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            if content:
                system_parts.append(content)
            continue
        if isinstance(content, list):  # OpenAI content-parts -> Anthropic blocks (keep images)
            content = _anthropic_blocks(content)
        convo.append({"role": "assistant" if role == "assistant" else "user",
                      "content": content})
    if not convo:
        convo = [{"role": "user", "content": ""}]

    client = anthropic.Anthropic(api_key=key, **_request_options())
    kwargs = dict(model=model_id, max_tokens=max_tokens, messages=convo)
    if system_parts:
        kwargs["system"] = "\n\n".join(system_parts)
    if model_id in config.MODELS_WITH_ADAPTIVE_THINKING:
        kwargs["extra_body"] = {"thinking": {"type": "adaptive"}}
    if web_search:
        kwargs["tools"] = [WEB_SEARCH_TOOL]

    final, in_tok, out_tok = None, 0, 0
    for _ in range(6):   # cap web-search 'pause_turn' resumes
        options = _request_options()
        if options:
            kwargs["timeout"] = options["timeout"]
        try:
            with client.messages.stream(**kwargs) as stream:
                final = stream.get_final_message()
        except anthropic.APIStatusError as e:
            raise LLMError(f"Claude API error ({getattr(e, 'status_code', '?')}): {e}")
        except anthropic.AnthropicError as e:
            raise LLMError(f"Claude API error: {e}")
        usage = getattr(final, "usage", None)
        in_tok += int(getattr(usage, "input_tokens", 0) or 0)
        out_tok += int(getattr(usage, "output_tokens", 0) or 0)
        if getattr(final, "stop_reason", None) != "pause_turn":
            break
        # A web search is still running — hand the partial turn back to resume it.
        convo.append({"role": "assistant",
                      "content": _serialize_blocks(getattr(final, "content", []) or [])})
        kwargs["messages"] = convo

    return {"text": _text_of(final), "input_tokens": in_tok, "output_tokens": out_tok,
            "stop_reason": getattr(final, "stop_reason", None)}


def gateway_chat(model_id, messages, max_tokens=1024, web_search=False):
    """Route a raw OpenAI-style chat request to the right provider.

    Returns {"text", "input_tokens", "output_tokens", "model", "provider"}.
    With web_search=True, providers that support live search use it (Claude's native
    tool / Qwen's enable_search); others ignore the flag and answer normally.
    This is the single entry point the unified-API gateway (/v1/chat/completions)
    calls once it has authenticated the customer and checked model access."""
    provider = config.provider_for(model_id)
    if provider == "anthropic":
        result = _anthropic_chat(model_id, messages, max_tokens, web_search=web_search)
    else:
        result = _openai_chat(model_id, messages, max_tokens, web_search=web_search)
    return {**result, "model": model_id, "provider": provider}


# ---------------------------------------------------------------------------
# Tool-use loop for the gateway (Fusion R5 "agent mode": let a model call the
# deliverables file builders). The deliverables specs are in Anthropic format
# {name, description, input_schema}; we translate to OpenAI's tools shape for the
# OpenAI-compatible providers (Claude uses them natively).
# ---------------------------------------------------------------------------
def _anthropic_to_openai_tools(tool_specs):
    return [{"type": "function",
             "function": {"name": t["name"], "description": t.get("description", ""),
                          "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}
            for t in (tool_specs or [])]


def _openai_chat_with_tools(model_id, messages, tool_specs, executor, max_tokens,
                            max_retries=3, max_iterations=8, web_search=False):
    """An OpenAI-compatible function-calling loop so a NON-Anthropic model (DeepSeek, Qwen,
    MiniMax, Kimi…) can call tools — e.g. the deliverables file builders. `executor(name,
    args) -> str` runs the tool and returns a short result string. With web_search=True on
    a Qwen model, also flips on DashScope's enable_search so the model can browse the live
    web WHILE it calls tools; ignored for providers without a switch. Returns {text,
    input_tokens, output_tokens}."""
    pid, p = _provider_cfg(model_id)
    key = provider_key(model_id)
    if not key:
        raise ProviderKeyMissing(_missing_key_message(model_id))
    import openai
    client = openai.OpenAI(api_key=key, base_url=_base_url(pid),
                           timeout=120.0, max_retries=max_retries)
    tools = _anthropic_to_openai_tools(tool_specs)
    extra = _qwen_options(model_id, web_search)
    msgs, texts, in_tok, out_tok = list(messages), [], 0, 0
    for _ in range(max_iterations):
        try:
            resp = client.chat.completions.create(model=model_id, messages=msgs,
                                                  tools=tools, max_tokens=max_tokens, **extra)
        except openai.OpenAIError as e:
            raise LLMError(f"{p.get('label', pid)} API error: {e}")
        usage = getattr(resp, "usage", None)
        in_tok += int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok += int(getattr(usage, "completion_tokens", 0) or 0)
        msg = getattr((resp.choices or [None])[0], "message", None)
        if msg is None:
            break
        content = _strip_reasoning((getattr(msg, "content", "") or "").strip())
        if content:
            texts.append(content)
        tool_calls = getattr(msg, "tool_calls", None)
        if not tool_calls:
            break
        msgs.append({"role": "assistant", "content": getattr(msg, "content", "") or "",
                     "tool_calls": [{"id": tc.id, "type": "function",
                                     "function": {"name": tc.function.name,
                                                  "arguments": tc.function.arguments}}
                                    for tc in tool_calls]})
        for tc in tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except (ValueError, TypeError):
                args = {}
            try:
                result = executor(tc.function.name, args)
            except Exception as e:  # noqa: BLE001 — surface tool errors to the model
                result = f"Tool error: {type(e).__name__}: {e}"
            msgs.append({"role": "tool", "tool_call_id": tc.id, "content": str(result)})
    return {"text": "\n".join(texts) or "(完成。)", "input_tokens": in_tok, "output_tokens": out_tok}


def _anthropic_chat_with_tools(model_id, messages, tool_specs, executor, max_tokens,
                               max_iterations=8):
    """Claude's native tool-use loop over an OpenAI-style `messages` list (the gateway's
    agent path). Same return shape as _openai_chat_with_tools."""
    import anthropic
    key = provider_key(model_id)
    if not key:
        raise ProviderKeyMissing(_missing_key_message(model_id))
    system_parts, convo = [], []
    for m in messages or []:
        role = (m.get("role") or "user").strip()
        content = m.get("content") or ""
        if role == "system":
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            if content:
                system_parts.append(content)
            continue
        if isinstance(content, list):
            content = _anthropic_blocks(content)
        convo.append({"role": "assistant" if role == "assistant" else "user", "content": content})
    if not convo:
        convo = [{"role": "user", "content": ""}]

    client = anthropic.Anthropic(api_key=key)
    texts, in_tok, out_tok = [], 0, 0
    for _ in range(max_iterations):
        kwargs = dict(model=model_id, max_tokens=max_tokens, messages=convo, tools=tool_specs)
        if system_parts:
            kwargs["system"] = "\n\n".join(system_parts)
        try:
            with client.messages.stream(**kwargs) as stream:
                final = stream.get_final_message()
        except anthropic.AnthropicError as e:
            raise LLMError(f"Claude API error: {e}")
        usage = getattr(final, "usage", None)
        in_tok += int(getattr(usage, "input_tokens", 0) or 0)
        out_tok += int(getattr(usage, "output_tokens", 0) or 0)
        blocks = getattr(final, "content", []) or []
        texts += [b.text for b in blocks if getattr(b, "type", None) == "text"]
        tool_uses = [b for b in blocks if getattr(b, "type", None) == "tool_use"]
        if getattr(final, "stop_reason", None) != "tool_use" or not tool_uses:
            break
        convo.append({"role": "assistant", "content": _serialize_blocks(blocks)})
        results = []
        for tu in tool_uses:
            try:
                result = executor(tu.name, tu.input or {})
            except Exception as e:  # noqa: BLE001
                result = f"Tool error: {type(e).__name__}: {e}"
            results.append({"type": "tool_result", "tool_use_id": tu.id, "content": str(result)})
        convo.append({"role": "user", "content": results})
    return {"text": "\n".join(texts) or "(完成。)", "input_tokens": in_tok, "output_tokens": out_tok}


def gateway_chat_with_tools(model_id, messages, tool_specs, executor, max_tokens=2048,
                            max_iterations=8):
    """Run a tool-use loop for `model_id` (Claude native / OpenAI-compatible), returning
    {text, input_tokens, output_tokens, model, provider}. `executor(name, args) -> str`."""
    provider = config.provider_for(model_id)
    if provider == "anthropic":
        result = _anthropic_chat_with_tools(model_id, messages, tool_specs, executor,
                                            max_tokens, max_iterations=max_iterations)
    else:
        result = _openai_chat_with_tools(model_id, messages, tool_specs, executor, max_tokens,
                                         max_iterations=max_iterations)
    return {**result, "model": model_id, "provider": provider}


# ---------------------------------------------------------------------------
# ModelRouter — a drop-in replacement for LLMClient that spans every provider
# ---------------------------------------------------------------------------
class ModelRouter:
    """Same surface as llm.LLMClient, but routes each call by the model's provider.

    The Orchestrator builds ONE of these and hands it to every Agent. Anthropic
    models get the full native experience (thinking, effort, web search, file
    tools); other providers run through the OpenAI-compatible adapter, which
    returns plain text. The optional cost_listener sees every call on both
    paths."""

    def __init__(self, api_key=None, cost_listener=None):
        self.cost_listener = cost_listener  # callback(model, input_tokens, output_tokens)
        # The Anthropic client is built LAZILY — only when a call actually routes to
        # an Anthropic model. This lets a fully-domestic team (TEAM_MODEL_PRESET=
        # domestic, every model on DeepSeek/Qwen) run with NO ANTHROPIC_API_KEY: the
        # router constructs fine and LLMClient (which requires the key) is never
        # built. We stash the constructor args and memoize the client on first use.
        self._api_key = api_key
        self._anthropic_obj = None
        # Mirrors LLMClient.last_stop_reason ("max_tokens" == the answer was cut
        # off at the output ceiling). None on the OpenAI-compatible path, which
        # doesn't surface a finish reason.
        self.last_stop_reason = None

    def _anthropic_client(self):
        """The native Anthropic LLMClient, built on first use and reused thereafter.

        Raises LLMError (no ANTHROPIC_API_KEY) only if something actually routes to
        an Anthropic model without a key — never just from constructing the router."""
        if self._anthropic_obj is None:
            self._anthropic_obj = LLMClient(
                api_key=self._api_key, cost_listener=self.cost_listener)
        return self._anthropic_obj

    # -- mirror LLMClient.complete -----------------------------------------
    def complete(self, system_prompt, user_content, model=config.OPUS, effort="high",
                 max_tokens=8000, max_retries=3, web_search=False):
        if config.provider_for(model) == "anthropic":
            anthropic_client = self._anthropic_client()
            text = anthropic_client.complete(
                system_prompt, user_content, model=model, effort=effort,
                max_tokens=max_tokens, max_retries=max_retries,
                web_search=web_search,
            )
            self.last_stop_reason = anthropic_client.last_stop_reason
            return text
        # Non-Anthropic path: a single OpenAI-compatible chat call.
        self.last_stop_reason = None
        messages = [{"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}]
        # web_search only reaches the provider where it's actually wired: Qwen flips on
        # DashScope's enable_search (in _openai_chat). Other OpenAI-compatible providers
        # (Kimi/DeepSeek/…) have NO search switch here and silently ignore the flag —
        # config.effective_model() is the safety net that keeps requires_web_search agents
        # on a search-capable model (Qwen/Anthropic) so they never land here blind.
        result = _openai_chat(model, messages, max_tokens, max_retries=max_retries,
                              web_search=web_search)
        inp, out = result["input_tokens"], result["output_tokens"]
        if self.cost_listener:
            self.cost_listener(model, inp, out)
        return result["text"]

    # -- mirror LLMClient.complete_with_tools ------------------------------
    def complete_with_tools(self, system_prompt, user_content, tool_specs, tool_executor,
                            model=config.OPUS, effort="high", max_tokens=12000,
                            max_retries=3, max_iterations=12,
                            web_search=False):
        if config.provider_for(model) == "anthropic":
            anthropic_client = self._anthropic_client()
            text = anthropic_client.complete_with_tools(
                system_prompt, user_content, tool_specs, tool_executor, model=model,
                effort=effort, max_tokens=max_tokens, max_retries=max_retries,
                max_iterations=max_iterations, web_search=web_search,
            )
            self.last_stop_reason = anthropic_client.last_stop_reason
            return text
        # Non-Anthropic: run the OpenAI-compatible tool loop so the model can actually CALL
        # the file builders (it used to degrade to a text-only completion). web_search is
        # forwarded too — on Qwen it flips DashScope's enable_search so an agent with BOTH
        # file tools and web_search (e.g. the data analyst) can browse the live web here.
        self.last_stop_reason = None
        messages = [{"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}]
        result = _openai_chat_with_tools(model, messages, tool_specs, tool_executor,
                                         max_tokens, max_retries=max_retries, web_search=web_search,
                                         max_iterations=max_iterations)
        inp, out = result["input_tokens"], result["output_tokens"]
        if self.cost_listener:
            self.cost_listener(model, inp, out)
        return result["text"]
