"""How the panel and the activity bar draw the assistant's Anki reads (#1203 Wave 2).

Each Anki read is one action row in the panel, drawn like the question bank
pane's rows (``app.assistant.actions``, #1079): a verb ("Find notes"), a
target (the search, the deck, "3 cards") and a result line ("12 notes").
An outside client's read is a line on the pane's activity bar in the same
words (owner's Q10 on #1203: "a line on the activity bar for each Anki read
and change"), built here by :func:`bar_line`.

Plain dicts and strings, no Qt and no database. Searches and names are cut
short and quoted, never a field's text: what the panel shows of a read is
what was asked and how much came back.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from app.browser_control import short_label

__all__ = ["ANKI_CHANGE_VERBS", "ANKI_TOOLS", "ANKI_VERBS", "bar_line", "change_bar_line",
           "finished_row", "playful", "target_of"]

ANKI_VERBS = {
    "anki_status": "Check Anki",
    "anki_list_decks": "List decks",
    "anki_find_notes": "Find notes",
    "anki_get_notes": "Read notes",
    "anki_find_cards": "Find cards",
    "anki_get_cards": "Read cards",
    "anki_get_deck_options": "Read deck options",
    "anki_list_note_types": "List note types",
    "anki_get_note_type": "Read note type",
    "anki_list_tags": "List tags",
    "anki_card_reviews": "Read reviews",
    "anki_review_stats": "Read Anki statistics",
    "anki_list_media": "List Anki media",
    "anki_view_image": "View Anki image",
    "anki_entry_cards": "Read an entry's cards",
    # #1203 Wave 3 (owner's Q15): showing a note in Anki changes nothing, so
    # it is a row like a read.
    "anki_show_in_anki": "Show in Anki",
}

#: #1203 Wave 3: the change tools. A change is not a row: the panel draws
#: the change line every change gets ("Made a change ..."), and an outside
#: client's change is a line on the activity bar in these words
#: (:func:`change_bar_line`, owner's Q10).
ANKI_CHANGE_VERBS = {
    "anki_suspend_cards": "Suspend cards",
    "anki_unsuspend_cards": "Unsuspend cards",
    "anki_move_cards": "Move cards",
    "anki_tag_notes": "Change tags",
    "anki_create_deck": "Create deck",
    "anki_rename_deck": "Rename deck",
    "anki_delete_deck": "Delete deck",
    "anki_set_card_verdict": "Set a card's verdict",
    # #1203 Wave 5: deck options, scheduling and note types.
    "anki_set_deck_options": "Change deck options",
    "anki_forget_cards": "Reset cards to new",
    "anki_set_due": "Set cards' due date",
    "anki_relearn_cards": "Relearn cards",
    "anki_set_ease": "Set cards' ease",
    "anki_edit_note_type": "Change note type",
    "anki_create_note_type": "Create note type",
    "anki_remove_note_type_part": "Remove from note type",
    "anki_delete_note_type": "Delete note type",
    # #1203 Wave 4: notes, text, images and media.
    "anki_add_notes": "Add notes",
    "anki_update_note": "Change a note",
    "anki_delete_notes": "Delete notes",
    "anki_add_image_to_note": "Add an image to a note",
    "anki_delete_media_file": "Delete an Anki media file",
}

#: What the bar says became of a change, by the reply's status.
_CHANGE_RESULTS = {
    "applied": "made",
    "pending": "waits for the student's answer",
    "rejected": "the student said no",
    "stale": "not made: it changed in Anki since",
    "failed": "not made",
}

#: The Anki tools drawn as rows.
ANKI_TOOLS = tuple(ANKI_VERBS)

#: Short results for the Anki refusals a student meets most.
ANKI_REFUSALS = {
    "anki_read_off": "refused: reading Anki is off",
    "anki_changes_off": "refused: changing Anki is off",
    "anki_closed": "refused: Anki is not open",
    "anki_action_missing": "refused: AnkiConnect is too old for this",
    "stopped": "stopped: you pressed Stop",
}


def _q(text: Any, limit: int = 40) -> str:
    shown = short_label(str(text or ""), limit)
    return f"“{shown}”" if shown else ""


def _count(n: int, one: str, many: Optional[str] = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _ids(value: Any) -> int:
    if isinstance(value, list):
        return len(value)
    return 1 if value not in (None, "") else 0


def target_of(name: str, args: Any) -> str:
    """What the row names before the reply comes: the search, the deck,
    the note type, or how many ids were asked for."""
    a = args if isinstance(args, dict) else {}
    if name in ("anki_find_notes", "anki_find_cards"):
        return _q(a.get("query"))
    if name == "anki_get_notes":
        if a.get("field"):
            return f"field {_q(a.get('field'), 30)} of note {a.get('note_ids')}"
        return _count(_ids(a.get("note_ids")), "note")
    if name in ("anki_get_cards", "anki_card_reviews"):
        return _count(_ids(a.get("card_ids")), "card")
    if name == "anki_get_deck_options":
        return _q(a.get("deck"))
    if name == "anki_get_note_type":
        return _q(a.get("name"))
    if name == "anki_list_tags" and a.get("contains"):
        return f"containing {_q(a.get('contains'), 30)}"
    if name == "anki_list_media" and a.get("pattern") not in (None, "", "*"):
        return _q(a.get("pattern"), 30)
    if name == "anki_view_image":
        return _q(a.get("filename"), 40)
    if name == "anki_entry_cards":
        return f"entry {a.get('entry_id')}"
    if name == "anki_show_in_anki":
        if a.get("note_id"):
            return f"note {a.get('note_id')}"
        if a.get("card_id"):
            return f"card {a.get('card_id')}"
        return _q(a.get("query"))
    # #1203 Wave 3: what a change names, for the activity bar's line.
    if name in ("anki_suspend_cards", "anki_unsuspend_cards", "anki_move_cards"):
        what = (f"search {_q(a.get('query'))}" if a.get("query")
                else _count(_ids(a.get("card_ids")), "card"))
        return what + (f" to {_q(a.get('deck'))}" if name == "anki_move_cards" else "")
    if name == "anki_tag_notes":
        return (f"search {_q(a.get('query'))}" if a.get("query")
                else _count(_ids(a.get("note_ids")), "note"))
    if name in ("anki_create_deck", "anki_delete_deck"):
        return _q(a.get("deck"))
    if name == "anki_rename_deck":
        return f"{_q(a.get('deck'))} to {_q(a.get('new_name'))}"
    if name == "anki_set_card_verdict":
        return f"card {a.get('card_id')} on entry {a.get('entry_id')}"
    # #1203 Wave 5: what a deck-options, scheduling or note-type change names.
    if name == "anki_set_deck_options":
        return _q(a.get("deck"))
    if name in ("anki_forget_cards", "anki_set_due", "anki_relearn_cards", "anki_set_ease"):
        return (f"search {_q(a.get('query'))}" if a.get("query")
                else _count(_ids(a.get("card_ids")), "card"))
    if name in ("anki_edit_note_type", "anki_create_note_type", "anki_delete_note_type"):
        return _q(a.get("note_type"))
    if name == "anki_remove_note_type_part":
        return f"{a.get('part') or 'part'} {_q(a.get('name'))} of {_q(a.get('note_type'))}"
    if name == "anki_add_notes":
        return _count(_ids(a.get("notes")), "note")
    if name in ("anki_update_note", "anki_add_image_to_note"):
        return f"note {a.get('note_id')}"
    if name == "anki_delete_notes":
        return (f"search {_q(a.get('query'))}" if a.get("query")
                else _count(_ids(a.get("note_ids")), "note"))
    if name == "anki_delete_media_file":
        return _q(a.get("filename"), 40)
    return ""


def _listed(reply: Dict[str, Any], one: str, many: Optional[str] = None) -> str:
    total = int(reply.get("total") or 0)
    shown = len(reply.get("items") or [])
    text = "none" if total == 0 else _count(total, one, many)
    return text + (f", listing {shown}" if 0 < shown < total else "")


def _result(name: str, reply: Dict[str, Any]) -> str:
    if name == "anki_status":
        if reply.get("read_enabled") is False:
            return "reading Anki is off"
        profile = reply.get("anki_profile")
        return f"profile {_q(profile)}" if profile else "Anki answered"
    if name == "anki_list_decks":
        return _listed(reply, "deck")
    if name == "anki_find_notes":
        return _listed(reply, "note")
    if name == "anki_find_cards":
        return _listed(reply, "card")
    if name == "anki_list_note_types":
        return _listed(reply, "note type")
    if name == "anki_list_tags":
        return _listed(reply, "tag")
    if name == "anki_list_media":
        return _listed(reply, "file")
    if name == "anki_get_notes":
        if "field" in reply:
            return f"{len(reply.get('html') or ''):,} of {int(reply.get('full_length') or 0):,} characters"
        return _count(len(reply.get("notes") or []), "note") + " read"
    if name == "anki_get_cards":
        return _count(len(reply.get("cards") or []), "card") + " read"
    if name == "anki_card_reviews":
        n = sum(len(c.get("reviews") or []) for c in reply.get("cards") or [])
        return _count(n, "review")
    if name == "anki_get_deck_options":
        shared = len(reply.get("decks_using_it") or [])
        preset = _q(reply.get("preset"))
        return (f"preset {preset}" if preset else "read") + (
            f", shared by {shared} decks" if shared > 1 else "")
    if name == "anki_get_note_type":
        return (_count(len(reply.get("fields") or []), "field") + ", "
                + _count(len(reply.get("templates") or []), "template"))
    if name == "anki_review_stats":
        return f"{int(reply.get('reviewed_today') or 0):,} reviewed today"
    if name == "anki_view_image":
        return f"{int(reply.get('bytes') or 0):,} bytes"
    if name == "anki_entry_cards":
        n = len(reply.get("cards") or [])
        where = "from Anki" if reply.get("source") == "anki" else "from WIMI's copy"
        return _count(n, "card") + f" {where}"
    if name == "anki_show_in_anki":
        return "opened in Anki's editor" if reply.get("shown") == "editor" \
            else "opened in Anki's browser"
    return "done"


def finished_row(name: str, args: Any, content: Optional[str], is_error: bool) -> Dict[str, Any]:
    """The row's ``state``, ``target`` and ``result`` for a finished Anki
    read, the pieces ``app.assistant.actions.finished_action`` draws."""
    row: Dict[str, Any] = {"target": target_of(name, args)}
    try:
        reply = json.loads(content or "")
    except (TypeError, ValueError):
        reply = None
    if is_error or not isinstance(reply, dict):
        row.update(state="error", result="failed: the tool did not answer")
        return row
    if reply.get("error"):
        code = reply.get("code") or ""
        row.update(state="error", result=ANKI_REFUSALS.get(code)
                   or "refused: " + short_label(str(reply["error"]), 70))
        return row
    row.update(state="done", result=_result(name, reply))
    return row


def playful(name: str, args: Any) -> str:
    """WIMI's words while an Anki read runs (#1090): a fixed phrase."""
    target = target_of(name, args)
    if name in ("anki_find_notes", "anki_find_cards"):
        return f"Sniffing through your Anki cards for {target}" if target else \
            "Sniffing through your Anki cards"
    if name == "anki_view_image":
        return "Peeking at a picture in Anki"
    if name == "anki_show_in_anki":
        return "Opening Anki at the card"
    return "Leafing through your Anki cards"


