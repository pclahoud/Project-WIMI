"""Model providers for the assistant panel (#984 Wave 6, design item 2).

One protocol (:mod:`.base`), two wire adapters on ``httpx``: Anthropic
Messages (:mod:`.anthropic`) and OpenAI-compatible chat completions
(:mod:`.openai_compat`, hosted or on this computer). :func:`make_provider`
builds one from the three device-local settings and a key.
"""
from __future__ import annotations

from typing import Optional

from .anthropic import AnthropicProvider
from .base import CancelToken, Done, Failure, TextDelta, ToolCall
from .openai_compat import (
    DEFAULT_HOSTED_BASE_URL, DEFAULT_LOCAL_BASE_URL, OpenAICompatibleProvider,
)

__all__ = ["AnthropicProvider", "CancelToken", "Done", "Failure",
           "OpenAICompatibleProvider", "PROVIDER_KINDS", "TextDelta", "ToolCall",
           "PLAN_KINDS", "REASONING_LEVELS", "make_provider", "needs_key"]

#: The kinds the settings store accepts
#: (``database.domains.device_settings.ASSISTANT_PROVIDERS``); a test ties
#: the two together without this module importing ``database``. The last two
#: are the student's own Claude or ChatGPT plan (#1193 Wave 2), run by an
#: engine rather than by a provider here: :func:`make_provider` refuses them.
PROVIDER_KINDS = ("anthropic", "openai", "local", "claude_plan", "chatgpt_plan")

#: The plan kinds: no API key, no endpoint, and the model may be left to the
#: engine's default.
PLAN_KINDS = ("claude_plan", "chatgpt_plan")

#: The reasoning levels Settings -> Assistant offers (#1020), the same tuple
#: as ``database.domains.device_settings.ASSISTANT_REASONING_LEVELS`` (a test
#: ties them). None, "Model's default", is not in it: it sends nothing.
REASONING_LEVELS = ("none", "low", "medium", "high")


def needs_key(kind: str) -> bool:
    """A hosted provider needs the student's key; a local server may not."""
    return kind in ("anthropic", "openai")


def make_provider(kind: str, model: str, *, api_key: Optional[str] = None,
                  endpoint: Optional[str] = None, transport=None,
                  reasoning_effort: Optional[str] = None):
    if kind == "anthropic":
        return AnthropicProvider(api_key or "", model, transport=transport,
                                 reasoning_effort=reasoning_effort)
    if kind == "openai":
        return OpenAICompatibleProvider(
            model, base_url=endpoint or DEFAULT_HOSTED_BASE_URL,
            api_key=api_key, transport=transport,
            reasoning_effort=reasoning_effort)
    if kind == "local":
        return OpenAICompatibleProvider(
            model, base_url=endpoint or DEFAULT_LOCAL_BASE_URL,
            api_key=api_key, local=True, transport=transport,
            reasoning_effort=reasoning_effort)
    raise ValueError(f"unknown provider kind {kind!r}")
