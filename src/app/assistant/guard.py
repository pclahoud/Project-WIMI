"""The repetition guard: one turn going round the same step (#1079).

Owner, 2026-11-21 (#1079 comment 14666), after a local IQ3_XXS model made 37
``bank_find`` calls on one AMBOSS task and never answered: "is there any way
to help stop local models from getting into loops?" The chosen fix: when the
same step repeats about three times in a turn, the tool result says so and
tells the model to read the page, try something else or ask the student; if
it carries on, the turn ends saying it got stuck.

What counts as "the same step", within ONE turn (a Continue is a new turn
and starts counting again):

* **the same refusal on the same tool**: ``not_found`` or ``no_match`` from
  ``bank_click``, ``bank_type`` or ``bank_scroll`` whatever was asked for,
  and a ``bank_find`` that found nothing (``total`` 0), which is the same
  miss without a refusal;
* **the same call answered the same way**: the same tool, the same arguments
  and the same reply. The reply is part of it on purpose. Reading the page
  after every click (``read_bank_page`` takes no arguments) and pressing
  "Next" on a site whose title never changes are progress, and the owner's
  Opus 5.5 run did 72 reads and 170 clicks on the way to 80 applied
  proposals; only a call that changes nothing, asked again, is a loop.

At :data:`WARN_AT` repeats the result gets :data:`WARN_NOTE` (inside the
JSON reply as ``wimi_note``, so the panel can still draw the row); at
:data:`STOP_AT` (two more) the turn ends ``stuck`` with :data:`STUCK_MESSAGE`.

#1095 (owner, 2026-11-22: "Stop at N (whatever number user wants) or have no
stop at all"): the stop is the student's, Settings, Assistant
(``user_preferences.assistant_repeat_stop``, m055), handed to
:class:`RepetitionGuard` per turn as ``stop_at``. ``None`` is the default of
:data:`STOP_AT`; ``0`` (:data:`NEVER_STOP`) never ends the turn; otherwise a
whole number of 2 or more. The warning comes at ``max(2, stop_at - 2)``
repeats, and at :data:`WARN_AT` when the turn never stops; its words say the
real count (:func:`warn_note`).
No Qt and no database: it reads tool names, arguments and reply text.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional, Tuple

__all__ = ["NEVER_STOP", "RepetitionGuard", "STOP_AT", "STUCK_MESSAGE", "WARN_AT",
           "WARN_NOTE", "warn_at_for", "warn_note"]

WARN_AT = 3
STOP_AT = WARN_AT + 2
#: ``stop_at`` meaning "never end the turn for repeated steps" (#1095).
NEVER_STOP = 0

#: What every warning begins with; :func:`is_noted` looks for it.
_NOTE_START = "WIMI: this is the same step, with the same result, for the "

_ORDINALS = {2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth",
             7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth"}
_COUNTS = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six",
           7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten"}


def _ordinal(n: int) -> str:
    if n in _ORDINALS:
        return _ORDINALS[n]
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def warn_at_for(stop_at: Optional[int]) -> int:
    """The repeat count the warning comes at, for a turn stopping at
    ``stop_at`` (``None`` the default, :data:`NEVER_STOP` never)."""
    if stop_at is None:
        stop_at = STOP_AT
    if stop_at == NEVER_STOP:
        return WARN_AT
    return max(2, stop_at - 2)


def warn_note(stop_at: Optional[int] = None) -> str:
    """The note added to a result at the warning, naming the real count and
    what happens next."""
    if stop_at is None:
        stop_at = STOP_AT
    warn = warn_at_for(stop_at)
    if stop_at == NEVER_STOP:
        after = ("WIMI will not end the turn for this, but each repeat uses one "
                 "of the student's steps.")
    else:
        left = stop_at - warn
        if left <= 0:
            after = "WIMI ends the turn now."
        else:
            after = f"{_COUNTS.get(left, str(left))} more and WIMI ends the turn."
    return (_NOTE_START + f"{_ordinal(warn)} time in this turn. Do not repeat it. "
            "Read the page with read_bank_page, or map it with bank_snapshot and "
            "click by ref, try something different, or stop and ask the student. "
            + after)


#: The default warning (stop at :data:`STOP_AT`): "for the third time ...
#: Two more and WIMI ends the turn."
WARN_NOTE = warn_note()

STUCK_MESSAGE = (
    "I was going round in circles on this page, repeating the same step, so I "
    "stopped. Ask again with more detail, or try a stronger model. Anything I "
    "changed can be undone on the Assistant changes page.")

#: Refusal codes that mean "the thing asked for is not on the page".
MISS_CODES = ("not_found", "no_match")


class RepetitionGuard:
    """Counts one turn's repeated steps. :meth:`check` is called once per tool
    result, in order, and returns ``(content, stuck)``: the content to record
    (with the note added at the warning) and whether the turn must end.

    ``stop_at`` is the student's choice for this turn (#1095): ``None`` for
    :data:`STOP_AT`, :data:`NEVER_STOP` for never."""

    def __init__(self, stop_at: Optional[int] = None) -> None:
        self._counts: Dict[Tuple, int] = {}
        self.stop_at = STOP_AT if stop_at is None else int(stop_at)
        self.warn_at = warn_at_for(self.stop_at)
        self.note = warn_note(self.stop_at)

    def _keys(self, name: str, arguments: Any, content: str):
        keys = []
        try:
            reply = json.loads(content)
        except (TypeError, ValueError):
            reply = None
        if isinstance(reply, dict):
            code = reply.get("code")
            if reply.get("error") and code in MISS_CODES:
                keys.append(("miss", name, code))
            elif name == "bank_find" and not reply.get("error") and not reply.get("total"):
                keys.append(("miss", name, "no_results"))
        try:
            args = json.dumps(arguments or {}, sort_keys=True, default=str)
        except (TypeError, ValueError):
            args = repr(arguments)
        keys.append(("same", name, args, content))
        return keys

    def check(self, name: str, arguments: Any, content: str) -> Tuple[str, bool]:
        worst = 0
        for key in self._keys(name, arguments, content):
            self._counts[key] = self._counts.get(key, 0) + 1
            worst = max(worst, self._counts[key])
        if worst == self.warn_at:
            content = _with_note(content, self.note)
        stuck = self.stop_at != NEVER_STOP and worst >= self.stop_at
        return content, stuck


def _with_note(content: str, note: str) -> str:
    try:
        reply = json.loads(content)
    except (TypeError, ValueError):
        reply = None
    if isinstance(reply, dict):
        reply["wimi_note"] = note
        return json.dumps(reply, indent=2, ensure_ascii=False)
    return f"{content}\n\n{note}"


def is_noted(content: Optional[str]) -> bool:
    """Whether a warning (:func:`warn_note`, any count) is in ``content``
    (tests)."""
    return bool(content) and _NOTE_START in content
