"""Changing the student's Anki: cards, tags and decks (#1203 Wave 3).

The owner asked for an assistant with "full functionality to help users
manage their Anki cards" (#1203). This module is the first of the change
tools (plan ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design, 7*), on
**every transport** (owner's Q9) except ``anki_show_in_anki``, which shows a
note in Anki's own window and so needs a student at WIMI (not stdio):

* ``anki_suspend_cards``, ``anki_unsuspend_cards``, ``anki_move_cards``,
  ``anki_tag_notes``, ``anki_create_deck``, ``anki_rename_deck`` (API v1),
  made at once (``database.proposal_ops_anki``), each with its Undo;
* ``anki_delete_deck``, which always asks first and cannot be undone from
  WIMI (owner's Q1);
* ``anki_set_card_verdict``, a WIMI change (owner's Q14), and
  ``anki_show_in_anki`` (Q15), which changes nothing.

What every change tool does, in order (:func:`_change`):

1. **The change switch** (owner's Q8): ``assistant_anki_change_enabled`` with
   the read switch, read fresh. ``mcp_write_enabled`` does not gate it.
2. **The activity bar's Stop** (owner's Q10, #1203 comment 16258): an
   outside client the student stopped on the bar is refused, reads and
   changes alike, until Resume.
3. **The capability probe** (*Design, 1*), and API v1 for a rename.
4. **Read first** (#1193 Wave 7's mechanism): every card, note and deck it
   changes must have been read in this conversation, and a change named by
   an Anki search needs that search run first
   (``anki_access.unread_refusal``).
5. **The search, resolved** to ids, so the count that decides asking first
   (more than 50, owner's Q2) is of what the change really touches. There
   is no cap on a change (owner's Q13).
6. **Filed and made** through ``anki_access.propose_remote``: Anki is read
   for ``observed``, the change is recorded, and with WIMI open it is made at
   once on WIMI's one Anki worker, or, when it asks first, waits for the
   student's answer in the dialog. Over stdio it waits on WIMI's Assistant
   changes page, and WIMI's own worker makes it when the student accepts.

**No tool here syncs** (owner's Q15, "never sync").
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from mcp.server.fastmcp import Context, FastMCP

from mcp_tools._paging import dump
from mcp_tools.anki_access import (
    ANKI_ACTION_MISSING_CODE, ANKI_CLOSED_CODE, ANKI_CLOSED_MESSAGE, forget_probe,
    missing_message, probe, propose_remote, run_anki, served_switch_refusal,
    stopped_refusal, unread_refusal,
)
from mcp_tools.context import ProfileUnavailable, ServerContext
from mcp_tools.proposals import _error, batches_for, propose, proposing_tool, session_of

__all__ = ["ANKI_CHANGE_TOOLS", "RENAME_TOO_OLD_MESSAGE", "TOOL_ACTIONS", "register"]

#: Each change tool and the AnkiConnect actions it calls, for the probe.
TOOL_ACTIONS: Dict[str, Sequence[str]] = {
    "anki_suspend_cards": ("cardsInfo", "multi", "suspend", "notesInfo", "addTags"),
    "anki_unsuspend_cards": ("cardsInfo", "multi", "unsuspend", "notesInfo", "addTags"),
    "anki_move_cards": ("cardsInfo", "multi", "changeDeck", "notesInfo", "addTags"),
    "anki_tag_notes": ("notesInfo", "multi", "addTags", "removeTags"),
    "anki_create_deck": ("deckNames", "createDeck", "getDeckStats"),
    "anki_rename_deck": ("deckNames",),
    "anki_delete_deck": ("deckNames", "getDeckStats", "deleteDecks"),
    "anki_set_card_verdict": (),
    "anki_show_in_anki": ("guiBrowse", "guiEditNote"),
}

#: The change tools, in the order they are registered.
ANKI_CHANGE_TOOLS = tuple(TOOL_ACTIONS)

#: *Design, 10*: renaming a deck needs AnkiConnect's API v1.
RENAME_TOO_OLD_MESSAGE = (
    "Nothing was changed. The student's AnkiConnect is too old to rename a "
    "deck. They can update it in Anki under Tools, Add-ons, or rename the "
    "deck in Anki themselves.")


class _Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _ids(values: Any, what: str) -> List[int]:
    if isinstance(values, (int, str)) and not isinstance(values, bool):
        values = [values]
    if not isinstance(values, list) or not values:
        raise _Refused("bad_argument", f"Name at least one {what} id.")
    out: List[int] = []
    for value in values:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise _Refused("bad_argument", f"{value!r} is not a {what} id.") from None
        if isinstance(value, bool) or number <= 0:
            raise _Refused("bad_argument", f"{value!r} is not a {what} id.")
        if number not in out:
            out.append(number)
    return out


def _which(ids: Any, query: Any, what: str):
    """``(ids, None)`` or ``(None, query)``: exactly one way of naming them."""
    query = str(query or "").strip()
    if ids not in (None, [], "") and query:
        raise _Refused("bad_argument", f"Name the {what}s by id or by a search, not both.")
    if query:
        if len(query) > 2_000:
            raise _Refused("bad_argument", "The search is longer than 2,000 characters.")
        return None, query
    return _ids(ids, what), None


def _access(ctx: ServerContext, mcp):
    from mcp_tools.anki import _access as access_of
    return access_of(ctx, mcp)


def _anki_failure(ctx, session, exc) -> str:
    from app.anki.errors import AnkiErrorKind
    if exc.kind is AnkiErrorKind.UNAVAILABLE:
        forget_probe(ctx, session)
        return _error(ANKI_CLOSED_CODE, ANKI_CLOSED_MESSAGE)
    return _error("anki_failed", "Nothing was changed. Anki refused while WIMI was "
                                 f"reading it: {exc.detail or exc.kind.value}")


def _change(ctx: ServerContext, mcp, context, tool: str, op_name: Any,
            payload: Dict[str, Any], *, rationale: Optional[str],
            cards: Optional[List[int]] = None, notes: Optional[List[int]] = None,
            decks: Sequence[str] = (), card_search: Optional[str] = None,
            note_search: Optional[str] = None, needs_v1: bool = False,
            actions: Optional[Sequence[str]] = None, too_old_message: Optional[str] = None,
            deck_options: Sequence[str] = (), note_types: Sequence[str] = ()) -> str:
    """The steps every change tool takes (module docstring). Runs on a
    worker thread (``proposing_tool``).

    #1203 Wave 5 (``mcp_tools.propose_anki_options``): ``actions`` names the
    tool's AnkiConnect actions when it is not in :data:`TOOL_ACTIONS`,
    ``too_old_message`` is its sentence for an add-on without API v1, and
    ``deck_options`` / ``note_types`` must have been read whole first.
    ``op_name`` may be ``op_name(probe) -> str`` (a note type created with
    or without API v1)."""
    from app.anki.errors import AnkiError
    from database.exceptions import ProfileSchemaMismatchError
    session = session_of(context)
    try:
        refusal = served_switch_refusal(ctx, change=True)
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return _error(f"profile_schema_{exc.state}", str(exc))
    if refusal is not None:
        return _error(*refusal)
    access = _access(ctx, mcp)
    stopped = stopped_refusal(access)
    if stopped is not None:
        return _error(*stopped)
    try:
        found = probe(ctx, session)
    except AnkiError as exc:
        return _anki_failure(ctx, session, exc)
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    wanted = list(TOOL_ACTIONS[tool] if actions is None else actions) + (
        ["findCards"] if card_search else []) + (
        ["findNotes"] if note_search else [])
    missing = found.missing(wanted)
    if missing:
        return _error(ANKI_ACTION_MISSING_CODE, missing_message(missing))
    if needs_v1 and not found.api_v1:
        return _error("anki_too_old", too_old_message or RENAME_TOO_OLD_MESSAGE)
    if callable(op_name):  # #1203 Wave 5: the operation depends on the add-on
        op_name = op_name(found)
    unread = unread_refusal(ctx, session, cards=cards or (), notes=notes or (),
                            decks=decks, card_search=card_search,
                            note_search=note_search, deck_options=deck_options,
                            note_types=note_types)
    if unread is not None:
        return _error(*unread)
    if card_search or note_search:
        try:
            if card_search:
                payload["card_ids"] = run_anki(ctx, lambda c: c.find_cards(card_search))
            else:
                payload["note_ids"] = run_anki(ctx, lambda c: c.find_notes(note_search))
        except AnkiError as exc:
            return _anki_failure(ctx, session, exc)
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        key = "card_ids" if card_search else "note_ids"
        if not payload[key]:
            return _error("nothing_found", "Nothing was changed: that search finds "
                                           f"no {'cards' if card_search else 'notes'}.")
    return propose_remote(ctx, op_name, payload, access=access, tool=tool,
                          rationale=rationale, session=session,
                          batches=batches_for(ctx))


def _guarded(build):
    """Run ``build()``; an argument refusal is a reply."""
    try:
        return build()
    except _Refused as exc:
        return _error(exc.code, exc.message)


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the Anki change tools to ``mcp``: every transport (Q9), but
    ``anki_show_in_anki`` only where there is a window."""

    @proposing_tool(mcp, name="anki_suspend_cards", description=(
        "Suspend cards in the student's Anki, so they stop coming up for "
        "review. Name them by card_ids, or by an Anki search in query (run "
        "that search with anki_find_cards first). Read the cards first in "
        "this conversation. Made at once and marked; the student can undo it. "
        "More than 50 cards asks the student first. Each card's note is "
        "tagged WIMI::assistant."))
    def anki_suspend_cards(context: Context, card_ids: Optional[List[int]] = None,
                           query: Optional[str] = None,
                           rationale: Optional[str] = None) -> str:
        return _cards(context, "anki_suspend_cards", "anki.suspend_cards", card_ids,
                      query, rationale)

    @proposing_tool(mcp, name="anki_unsuspend_cards", description=(
        "Unsuspend cards in the student's Anki, so they come up for review "
        "again. Name them by card_ids, or by an Anki search in query (run "
        "that search with anki_find_cards first). Read the cards first in "
        "this conversation. Made at once and marked; the student can undo it. "
        "More than 50 cards asks the student first."))
    def anki_unsuspend_cards(context: Context, card_ids: Optional[List[int]] = None,
                             query: Optional[str] = None,
                             rationale: Optional[str] = None) -> str:
        return _cards(context, "anki_unsuspend_cards", "anki.unsuspend_cards", card_ids,
                      query, rationale)

    @proposing_tool(mcp, name="anki_move_cards", description=(
        "Move cards to another deck in the student's Anki (Anki makes the "
        "deck if it does not exist; use Parent::Child for a subdeck). Name "
        "them by card_ids, or by an Anki search in query (run that search with "
        "anki_find_cards first). Read the cards first in this conversation. "
        "Made at once and marked; the student can undo it, which moves each "
        "card back. More than 50 cards asks the student first."))
    def anki_move_cards(context: Context, deck: str, card_ids: Optional[List[int]] = None,
                        query: Optional[str] = None,
                        rationale: Optional[str] = None) -> str:
        return _cards(context, "anki_move_cards", "anki.move_cards", card_ids, query,
                      rationale, deck=deck)

    def _cards(context, tool, op_name, card_ids, query, rationale, **extra):
        def build():
            ids, search = _which(card_ids, query, "card")
            payload = dict(extra)
            if ids is not None:
                payload["card_ids"] = ids
            return _change(ctx, mcp, context, tool, op_name, payload,
                           rationale=rationale, cards=ids, card_search=search)
        return _guarded(build)

    @proposing_tool(mcp, name="anki_tag_notes", description=(
        "Add and remove the student's own tags on notes in their Anki (tags "
        "hold no spaces; Parent::Child is a tag hierarchy). Name the notes by "
        "note_ids, or by an Anki search in query (run that search with "
        "anki_find_notes first). Read the notes first in this conversation. "
        "Made at once and marked; the student can undo it, which takes back "
        "exactly what it added and puts back what it removed. More than 50 "
        "notes asks the student first. WIMI's own tags (WIMI::assistant) are "
        "WIMI's, not yours to add or remove."))
    def anki_tag_notes(context: Context, add: Optional[List[str]] = None,
                       remove: Optional[List[str]] = None,
                       note_ids: Optional[List[int]] = None, query: Optional[str] = None,
                       rationale: Optional[str] = None) -> str:
        def build():
            ids, search = _which(note_ids, query, "note")
            payload: Dict[str, Any] = {"add": add or [], "remove": remove or []}
            if ids is not None:
                payload["note_ids"] = ids
            return _change(ctx, mcp, context, "anki_tag_notes", "anki.tag_notes",
                           payload, rationale=rationale, notes=ids, note_search=search)
        return _guarded(build)

    @proposing_tool(mcp, name="anki_create_deck", description=(
        "Create an empty deck in the student's Anki (Parent::Child makes a "
        "subdeck). Made at once and marked; the student can undo it while the "
        "deck is still empty."))
    def anki_create_deck(context: Context, deck: str,
                         rationale: Optional[str] = None) -> str:
        return _change(ctx, mcp, context, "anki_create_deck", "anki.create_deck",
                       {"deck": deck}, rationale=rationale)

    @proposing_tool(mcp, name="anki_rename_deck", description=(
        "Rename a deck in the student's Anki; its subdecks move with it. Look "
        "at the deck first with anki_list_decks in this conversation. Needs "
        "an AnkiConnect with API v1 (anki_status says). Made at once and "
        "marked; the student can undo it."))
    def anki_rename_deck(context: Context, deck: str, new_name: str,
                         rationale: Optional[str] = None) -> str:
        return _change(ctx, mcp, context, "anki_rename_deck", "anki.rename_deck",
                       {"deck": deck, "new_name": new_name}, rationale=rationale,
                       decks=[str(deck or "").strip()], needs_v1=True)

    @proposing_tool(mcp, name="anki_delete_deck", description=(
        "Delete a deck in the student's Anki, with its subdecks and EVERY card "
        "in them and their review history. Look at the deck first with "
        "anki_list_decks in this conversation. Always asks the student first "
        "and waits for their answer, and cannot be undone from WIMI. To keep "
        "the cards, move them with anki_move_cards first."))
    def anki_delete_deck(context: Context, deck: str,
                         rationale: Optional[str] = None) -> str:
        return _change(ctx, mcp, context, "anki_delete_deck", "anki.delete_deck",
                       {"deck": deck}, rationale=rationale,
                       decks=[str(deck or "").strip()])

    @proposing_tool(mcp, name="anki_set_card_verdict", description=(
        "Say whether one of the Anki cards WIMI matched to an entry is for "
        "that mistake: verdict 'confirmed' (shown first on the entry), "
        "'not_for_entry' (set aside for that entry) or 'none' (clear it). "
        "Read the entry's cards with anki_entry_cards first. A change in "
        "WIMI, not in Anki: made at once and marked; the student can undo it."))
    def anki_set_card_verdict(context: Context, entry_id: int, card_id: int,
                              verdict: str, rationale: Optional[str] = None) -> str:
        return _verdict(context, entry_id, card_id, verdict, rationale)

    def _verdict(context, entry_id, card_id, verdict, rationale):
        from database.exceptions import ProfileSchemaMismatchError
        session = session_of(context)
        try:
            refusal = served_switch_refusal(ctx, change=True)
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except ProfileSchemaMismatchError as exc:
            return _error(f"profile_schema_{exc.state}", str(exc))
        if refusal is not None:
            return _error(*refusal)
        access = _access(ctx, mcp)
        stopped = stopped_refusal(access)
        if stopped is not None:
            return _error(*stopped)
        try:
            card = _ids(card_id, "card")[0]
        except _Refused as exc:
            return _error(exc.code, exc.message)
        unread = unread_refusal(ctx, session, cards=[card])
        if unread is not None:
            return _error(*unread)
        payload = {"entry_id": entry_id, "card_id": card, "verdict": verdict}
        reply = propose(ctx, "anki.set_card_verdict", payload, rationale=rationale,
                        session=session, batches=batches_for(ctx))
        if access is not None and access.is_outside and access.outside is not None:
            from app.assistant.anki_actions import change_bar_line
            line = change_bar_line("anki_set_card_verdict", payload, reply)
            if line:
                access.outside.record(access.client, line)
        return reply

    from mcp_tools.pane_access import PANE_TRANSPORTS
    if ctx.transport not in PANE_TRANSPORTS:
        return

    @mcp.tool(name="anki_show_in_anki", description=(
        "Show the student a note or cards in Anki's own window: note_id opens "
        "that note in Anki's editor; card_id or an Anki search in query opens "
        "Anki's browser on them. Changes nothing, and never syncs. Anki must "
        "be open on this computer."))
    async def anki_show_in_anki(context: Context, note_id: Optional[int] = None,
                                card_id: Optional[int] = None,
                                query: Optional[str] = None) -> str:
        import anyio
        args = {"note_id": note_id, "card_id": card_id, "query": query}
        session = session_of(context)
        access = _access(ctx, mcp)
        reply = await anyio.to_thread.run_sync(
            lambda: _show(ctx, session, access, note_id, card_id, query))
        if access is not None and access.is_outside and access.outside is not None:
            from app.assistant.anki_actions import bar_line
            line = bar_line("anki_show_in_anki", args, reply)
            if line:
                access.outside.record(access.client, line)
        return reply


