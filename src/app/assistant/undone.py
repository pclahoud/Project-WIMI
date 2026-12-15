"""What the panel tells the model about changes the student undid (#1128).

The model learns that a change was made from the tool's reply, which says
``applied``. When the student undoes that change from its mark or from the
review list, nothing later in the conversation says so. In the #1117 live
test the assistant went on describing "those 20 entries" after the block
had been undone.

So at Send and Continue the GUI thread reads the status of every proposal
this conversation filed (their ids are in its tool replies,
:meth:`app.assistant.conversation.Conversation.proposal_ids`) and the
system prompt carries one block that names the undone ones
(:func:`undone_note`). The block is worked out again on each Send, so a
reopened conversation gets it as well and nothing extra is saved. This
module touches no database and no Qt object.
"""
from __future__ import annotations

from typing import List

__all__ = ["UNDONE_HEADER", "UNDONE_LIMIT", "undone_note"]

#: The most undone changes named one by one; any more are counted.
UNDONE_LIMIT = 15

UNDONE_HEADER = (
    "The student has undone these changes you made earlier in this "
    "conversation. They are no longer in WIMI, whatever the tool's reply "
    "said at the time. Do not talk about them as if they still exist, and "
    "do not make them again unless the student asks you to:")


def undone_note(names: List[str], limit: int = UNDONE_LIMIT) -> str:
    """The system prompt's block for ``names`` (one sentence per undone
    proposal, oldest first), or ``""`` when there are none."""
    names = [" ".join(str(n).split()) for n in names if str(n).strip()]
    if not names:
        return ""
    lines = [f"- {n}" for n in names[:limit]]
    rest = len(names) - limit
    if rest > 0:
        lines.append(f"- and {rest} more")
    return UNDONE_HEADER + "\n" + "\n".join(lines)
