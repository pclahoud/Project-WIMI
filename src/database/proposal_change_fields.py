"""What one assistant change changed, field by field (#1193 Wave 10).

The assistant panel lists a turn's changes at its end, each with what it
changed, before and after. Every operation already says what it does
through its ``describe(db, payload)``: a card of ``{key, label, value}``
fields in the student's words, with the names of subjects, error types and
exams rather than their ids. An operation that changes a row also keeps,
in ``before_json``, the values it replaced (``capture``).

So the before and after are both read through ``describe``, the
operation's own wording, and no second formatter per operation exists:

* **after** is the card for the payload that was applied;
* **before** is the card for the same payload with each replaced value
  (from ``before_json``, or its ``values`` when the operation keeps them
  there, as a plan does) put back in place of the new one;
* a field is listed when the two differ. The ``now_*`` fields, which an
  update's card reads off the state NOW (after the change, so the after
  again), the rich text previews and the "Will be saved as" line are left
  out.

A change that made something new (``before_json`` is null) lists the new
thing's fields with no before (``before`` is ``None``). A change whose
operation keeps no value to put back lists its fields the same way. A
field's value is plain text: a list joined with commas, a yes or no, rich
text with its markup taken out. Nothing here writes, and a card that cannot
be drawn any more (its target is gone) gives no fields rather than an
error.

A plain module rather than part of a mixin, so ``ProposalsMixin`` imports
it and mixins still never import each other.
"""
from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, List, Optional

from . import proposal_ops

__all__ = ["change_fields", "field_text", "MAX_VALUE_CHARS"]

#: The longest a value is shown in the panel; the rest is cut with "...".
#: The Assistant changes page still shows the whole change.
MAX_VALUE_CHARS = 400

#: Card fields that describe the outcome or say the same thing again.
_SKIPPED_KEYS = {"saved_as"}

_TAG = re.compile(r"<[^>]+>")
_BLOCK_END = re.compile(r"</(p|div|li|h[1-6])\s*>|<br\s*/?>", re.IGNORECASE)
_SPACE = re.compile(r"\s+")
_LABEL_SUFFIXES = (" (proposed)", " proposed", " (now)", " now")


def _loads(text):
    try:
        return json.loads(text) if text else None
    except (TypeError, ValueError):
        return None


def field_text(value: Any, kind: str = "text") -> str:
    """A card value as plain text the panel draws with ``textContent``."""
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "Yes" if value else "No"
    elif isinstance(value, (list, tuple)):
        text = ", ".join(field_text(v) for v in value if v not in (None, ""))
    elif isinstance(value, dict):
        text = ", ".join(f"{k}: {field_text(v)}" for k, v in value.items())
    else:
        text = str(value)
    if kind == "rich" or "<" in text:
        text = _BLOCK_END.sub(" ", text)
        text = html.unescape(_TAG.sub("", text))
    text = _SPACE.sub(" ", text).strip()
    if len(text) > MAX_VALUE_CHARS:
        text = text[:MAX_VALUE_CHARS - 1].rstrip() + "…"
    return text


def _label(label: Any) -> str:
    text = str(label or "").strip()
    # "Explanation. Your words, as given to the assistant. Check them." is
    # the card's warning for the student to read before accepting; here,
    # after the change, the field's name is enough.
    if ". " in text:
        text = text.split(". ", 1)[0]
    for suffix in _LABEL_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    if text.startswith("New ") and len(text) > 4:
        text = text[4].upper() + text[5:]
    return text


def _shown(field: Dict[str, Any]) -> bool:
    key = str(field.get("key") or "")
    return not (key.startswith("now_") or key == "now" or key.endswith("_preview")
                or key in _SKIPPED_KEYS)


def _replaced_values(before: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(before, dict):
        return None
    values = before.get("values")
    return values if isinstance(values, dict) else before


def _card(op, db, payload) -> List[Dict[str, Any]]:
    try:
        described = op.describe(db, payload)
    except Exception:  # noqa: BLE001 - its target is gone: nothing to draw
        return []
    return [f for f in (described or {}).get("fields") or []
            if isinstance(f, dict) and _shown(f)]


def change_fields(db, row: Dict[str, Any]) -> Dict[str, Any]:
    """``{"new": bool, "fields": [{"key", "label", "before", "after"}]}``
    for one ``assistant_proposals`` row. ``before`` is ``None`` when there
    was nothing before (a new thing) or nothing kept to show."""
    try:
        op = proposal_ops.get(row["op"])
    except proposal_ops.UnknownOperation:
        return {"new": False, "fields": []}
    payload = _loads(row.get("payload_json")) or {}
    before = _loads(row.get("before_json"))
    after_card = _card(op, db, payload)
    replaced = _replaced_values(before)
    swapped = {k: replaced[k] for k in payload
               if replaced is not None and k in replaced}
    fields: List[Dict[str, Any]] = []
    if swapped:
        before_card = {f["key"]: f for f in _card(op, db, {**payload, **swapped})}
        for f in after_card:
            kind = f.get("kind") or "text"
            after = field_text(f.get("value"), kind)
            was = before_card.get(f["key"])
            was_text = field_text(was.get("value"), kind) if was is not None else ""
            if was is not None and was_text == after:
                continue
            fields.append({"key": f["key"], "label": _label(f.get("label")),
                           "before": was_text, "after": after})
        return {"new": False, "fields": fields}
    for f in after_card:
        after = field_text(f.get("value"), f.get("kind") or "text")
        if not after:
            continue
        fields.append({"key": f["key"], "label": _label(f.get("label")),
                       "before": None, "after": after})
    return {"new": before is None, "fields": fields}
