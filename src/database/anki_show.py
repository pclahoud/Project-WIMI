"""Where *Show in Anki* points for one assistant change (#1203 Wave 6).

Plan: ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design 4* ("*Show in Anki*
(``guiBrowse`` with ``nid:<id>`` or ``cid:<id>``; Q15)") and *Design 2* (a
change a crash left unsettled is ``failed`` with "Check it in Anki", and its
card offers *Show in Anki*).

:func:`show_in_anki_query` is pure: it reads the operation's name, the
row's status, its payload and its stored result, and answers the Anki
search the Assistant changes page hands Anki's own browser, or ``None`` when
there is nothing left in Anki to show. The page draws the button only when
there is a query (#174: no control that cannot work); the bridge builds the
query again from the row when it is pressed, so the page never sends a
search of its own.

What it searches for, by what the change is about:

* cards (suspend, unsuspend, move, reset, set due, relearn, set ease):
  ``cid:`` the cards the change named;
* notes (add, change, tag, add an image, delete): ``nid:`` the notes; an
  added note only once it exists (applied), from the result;
* a deck (create, rename, delete, its options): ``deck:"name"``, the new
  name once a rename is made;
* a note type (create, change, remove a part, delete): ``note:"name"``.

Nothing is offered for a deletion that was made (the thing is gone), for a
creation that is not made or was undone, for a media file (Anki's browser
does not search files), for a rejected change, or for WIMI's own relevance
verdict (``anki.set_card_verdict``, a WIMI change, owner's Q14).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

__all__ = ["MAX_IDS", "show_in_anki_query"]

#: The most ids one search names. A change has no cap (owner's Q13), but
#: one browser search over many thousand ids is no help to a reader: the
#: first ones show where the change was made.
MAX_IDS = 1000

#: A deletion that was made leaves nothing to show.
_GONE_ONCE_MADE = frozenset({
    "anki.delete_notes", "anki.delete_deck", "anki.delete_note_type",
})

#: A creation shows only once it is made, and not after its Undo.
_EXISTS_ONLY_ONCE_MADE = frozenset({
    "anki.add_notes", "anki.create_deck", "anki.create_note_type",
    "anki.create_note_type_without_undo",
})

#: Never offered: WIMI's own row (Q14), and a media file.
_NEVER = frozenset({"anki.set_card_verdict", "anki.delete_media_file"})


def _ints(values: Iterable[Any]) -> List[int]:
    out: List[int] = []
    for v in values or []:
        if isinstance(v, int) and not isinstance(v, bool) and v > 0 and v not in out:
            out.append(v)
        if len(out) >= MAX_IDS:
            break
    return out


def _quoted(name: Any) -> Optional[str]:
    """``"name"`` for an Anki search, with Anki's own escapes: a backslash
    and a double quote are escaped, and so are ``*`` and ``_``, which a
    ``deck:`` or ``note:`` search reads as wildcards."""
    if not isinstance(name, str) or not name.strip():
        return None
    text = name.strip()
    for ch in ("\\", '"', "*", "_"):
        text = text.replace(ch, "\\" + ch)
    return f'"{text}"'


def _ids_query(prefix: str, ids: List[int]) -> Optional[str]:
    return f"{prefix}:{','.join(str(i) for i in ids)}" if ids else None


def show_in_anki_query(op_name: str, status: str, payload: Optional[Dict[str, Any]],
                       result: Any) -> Optional[str]:
    """The search *Show in Anki* opens Anki's browser at, or ``None``."""
    if not isinstance(op_name, str) or not op_name.startswith("anki."):
        return None
    if op_name in _NEVER or status == "rejected":
        return None
    if op_name in _GONE_ONCE_MADE and status in ("applied", "undone"):
        return None
    if op_name in _EXISTS_ONLY_ONCE_MADE and status != "applied":
        return None
    payload = payload if isinstance(payload, dict) else {}
    result = result if isinstance(result, dict) else {}

    if op_name == "anki.add_notes":
        return _ids_query("nid", _ints(result.get("notes")))
    if isinstance(payload.get("card_ids"), list):
        return _ids_query("cid", _ints(payload["card_ids"]))
    if isinstance(payload.get("note_ids"), list):
        return _ids_query("nid", _ints(payload["note_ids"]))
    if payload.get("note_id") is not None:
        return _ids_query("nid", _ints([payload.get("note_id")]))
    if op_name == "anki.rename_deck":
        name = result.get("new_name") if status == "applied" else payload.get("deck")
        quoted = _quoted(name)
        return f"deck:{quoted}" if quoted else None
    if payload.get("deck") is not None:
        quoted = _quoted(payload.get("deck"))
        return f"deck:{quoted}" if quoted else None
    if payload.get("note_type") is not None:
        quoted = _quoted(payload.get("note_type"))
        return f"note:{quoted}" if quoted else None
    return None
