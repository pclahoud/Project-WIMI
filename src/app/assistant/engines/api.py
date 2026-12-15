"""WIMI's own loop over an API-key provider, as an engine (#1193 Wave 1).

:class:`ApiEngine` wraps :func:`app.assistant.loop.run_turn` and a provider
from :func:`app.assistant.providers.make_provider`, with no change in
behaviour: it is what the ``anthropic``, ``openai`` and ``local`` settings
use.

No Qt and no database.
"""
from __future__ import annotations

from typing import Optional

from .base import Emit, OpenTools

__all__ = ["ApiEngine"]


class ApiEngine:
    """One provider, run by WIMI's own bounded loop."""

    def __init__(self, provider):
        self.provider = provider

    @classmethod
    def from_settings(cls, kind: str, model: str, *, api_key: Optional[str] = None,
                      endpoint: Optional[str] = None, transport=None,
                      reasoning_effort: Optional[str] = None) -> "ApiEngine":
        from ..providers import make_provider
        return cls(make_provider(kind, model, api_key=api_key, endpoint=endpoint,
                                 transport=transport, reasoning_effort=reasoning_effort))

    @property
    def kind(self) -> Optional[str]:
        return getattr(self.provider, "kind", None)

    @property
    def model(self) -> Optional[str]:
        return getattr(self.provider, "model", None)

    async def run_turn(self, conversation, *, open_tools: OpenTools, cancel,
                       emit: Emit, system: Optional[str] = None,
                       step_cap: int, repeat_stop: Optional[int] = None):
        # Imported here: app.assistant.loop imports this package's policy.
        from ..loop import run_turn
        call_tool, tools = await open_tools()
        return await run_turn(provider=self.provider, call_tool=call_tool,
                              conversation=conversation, tools=tools, cancel=cancel,
                              emit=emit, system=system, step_cap=step_cap,
                              repeat_stop=repeat_stop)
