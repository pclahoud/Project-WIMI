"""One turn's step count and repetition guard, for every engine (#1193 Wave 1).

The plan (``docs/planning/ASSISTANT_SUBSCRIPTION_ENGINES_PLAN.md``, *One turn
policy for every engine*): the step cap (#1079, #1095) and the repetition
guard (#1079, :mod:`app.assistant.guard`) moved out of
:func:`app.assistant.loop.run_turn` into this object, so an engine that runs
the turn itself (Waves 3 and 4) can apply the same two rules.

Two calls around each tool call:

* :meth:`TurnPolicy.before_tool` returns a refusal sentence, or ``None`` to
  let the call run. It refuses every call after the guard has ended the
  turn (:data:`STUCK_RESULT`), and, when steps are counted per tool call,
  a call past the cap (:data:`STEP_CAP_REFUSAL`).
* :meth:`TurnPolicy.after_tool` passes the result through the guard and
  returns ``(content, stuck)``, exactly as ``RepetitionGuard.check`` does.

What a *step* is depends on who runs the loop. WIMI's own loop counts one
model reply (:data:`COUNT_REPLIES`, :meth:`TurnPolicy.next_reply`); a server
applying the policy around tool calls, which cannot see the replies, counts
one tool call (:data:`COUNT_TOOL_CALLS`). The owner accepted the difference
(#1193, Q9).

No Qt and no database, like the guard it holds.
"""
from __future__ import annotations

import threading
from typing import Any, Optional, Tuple

from ..guard import RepetitionGuard

__all__ = ["COUNT_REPLIES", "COUNT_TOOL_CALLS", "STEP_CAP_REFUSAL", "STUCK_RESULT",
           "TurnPolicy"]

#: A step is one model reply (WIMI's own loop).
COUNT_REPLIES = "replies"
#: A step is one tool call (a policy applied by the server, #1193 Wave 4).
COUNT_TOOL_CALLS = "tool_calls"

#: The result recorded for the calls left in a reply when the repetition
#: guard ends the turn (#1079): every call needs a result for the next turn.
#: Moved here from ``app.assistant.loop``, which re-exports it.
STUCK_RESULT = ("WIMI ended this turn before this call ran, because the same "
                "step kept repeating.")

#: What a tool call past the cap is answered with when steps are counted per
#: tool call: a hard error telling the model to stop and the student to press
#: Continue (the plan's *One turn policy for every engine*).
STEP_CAP_REFUSAL = (
    "WIMI's step limit for this message ({cap} steps) is reached, so this "
    "tool call did not run. Stop now: tell the student you used your steps "
    "and that they can press Continue to let you carry on.")


class TurnPolicy:
    """The step count and the repetition guard of ONE turn.

    ``step_cap`` is the turn's limit (#1095); ``repeat_stop`` is when the
    guard ends the turn (``None`` its default, ``0`` never; see
    :class:`app.assistant.guard.RepetitionGuard`). ``counts`` is
    :data:`COUNT_REPLIES` or :data:`COUNT_TOOL_CALLS`.

    Thread-safe: a server may call it from more than one worker.
    """

    def __init__(self, step_cap: int, repeat_stop: Optional[int] = None, *,
                 counts: str = COUNT_REPLIES) -> None:
        if counts not in (COUNT_REPLIES, COUNT_TOOL_CALLS):
            raise ValueError(f"unknown step count {counts!r}")
        self.step_cap = int(step_cap)
        self.repeat_stop = repeat_stop
        self.counts = counts
        self.guard = RepetitionGuard(stop_at=repeat_stop)
        self.steps = 0
        self.stuck = False
        #: Set when a call was refused for the cap (tool-call counting only).
        self.capped = False
        self._lock = threading.Lock()

    # -- steps ------------------------------------------------------------

    def next_reply(self) -> bool:
        """Start one more model reply; ``False`` when the cap is used up
        (the count is never moved past it). When steps are tool calls a reply
        counts nothing, and this is ``False`` only once a call was refused
        for the cap."""
        with self._lock:
            if self.counts == COUNT_TOOL_CALLS:
                return not self.capped
            if self.steps >= self.step_cap:
                return False
            self.steps += 1
            return True

    @property
    def cap_message(self) -> str:
        return STEP_CAP_REFUSAL.format(cap=self.step_cap)

    # -- around each tool call ----------------------------------------------

    def before_tool(self, name: str, arguments: Any) -> Optional[str]:
        """``None`` to let the call run, else the sentence it is refused
        with. Counts the call as a step when steps are tool calls."""
        with self._lock:
            if self.stuck:
                return STUCK_RESULT
            if self.counts == COUNT_TOOL_CALLS:
                if self.steps >= self.step_cap:
                    self.capped = True
                    return self.cap_message
                self.steps += 1
            return None

    def after_tool(self, name: str, arguments: Any, content: str) -> Tuple[str, bool]:
        """The result as it is to be recorded (the guard's note added at the
        warning) and whether the turn must end now."""
        with self._lock:
            content, stuck = self.guard.check(name, arguments, content)
            if stuck:
                self.stuck = True
            return content, stuck