def _show(ctx: ServerContext, session, access, note_id, card_id, query) -> str:
    """Open Anki's editor at a note, or its browser at cards. Needs the read
    switch: it reads nothing out, but it reaches the student's Anki."""
    from contextlib import nullcontext

    from app.anki.errors import AnkiError
    from database.exceptions import ProfileSchemaMismatchError
    given = [v for v in (note_id, card_id, query) if v not in (None, "")]
    if len(given) != 1:
        return _error("bad_argument", "Give one of note_id, card_id or query.")
    try:
        refusal = served_switch_refusal(ctx)
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return _error(f"profile_schema_{exc.state}", str(exc))
    if refusal is not None:
        return _error(*refusal)
    stopped = stopped_refusal(access)
    if stopped is not None:
        return _error(*stopped)
    try:
        if note_id not in (None, ""):
            target = ("editor", _ids(note_id, "note")[0])
        elif card_id not in (None, ""):
            target = ("browser", f"cid:{_ids(card_id, 'card')[0]}")
        else:
            text = str(query).strip()
            if len(text) > 2_000:
                raise _Refused("bad_argument", "The search is longer than 2,000 characters.")
            target = ("browser", text)
    except _Refused as exc:
        return _error(exc.code, exc.message)

    def work(client):
        if target[0] == "editor":
            client.gui_edit_note(target[1])
            return {"shown": "editor", "note_id": target[1]}
        shown = client.gui_browse(target[1])
        return {"shown": "browser", "query": target[1], "cards_shown": len(shown)}

    outside = access is not None and access.is_outside
    with access.acting() if outside else nullcontext():
        try:
            found = probe(ctx, session)
            missing = found.missing(TOOL_ACTIONS["anki_show_in_anki"])
            if missing:
                return _error(ANKI_ACTION_MISSING_CODE, missing_message(missing))
            return dump(run_anki(ctx, work))
        except AnkiError as exc:
            from app.anki.errors import AnkiErrorKind
            if exc.kind is AnkiErrorKind.UNAVAILABLE:
                forget_probe(ctx, session)
                return _error(ANKI_CLOSED_CODE, ANKI_CLOSED_MESSAGE)
            return _error("anki_failed", "Anki refused while WIMI was opening its "
                                         f"window: {exc.detail or exc.kind.value}")
        except ProfileUnavailable as exc:
            return _error(exc.code, str(exc))
        except ValueError as exc:
            return _error("bad_argument", str(exc))
