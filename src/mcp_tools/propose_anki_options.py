"""Changing the student's Anki: deck options, scheduling and note types
(#1203 Wave 5).

The second module of change tools (plan ``docs/planning/ASSISTANT_ANKI_PLAN.md``,
*Design, 7* and *Wave 5*), on **every transport** (owner's Q9). Each tool
takes the same steps as Wave 3's (``mcp_tools.propose_anki._change``): the
change switch, the activity bar's Stop, the capability probe, read first, a
search resolved to ids, then filed and made through
``anki_access.propose_remote``. The operations are
``database.proposal_ops_anki_options``.

* ``anki_set_deck_options`` (Q3, "Everything", FSRS parameters included):
  made at once and undoable, unless the options are shared with other decks,
  when it asks first and the student chooses on the card which decks it
  changes, "this deck only" by default (Q2, Q4). With ``reschedule`` it
  is the change that also has Anki reschedule every card with FSRS, made
  through AnkiConnect's API v1 (owner, #1203 comment 16652): always asks
  first and cannot be undone (Q1, Q3), and refused on an add-on without API
  v1 or with FSRS off.
* ``anki_forget_cards``, ``anki_set_due``, ``anki_relearn_cards``,
  ``anki_set_ease`` (Q5): always ask first, cannot be undone, and refused in
  a loop run (Q11).
* ``anki_edit_note_type`` (Q6): made at once and undoable; a template or
  styling edit asks first when more than 50 notes use the note type (Q2).
* ``anki_create_note_type``: made at once and undoable where the add-on has
  API v1, else asks first and cannot be undone (*Design, 10*).
* ``anki_remove_note_type_part`` and ``anki_delete_note_type`` (API v1
  only): always ask first, cannot be undone.

**No tool here syncs** (owner's Q15, "never sync").
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from mcp.server.fastmcp import Context, FastMCP

from mcp_tools.context import ServerContext
from mcp_tools.propose_anki import _change, _guarded, _Refused, _which

__all__ = ["ANKI_OPTION_TOOLS", "DELETE_TYPE_TOO_OLD_MESSAGE", "TOOL_ACTIONS", "register"]

_SCHEDULE = ("cardsInfo", "multi", "notesInfo", "addTags")
_PRESET = ("getDeckConfig", "deckNames", "multi", "saveDeckConfig", "cloneDeckConfigId",
           "setDeckConfigId", "removeDeckConfigId")
_TYPE = ("modelNames", "findModelsByName", "findNotes")
#: A rescheduling change reads the preset and clones it through version 6;
#: the update itself is API v1's (``RESCHEDULE_V1_METHODS``), never
#: ``saveDeckConfig``.
_RESCHEDULE_PRESET = tuple(a for a in _PRESET if a != "saveDeckConfig")

#: Each tool and the AnkiConnect actions it calls, for the probe.
TOOL_ACTIONS: Dict[str, Sequence[str]] = {
    "anki_set_deck_options": _PRESET,
    "anki_forget_cards": _SCHEDULE + ("forgetCards",),
    "anki_set_due": _SCHEDULE + ("setDueDate",),
    "anki_relearn_cards": _SCHEDULE + ("relearnCards",),
    "anki_set_ease": _SCHEDULE + ("setEaseFactors",),
    "anki_edit_note_type": _TYPE,
    "anki_create_note_type": ("modelNames", "createModel", "findModelsByName"),
    "anki_remove_note_type_part": _TYPE,
    "anki_delete_note_type": _TYPE + ("deleteNotes", "multi"),
}

#: The tools, in the order they are registered.
ANKI_OPTION_TOOLS = tuple(TOOL_ACTIONS)

#: What each note-type edit asks of the add-on beyond reading the type.
_EDIT_ACTIONS: Dict[str, Sequence[str]] = {
    "add_field": ("modelFieldAdd", "modelFieldRemove", "notesInfo"),
    "rename_field": ("modelFieldRename",),
    "reposition_field": ("modelFieldReposition",),
    "field_description": ("modelFieldSetDescription",),
    "field_font": ("modelFieldSetFont",),
    "field_font_size": ("modelFieldSetFontSize",),
    "set_templates": ("updateModelTemplates",),
    "set_styling": ("updateModelStyling",),
    "add_template": ("modelTemplateAdd", "modelTemplateRemove", "notesInfo", "cardsInfo"),
    "rename_template": ("modelTemplateRename",),
    "reposition_template": ("modelTemplateReposition",),
    "find_replace": ("findAndReplaceInModels", "updateModelTemplates",
                     "updateModelStyling"),
}

#: *Design, 10*: deleting a note type needs AnkiConnect's API v1.
DELETE_TYPE_TOO_OLD_MESSAGE = (
    "Nothing was changed. The student's AnkiConnect is too old to delete a "
    "note type. They can update it in Anki under Tools, Add-ons, or delete the "
    "note type in Anki themselves.")


def _named(value: Any, what: str) -> str:
    name = str(value or "").strip()
    if not name:
        raise _Refused("bad_argument", f"Give the {what}'s name.")
    if len(name) > 200:
        raise _Refused("bad_argument", f"The {what}'s name is longer than 200 characters.")
    return name


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add Wave 5's Anki change tools to ``mcp``, on every transport (Q9)."""
    from mcp_tools.proposals import proposing_tool

    # -- deck options ---------------------------------------------------------------

    @proposing_tool(mcp, name="anki_set_deck_options", description=(
        "Change a deck's options in the student's Anki: any key of its "
        "preset, by name or dotted path, for example {\"new.delays\": [1, 10]} "
        "for learning steps, {\"lapse.delays\": [10]} for relearning steps, "
        "{\"new.perDay\": 20}, {\"desiredRetention\": 0.9} or the FSRS "
        "parameters. Read the deck's options first with anki_get_deck_options "
        "in this conversation, and use the names it shows. Made at once and "
        "marked; the student can undo it. When other decks share these "
        "options it asks the student first, and they choose on the card "
        "whether only this deck changes (it gets its own copy, the default) "
        "or every deck sharing them; scope may suggest 'this_deck' or "
        "'every_deck'. With reschedule true, Anki also reschedules every card "
        "using these options with FSRS: then name the settings as "
        "anki_get_deck_options lists them under settings_v1 (for example "
        "{\"desiredRetention\": 0.85} or fsrsParameters6), including desired "
        "retention, FSRS parameters or easy days. Rescheduling needs "
        "AnkiConnect 26.10.11 or newer and FSRS on, always asks the student "
        "first and cannot be undone from WIMI. When WIMI refuses it, tell the "
        "student the reason the refusal gives and no other: say their "
        "AnkiConnect is too old only when the refusal says so. The 6 that "
        "anki_status reports is AnkiConnect's API version, not its release."))
    def anki_set_deck_options(context: Context, deck: str, options: Dict[str, Any],
                              scope: Optional[str] = None, reschedule: bool = False,
                              rationale: Optional[str] = None) -> str:
        def build():
            from database.exceptions import ValidationError
            from database.proposal_ops_anki import _deck_name
            from database.proposal_ops_anki_options import (
                RESCHEDULE_KEY, RESCHEDULE_TOO_OLD_MESSAGE, flatten_options)
            try:
                name = _deck_name(deck)
                changes = flatten_options(options)
            except ValidationError as exc:
                raise _Refused("bad_argument", str(exc)) from None
            if not changes:
                raise _Refused("bad_argument", "Name at least one option to change.")
            if RESCHEDULE_KEY in changes:
                raise _Refused("bad_argument", (
                    f"{RESCHEDULE_KEY} is not a deck option Anki reads. To reschedule "
                    "every card, pass reschedule=true and name the settings as "
                    "anki_get_deck_options lists them under settings_v1."))
            payload: Dict[str, Any] = {"deck": name, "changes": changes}
            if scope:
                payload["scope"] = scope
            if reschedule:
                return _change(ctx, mcp, context, "anki_set_deck_options",
                               "anki.set_deck_options_rescheduling", payload,
                               rationale=rationale, needs_v1=True,
                               too_old_message=("Nothing was changed. "
                                                + RESCHEDULE_TOO_OLD_MESSAGE),
                               actions=_RESCHEDULE_PRESET, deck_options=[name])
            return _change(ctx, mcp, context, "anki_set_deck_options",
                           "anki.set_deck_options", payload,
                           rationale=rationale, actions=TOOL_ACTIONS["anki_set_deck_options"],
                           deck_options=[name])
        return _guarded(build)

    # -- scheduling (Q5) --------------------------------------------------------------

    def _schedule(context, tool, op_name, card_ids, query, rationale, **extra):
        def build():
            ids, search = _which(card_ids, query, "card")
            payload = dict(extra)
            if ids is not None:
                payload["card_ids"] = ids
            return _change(ctx, mcp, context, tool, op_name, payload,
                           rationale=rationale, cards=ids, card_search=search,
                           actions=TOOL_ACTIONS[tool])
        return _guarded(build)

    after = ("Always asks the student first and cannot be undone from WIMI. Name "
             "the cards by card_ids, or by an Anki search in query (run that search "
             "with anki_find_cards first); read them first in this conversation. "
             "Each card's note is tagged WIMI::assistant.")

    @proposing_tool(mcp, name="anki_forget_cards", description=(
        "Reset cards to new in the student's Anki: they lose their intervals "
        "and come up as new cards. " + after))
    def anki_forget_cards(context: Context, card_ids: Optional[List[int]] = None,
                          query: Optional[str] = None,
                          rationale: Optional[str] = None) -> str:
        return _schedule(context, "anki_forget_cards", "anki.forget_cards", card_ids, query,
                         rationale)

    @proposing_tool(mcp, name="anki_set_due", description=(
        "Set when cards are next due in the student's Anki, as Anki's Set due "
        "date does: days is a number of days from today (0 is today), a range "
        "such as '3-7', and '!' at the end also sets the interval. " + after))
    def anki_set_due(context: Context, days: str, card_ids: Optional[List[int]] = None,
                     query: Optional[str] = None, rationale: Optional[str] = None) -> str:
        return _schedule(context, "anki_set_due", "anki.set_due_date", card_ids, query,
                         rationale, days=days)

    @proposing_tool(mcp, name="anki_relearn_cards", description=(
        "Send review cards back to relearning in the student's Anki; Anki "
        "records a failed review on each. Only cards in review can be "
        "relearned. " + after))
    def anki_relearn_cards(context: Context, card_ids: Optional[List[int]] = None,
                           query: Optional[str] = None,
                           rationale: Optional[str] = None) -> str:
        return _schedule(context, "anki_relearn_cards", "anki.relearn_cards", card_ids,
                         query, rationale)

    @proposing_tool(mcp, name="anki_set_ease", description=(
        "Set the SM-2 ease of cards in the student's Anki, in permille (2500 "
        "is 250%, 1300 the lowest). It is not FSRS difficulty, so it does "
        "nothing in a deck that uses FSRS. " + after))
    def anki_set_ease(context: Context, ease: int, card_ids: Optional[List[int]] = None,
                      query: Optional[str] = None, rationale: Optional[str] = None) -> str:
        return _schedule(context, "anki_set_ease", "anki.set_ease_factors", card_ids, query,
                         rationale, ease=ease)

    # -- note types (Q6) ------------------------------------------------------------------

    @proposing_tool(mcp, name="anki_edit_note_type", description=(
        "Change one thing about a note type in the student's Anki. edit is one "
        "of: add_field (field, optional index), rename_field (field, "
        "new_name), reposition_field (field, index from 0), field_description "
        "(field, description), field_font (field, font), field_font_size "
        "(field, size), set_templates (templates: {\"Card 1\": {\"Front\": ..., "
        "\"Back\": ...}}), set_styling (css), add_template (template, front, "
        "back), rename_template (template, new_name), reposition_template "
        "(template, index), find_replace (find, replace, in_front, in_back, "
        "in_css). Read the note type first with anki_get_note_type in this "
        "conversation. Templates and styling are code that runs in Anki's "
        "reviewer. Made at once and marked; the student can undo it. A "
        "template or styling change asks the student first when more than 50 "
        "notes use the type. To remove a field or template use "
        "anki_remove_note_type_part."))
    def anki_edit_note_type(context: Context, note_type: str, edit: str,
                            field: Optional[str] = None, new_name: Optional[str] = None,
                            index: Optional[int] = None, description: Optional[str] = None,
                            font: Optional[str] = None, size: Optional[int] = None,
                            templates: Optional[Dict[str, Dict[str, str]]] = None,
                            css: Optional[str] = None, template: Optional[str] = None,
                            front: Optional[str] = None, back: Optional[str] = None,
                            find: Optional[str] = None, replace: Optional[str] = None,
                            in_front: bool = True, in_back: bool = True,
                            in_css: bool = True, rationale: Optional[str] = None) -> str:
        def build():
            from database.proposal_ops_anki_options import NOTE_TYPE_EDITS
            name = _named(note_type, "note type")
            kind = str(edit or "").strip()
            if kind not in NOTE_TYPE_EDITS:
                raise _Refused("bad_argument",
                               "edit is one of " + ", ".join(NOTE_TYPE_EDITS) + ".")
            given = {"field": field, "new_name": new_name, "index": index,
                     "description": description, "font": font, "size": size,
                     "templates": templates, "css": css, "template": template,
                     "front": front, "back": back, "find": find, "replace": replace}
            payload: Dict[str, Any] = {"note_type": name, "edit": kind,
                                       **{k: v for k, v in given.items() if v is not None}}
            if kind == "find_replace":
                payload.update(in_front=in_front, in_back=in_back, in_css=in_css)
            return _change(ctx, mcp, context, "anki_edit_note_type", "anki.edit_note_type",
                           payload, rationale=rationale, note_types=[name],
                           actions=tuple(TOOL_ACTIONS["anki_edit_note_type"])
                           + tuple(_EDIT_ACTIONS[kind]))
        return _guarded(build)

    @proposing_tool(mcp, name="anki_create_note_type", description=(
        "Create a note type in the student's Anki: its fields in order, and "
        "card templates as [{\"name\": \"Card 1\", \"front\": \"{{Front}}\", "
        "\"back\": \"{{FrontSide}}<hr id=answer>{{Back}}\"}], with optional css "
        "and is_cloze. Made at once and undoable (while no note uses it) when "
        "the student's AnkiConnect has API v1 (anki_status says); without it, "
        "it asks the student first and cannot be undone from WIMI."))
    def anki_create_note_type(context: Context, note_type: str, fields: List[str],
                              templates: List[Dict[str, str]], css: Optional[str] = None,
                              is_cloze: bool = False,
                              rationale: Optional[str] = None) -> str:
        def build():
            payload: Dict[str, Any] = {"note_type": _named(note_type, "note type"),
                                       "fields": fields, "templates": templates,
                                       "is_cloze": bool(is_cloze)}
            if css is not None:
                payload["css"] = css

            def op_name(found):
                return ("anki.create_note_type" if found.api_v1
                        else "anki.create_note_type_without_undo")
            return _change(ctx, mcp, context, "anki_create_note_type", op_name, payload,
                           rationale=rationale,
                           actions=TOOL_ACTIONS["anki_create_note_type"])
        return _guarded(build)

    @proposing_tool(mcp, name="anki_remove_note_type_part", description=(
        "Remove a field or a card template from a note type in the student's "
        "Anki: part is 'field' (its text goes from every note of the type) or "
        "'template' (the cards made from it are deleted with their review "
        "history). Read the note type first with anki_get_note_type in this "
        "conversation. Always asks the student first and cannot be undone "
        "from WIMI."))
    def anki_remove_note_type_part(context: Context, note_type: str, part: str, name: str,
                                   rationale: Optional[str] = None) -> str:
        def build():
            kind = str(part or "").strip()
            if kind not in ("field", "template"):
                raise _Refused("bad_argument", "part is 'field' or 'template'.")
            removal = ("modelFieldRemove",) if kind == "field" else ("modelTemplateRemove",)
            model = _named(note_type, "note type")
            return _change(ctx, mcp, context, "anki_remove_note_type_part",
                           "anki.remove_note_type_part",
                           {"note_type": model, "part": kind, "name": name},
                           rationale=rationale, note_types=[model],
                           actions=tuple(TOOL_ACTIONS["anki_remove_note_type_part"]) + removal)
        return _guarded(build)

    @proposing_tool(mcp, name="anki_delete_note_type", description=(
        "Delete a note type in the student's Anki with EVERY note of that "
        "type, their cards and their review history, as Anki's own Manage Note "
        "Types, Delete does. Read the note type first with anki_get_note_type "
        "in this conversation. Needs an AnkiConnect with API v1 (anki_status "
        "says). Always asks the student first and cannot be undone from WIMI."))
    def anki_delete_note_type(context: Context, note_type: str,
                              rationale: Optional[str] = None) -> str:
        def build():
            model = _named(note_type, "note type")
            return _change(ctx, mcp, context, "anki_delete_note_type",
                           "anki.delete_note_type", {"note_type": model},
                           rationale=rationale, note_types=[model], needs_v1=True,
                           too_old_message=DELETE_TYPE_TOO_OLD_MESSAGE,
                           actions=TOOL_ACTIONS["anki_delete_note_type"])
        return _guarded(build)