def bar_line(name: str, args: Any, reply: Optional[str]) -> Optional[str]:
    """The activity bar's line for an outside client's successful Anki read,
    in the panel row's words, or ``None`` for a refusal (the bar draws a
    line for what was done, as for the pane's reads)."""
    if name not in ANKI_VERBS:
        return None
    row = finished_row(name, args, reply, False)
    if row["state"] != "done":
        return None
    head = " ".join(p for p in (ANKI_VERBS[name], row["target"]) if p)
    return f"Anki: {head}: {row['result']}"


def change_bar_line(name: str, args: Any, reply: Optional[str]) -> Optional[str]:
    """The activity bar's line for an outside client's Anki change (#1203
    Wave 3, owner's Q10), or ``None`` for a refusal, which changed nothing:
    "Anki: Suspend cards 3 cards: made"."""
    if name not in ANKI_CHANGE_VERBS:
        return None
    try:
        body = json.loads(reply or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(body, dict) or (body.get("error") and not body.get("status")):
        return None
    result = _CHANGE_RESULTS.get(str(body.get("status") or ""))
    if result is None:
        return None
    if body.get("status") == "pending" and not body.get("asked_first"):
        result = "waits in WIMI's Assistant changes page"
    head = " ".join(p for p in (ANKI_CHANGE_VERBS[name], target_of(name, args)) if p)
    return f"Anki: {head}: {result}"
