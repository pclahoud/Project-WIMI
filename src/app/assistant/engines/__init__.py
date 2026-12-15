"""Engines: what runs one assistant turn (#1193 Wave 1, the engine seam).

* :mod:`.base` -- the :class:`Engine` protocol and :func:`as_engine`.
* :mod:`.policy` -- :class:`TurnPolicy`, the step count and repetition guard
  every engine applies.
* :mod:`.api` -- :class:`ApiEngine`, WIMI's own loop over an API-key
  provider (``anthropic``, ``openai``, ``local``).
* :mod:`.claude_plan` -- :class:`ClaudePlanEngine`, the student's own Claude
  plan through the Claude Agent SDK (Wave 3). Imported where it is used, not
  here: it is the one engine with a package of its own behind it.
* :mod:`.claude_scripted` -- a scripted stand-in for that SDK, for tests and
  for a test-mode slot; it never starts a program.
* :mod:`.chatgpt_plan` -- :class:`ChatGptPlanEngine`, the student's own
  ChatGPT plan through Codex's app-server (Wave 4), reaching WIMI's tools
  over :mod:`.panel_endpoint`, a panel-scoped HTTP endpoint with the turn
  policy applied in the server. Imported where it is used, like the Claude
  engine.
* :mod:`.codex_scripted` -- a scripted stand-in for that app-server, for
  tests and for a test-mode slot; it calls WIMI's real endpoint and never
  starts Codex.

Imports neither Qt nor ``database``; ``tests/app/test_assistant_engines.py``
reads the imports to keep it so.
"""
from __future__ import annotations

from .policy import (  # noqa: F401 - first: app.assistant.loop imports it
    COUNT_REPLIES, COUNT_TOOL_CALLS, STEP_CAP_REFUSAL, STUCK_RESULT, TurnPolicy,
)
from .base import USAGE_LIMIT, Engine, as_engine, release_engine_state  # noqa: E402
from .api import ApiEngine  # noqa: E402

__all__ = ["ApiEngine", "COUNT_REPLIES", "COUNT_TOOL_CALLS", "Engine",
           "STEP_CAP_REFUSAL", "STUCK_RESULT", "TurnPolicy", "USAGE_LIMIT", "as_engine",
           "release_engine_state"]
