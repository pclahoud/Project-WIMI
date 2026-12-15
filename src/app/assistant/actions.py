"""What the panel shows of the assistant's actions in the question bank pane (#1079).

Owner, 2026-11-21 (#1079 comment 14585, then the coordinator's record of the
owner's choice): the actions are drawn like Claude Code's action lines. One
compact row per action -- a status dot, a bold verb and its target
("Click  “Go to next page”", "Read  next.amboss.com") -- and under it one
indented result line ("⎿ loaded “Question 2”", "⎿ declined: you answered
Don't"). While a turn runs, the panel's step line says what the current tool
call is doing ("Step 4 of 50: clicking “Go to next page”").

This module turns a tool call and its reply into those pieces, as plain
dicts, with no Qt and no database: :func:`describe_call` for the step line,
:func:`running_action` when a call starts and :func:`finished_action` when
its reply arrives. The conversation's transcript uses :func:`finished_action`
too, so a reopened past conversation (#1077) draws its saved actions the same
way.

The chat-line rules of #1078 and #1079 hold here: the host only, never an
address; typed text only when it is 40 characters or fewer and never from a
password field (which the reply says, ``password``); everything else cut
short. The page draws every piece with ``textContent``.

#1090 (owner, 2026-11-21): the assistant is WIMI the Fox. Each row carries a
``kind`` (:data:`TOOL_KINDS`), which picks the fox's pose in the panel
(``wimi_fox.js``), and while it runs a ``playful`` line from a fixed list per
kind (:func:`playful_words`): "Sniffing out “next page”", "Following the trail
to next.amboss.com". The words come from this module, never from the model.
When the row finishes, its verb and target return to the plain fact and the
result line is unchanged, so nothing is hidden. The step line uses the same
words ("Step 4 of 50: Sniffing out “next page”").
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from app.browser_control import BROWSER_TOOL_NAMES, host_of, short_label

from .anki_actions import ANKI_TOOLS, ANKI_VERBS, finished_row as anki_finished_row
from .anki_actions import playful as anki_playful, target_of as anki_target_of
from .memory import MEMORY_TOOLS, memory_action

__all__ = ["ACTION_TOOLS", "TOOL_KINDS", "action_kind", "describe_call",
           "finished_action", "playful_words", "running_action"]

READ_TOOL = "read_bank_page"
#: The page's code (#1106), drawn as a Read row of its own.
CODE_TOOL = "read_bank_page_code"
#: #1153 Wave 5: the page's images listed (a Read row of its own), and one
#: copied onto an entry. The copy is NOT a row: it files a change, and a
#: change's line in the panel ("Made a change ... you can undo it") is
#: drawn only for a call that is not a row, so it is drawn as the notice
#: "WIMI copied an image from <host> to an entry" and then that line, as
#: every other image an assistant adds.
IMAGES_TOOL = "bank_list_images"
COPY_IMAGE_TOOL = "add_bank_image_to_entry"

#: The tools drawn as action rows: the pane's control and its reads, and
#: the assistant's memory (#1089: "Remembered for AMBOSS ...").
ACTION_TOOLS = (tuple(BROWSER_TOOL_NAMES) + (READ_TOOL, CODE_TOOL, IMAGES_TOOL)
                + tuple(MEMORY_TOOLS) + tuple(ANKI_TOOLS))

_VERBS = {
    "bank_navigate": "Open", "bank_back": "Back", "bank_reload": "Reload",
    "bank_scroll": "Scroll", "bank_find": "Find", "bank_click": "Click",
    "bank_type": "Type", "bank_press_key": "Press", READ_TOOL: "Read",
    "bank_snapshot": "Map", CODE_TOOL: "Read code", IMAGES_TOOL: "List images",
    # #1203 Wave 2: the assistant's reads of the student's Anki.
    **ANKI_VERBS,
}

#: Which pose and which words each tool gets (#1090). A tool not listed has
#: the kind ``"tool"``: the thinking pose and plain words. #1089's memory
#: tools are listed by name so their rows, when they are drawn, get the
#: pencil; a tool named differently there is one line here.
TOOL_KINDS = {
    "bank_find": "find", READ_TOOL: "read", CODE_TOOL: "read", IMAGES_TOOL: "read",
    "bank_click": "click", "bank_press_key": "key",
    "bank_type": "type",
    "bank_navigate": "navigate", "bank_back": "back", "bank_reload": "reload",
    "bank_scroll": "scroll", "bank_snapshot": "snapshot",
    "remember": "remember", "update_memory": "update_memory",
    "forget_memory": "forget",
    # #1203 Wave 2: an Anki read takes the reading pose.
    **{name: "read" for name in ANKI_TOOLS},
}


def action_kind(name: Any) -> str:
    """The kind of a tool call, ``"tool"`` for one with no pose of its own."""
    return TOOL_KINDS.get(str(name or ""), "tool")


#: Short results for the refusals a student meets most.
_REFUSALS = {
    "not_allowed": "declined: you answered Don’t",
    "not_answered": "declined: no answer within a minute",
    "waiting_for_student": "not saved yet: WIMI asks you again",
    "queued_for_student": "kept for you to allow after the run",
    "removal_refused": "refused: nothing is removed inside a run",
    "stopped": "stopped: you pressed Stop",
    "browser_control_off": "refused: controlling the bank page is off",
    "bank_read_off": "refused: reading the bank page is off",
    "pane_blank": "refused: the pane is empty",
    "local_file": "refused: a file from this computer",
    "pdf_viewer": "refused: a PDF cannot be read",
    "not_a_web_address": "refused: not a web address",
    "key_not_allowed": "refused: not a key WIMI presses",
    "frame": "refused: inside a frame of the page",
    "covered": "refused: something covers it",
    "backdrop_changed_page": "stopped: closing the menu changed the page",
    "not_found": "refused: nothing on the page matches",
    "gone": "refused: the page changed; find it again",
    "stale_ref": "refused: an old ref; map the page again",
    "bad_ref": "refused: no such ref",
    "bad_selector": "refused: not a valid CSS selector",
    "past_end": "refused: past the end of the code",
    "one_target": "refused: give one part only",
    "bad_offset": "refused: not a valid offset",
}


def _q(text: Any, limit: int = 40) -> str:
    shown = short_label(str(text or ""), limit)
    return f"“{shown}”" if shown else ""


def _args(args: Any) -> Dict[str, Any]:
    return args if isinstance(args, dict) else {}


def _target_from_args(name: str, args: Dict[str, Any]) -> str:
    if name in ANKI_TOOLS:
        return anki_target_of(name, args)
    if name == "bank_navigate":
        return host_of(str(args.get("url") or "")) or short_label(str(args.get("url") or ""), 40)
    if name == "bank_find":
        return _q(args.get("text"))
    if name in ("bank_click", "bank_scroll", "bank_type"):
        if args.get("ref"):
            target = f"ref {short_label(str(args['ref']), 12)}"
        elif args.get("label"):
            target = _q(args["label"])
        elif args.get("match") not in (None, ""):
            target = f"match {args['match']}"
        elif args.get("selector"):
            target = _q(args["selector"])
        else:
            target = ""
        if name == "bank_type":
            return f"into {target}" if target else "into the focused field"
        if name == "bank_scroll" and not target:
            where = args.get("where") or "down"
            return str(where) if where in ("top", "bottom") else f"{where}"
        return target
    if name == "bank_press_key":
        return short_label(str(args.get("key") or ""), 20)
    if name == CODE_TOOL:
        if args.get("ref"):
            return f"ref {short_label(str(args['ref']), 12)}"
        if args.get("selector"):
            return _q(args["selector"])
    return ""


def _field(args: Dict[str, Any]) -> str:
    if args.get("ref"):
        return f"ref {short_label(str(args['ref']), 12)}"
    if args.get("label"):
        return _q(args["label"])
    if args.get("match") not in (None, ""):
        return f"match {args['match']}"
    if args.get("selector"):
        return _q(args["selector"])
    return ""


def playful_words(name: str, args: Any) -> str:
    """WIMI's words for a tool call while it runs (#1090): a fixed phrase per
    kind with the same target the row shows (a host, never an address; a
    label cut to 40 characters; never the typed text). ``""`` for a tool with
    no kind of its own."""
    a = _args(args)
    kind = action_kind(name)
    if name in ANKI_TOOLS:
        return anki_playful(name, a)
    if kind == "find":
        target = _q(a.get("text"))
        return f"Sniffing out {target}" if target else "Sniffing around the page"
    if name == CODE_TOOL:
        return "Nosing through the page's code"
    if name == IMAGES_TOOL:
        return "Eyeing the pictures on the page"
    if name == COPY_IMAGE_TOOL:
        return "Fetching a picture from the page"
    if kind == "read":
        return "Magnifying glass out on the bank page"
    if kind == "snapshot":
        return "Mapping the page"
    if kind == "click":
        target = _field(a)
        return f"Pawing at {target}" if target else "Pawing at the page"
    if kind == "key":
        key = short_label(str(a.get("key") or ""), 20)
        return f"Tapping {key}" if key else "Tapping a key"
    if kind == "type":
        target = _field(a)
        return f"Jotting into {target}" if target else "Jotting into the field"
    if kind == "navigate":
        host = _target_from_args(name, a)
        return f"Following the trail to {host}" if host else "Following the trail"
    if kind == "back":
        return "Doubling back a page"
    if kind == "reload":
        return "Taking a fresh look at the page"
    if kind == "scroll":
        target = _field(a)
        if target:
            return f"Combing down to {target}"
        where = a.get("where")
        if where in ("top", "bottom"):
            return f"Combing to the {where}"
        return "Combing the page"
    if kind == "remember":
        return "Jotting it down"
    if kind == "update_memory":
        return "Tidying a note"
    if kind == "forget":
        return "Crossing out a note"
    return ""


def describe_call(name: str, args: Any) -> str:
    """What the step line says a tool call is doing, before it answers: WIMI's
    words for a kind it knows (#1090), else the tool's name."""
    return playful_words(name, args) or ("Using " + str(name or "a tool").replace("_", " "))


def running_action(name: str, args: Any) -> Dict[str, Any]:
    """``{"action": {...}}`` for an action tool that has just started, else
    ``{}``."""
    if name not in ACTION_TOOLS:
        return {}
    if name in MEMORY_TOOLS:
        row = memory_action(name, args, None, False, running=True)
        row.update(kind=action_kind(name), playful=playful_words(name, args))
        return {"action": row}
    return {"action": {"tool": name, "kind": action_kind(name), "verb": _VERBS[name],
                       "state": "running", "playful": playful_words(name, args),
                       "target": _target_from_args(name, _args(args)), "result": ""}}


def _loaded(reply: Dict[str, Any]) -> str:
    if reply.get("still_loading"):
        return "still loading"
    title = _q(reply.get("title"))
    return f"loaded {title}" if title else "page loaded"


def finished_action(name: str, args: Any, content: Optional[str],
                    is_error: bool) -> Dict[str, Any]:
    """``{"action": {...}}`` for an action tool's reply, else ``{}``. The
    state is ``done`` or ``error``; ``result`` is the line under the row."""
    if name not in ACTION_TOOLS:
        return {}
    if name in MEMORY_TOOLS:
        row = memory_action(name, args, content, is_error)
        row["kind"] = action_kind(name)
        return {"action": row}
    a = _args(args)
    row: Dict[str, Any] = {"tool": name, "kind": action_kind(name), "verb": _VERBS[name],
                           "target": _target_from_args(name, a)}
    if name in ANKI_TOOLS:
        row.update(anki_finished_row(name, a, content, is_error))
        return {"action": row}
    try:
        reply = json.loads(content or "")
    except (TypeError, ValueError):
        reply = None
    if is_error or not isinstance(reply, dict):
        row.update(state="error", result="failed: the tool did not answer")
        return {"action": row}
    if reply.get("error"):
        code = reply.get("code") or ""
        result = _REFUSALS.get(code) or ("refused: " + short_label(str(reply["error"]), 70))
        row.update(state="error", result=result)
        return {"action": row}
    host = reply.get("host") or ""
    row["state"] = "done"
    if name == "bank_navigate":
        row["target"] = host or row["target"]
        row["result"] = _loaded(reply)
    elif name in ("bank_back", "bank_reload"):
        row["target"] = host
        row["result"] = _loaded(reply)
    elif name == "bank_scroll":
        moved = reply.get("moved")
        if reply.get("scrolled_to"):
            row["result"] = "in view"
        elif moved == 0:
            row["result"] = "did not move"
        else:
            row["result"] = f"moved {abs(int(moved or 0)):,} px" + (
                ", at the bottom" if reply.get("at_bottom") else
                ", at the top" if reply.get("at_top") else "")
    elif name == "bank_find":
        total = int(reply.get("total") or 0)
        shown = len(reply.get("matches") or [])
        row["result"] = ("no matches" if total == 0 else "1 match" if total == 1
                         else f"{total:,} matches" + (f", showing {shown}" if shown < total else ""))
    elif name == "bank_click":
        if reply.get("label"):
            row["target"] = _q(reply["label"])
        row["result"] = (f"opened {_q(reply.get('title'))}".rstrip() if reply.get("navigated")
                         else "done")
        if reply.get("closed_backdrop"):
            # #1096: WIMI clicked a menu's backdrop away first.
            row["result"] = "closed a menu’s backdrop, then " + row["result"]
    elif name == "bank_type":
        field = reply.get("field")
        row["target"] = f"into {_q(field)}" if field else "into a field"
        text = str(a.get("text") or "")
        if reply.get("password"):
            row["result"] = "typed into a password field"
        elif len(text) <= 40:
            row["result"] = f"typed {_q(text)}"
        else:
            row["result"] = f"typed {len(text):,} characters"
        if reply.get("closed_backdrop"):
            row["result"] = "closed a menu’s backdrop, then " + row["result"]
    elif name == "bank_press_key":
        row["target"] = reply.get("key") or row["target"]
        row["result"] = (f"opened {_q(reply.get('title'))}".rstrip() if reply.get("navigated")
                         else "done")
    elif name == "bank_snapshot":
        row["target"] = host
        total = int(reply.get("total") or 0)
        shown = len(reply.get("items") or [])
        row["result"] = (f"{total:,} element{'' if total == 1 else 's'} to press or type into"
                         + (f", listing {shown}" if shown < total else ""))
    elif name == CODE_TOOL:
        part = row["target"]
        row["target"] = f"{host}, {part}" if host and part else (host or part)
        html = reply.get("html") or ""
        offset = int(reply.get("offset") or 0)
        full = int(reply.get("full_length") or 0)
        if offset or reply.get("cut"):
            row["result"] = (f"characters {offset + 1:,} to {offset + len(html):,} "
                             f"of {full:,}")
        else:
            row["result"] = f"{len(html):,} character{'' if len(html) == 1 else 's'} of code"
    elif name == IMAGES_TOOL:
        row["target"] = host
        total = int(reply.get("total") or 0)
        shown = len(reply.get("items") or [])
        row["result"] = (("no images" if total == 0 else "1 image" if total == 1
                          else f"{total:,} images")
                         + (f", listing {shown}" if shown < total else ""))
    elif name == READ_TOOL:
        row["target"] = host
        text = reply.get("text") or ""
        count = len(text)
        row["result"] = (f"{count:,} character{'' if count == 1 else 's'} read"
                         + (", cut to fit" if reply.get("cut") else ""))
    return {"action": row}
