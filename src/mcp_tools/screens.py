"""Screen tools: move WIMI's window (#984 Wave 5; owner's decision 4).

Four tools, each a command to the window's :class:`app.screen_driver.ScreenDriver`:

* ``open_screen(screen, exam_id)`` -- a named screen (``app.screen_routes``).
* ``open_subject(subject_id)`` -- a subject's deep dive.
* ``open_entry_in_form(entry_id)`` -- the entry form, on one entry: the
  way an assistant shows the student an entry it just made, a draft with
  its "Entered by the AI assistant" bubbles (#1117 Wave 3).
* ``highlight_card(card)`` -- point at one card on the Analytics page that
  is open now.

**#1117 Wave 3 retired** ``open_entry_proposal_in_form`` and
``open_note_proposal_in_quick_note``. They filled a form from a PENDING
proposal for the student to save; since Wave 2 an assistant's entry or note
is made at once, so there is no pending proposal to fill in from.
``open_entry_in_form`` replaces the first; a note is shown where it lives
(``open_subject`` for a tagged one).

**None of them can save.** There is no save, delete, submit or
profile-switch command for a tool to send (``app.screen_driver.ACTIONS``).

**Every client moves the screen at once** (#1104, owner 2026-11-23: "move
at once", which replaced #984 answer 18). Until then an outside client only
OFFERED a move, a "Go there" button the student pressed; that offer, its
``offer`` mode and its button are gone, since nothing else used them. A page
with unsaved changes, or an open dialog, still refuses.

Moving follows "Enable MCP Server" (the server only runs when it is on).

With no window (stdio), every tool answers ``screen control not
available``, with a ``hint`` naming the HTTP endpoint WIMI runs while it is
open (``mcp_tools.pane_access.STDIO_HINT``).
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

import anyio
from mcp.server.fastmcp import FastMCP

from app.screen_driver import NOT_AVAILABLE
from app.screen_routes import (
    ANALYTICS_CARDS, DESTINATIONS, ScreenRouteError, destination_url, label_of,
    page_url,
)
from mcp_tools.context import ProfileUnavailable, ServerContext, open_served_profile

__all__ = ["TOOL_NAMES", "register"]

#: The tools this module adds; they are not reads, so the read sweep
#: (tests/app/test_mcp_server_wave2.py) leaves them out.
TOOL_NAMES = (
    "open_screen", "open_subject", "open_entry_in_form", "highlight_card",
)


def _error(code: str, message: str, **extra) -> str:
    return json.dumps({"error": message, "code": code, **extra}, indent=2)


def _not_available(ctx: ServerContext) -> str:
    """No window. ``error`` stays the stable string; on stdio a ``hint``
    says where screen control is (#1104)."""
    if ctx.transport == "stdio":
        from mcp_tools.pane_access import STDIO_HINT
        return _error("screen_control_not_available", NOT_AVAILABLE, hint=STDIO_HINT)
    return _error("screen_control_not_available", NOT_AVAILABLE)


def _driver(ctx: ServerContext):
    source = ctx.screen
    if source is None:
        return None
    return source() if callable(source) else source


async def _send(driver, command: Dict[str, Any]) -> Dict[str, Any]:
    # The driver waits for the page on THIS thread; keep the server's event
    # loop free while it does.
    return await anyio.to_thread.run_sync(driver.request, command)


def _reply(result: Dict[str, Any], *, label: str, profile: str) -> str:
    if not result.get("ok"):
        return _error(result.get("code") or "refused",
                      result.get("message") or "WIMI did not do that.",
                      profile=profile)
    status = result.get("status")
    out = {"status": status, "profile": profile}
    if status == "left":
        out["message"] = f"WIMI is opening {label}. Nothing has been saved."
    elif status == "highlighted":
        out["message"] = f"WIMI is pointing at {label}."
    for key in ("route", "dirty", "dialog_open"):
        if key in result:
            out[key] = result[key]
    return json.dumps(out, indent=2)


def _resolve(ctx: ServerContext, plan):
    """Run ``plan(served, db)`` on the read-only connection, closed before
    the window is asked anything. Returns ``(served, value)`` or an error
    reply string."""
    from database.exceptions import ProfileSchemaMismatchError
    try:
        with open_served_profile(ctx) as (served, db):
            return served, plan(served, db)
    except ProfileUnavailable as exc:
        return _error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return _error(f"profile_schema_{exc.state}", str(exc))
    except ScreenRouteError as exc:
        return _error(exc.code, str(exc))
    except LookupError as exc:
        return _error("not_found", str(exc))


async def _navigate(ctx: ServerContext, plan) -> str:
    """``plan(served, db) -> (route url, label, arrival)``; then move."""
    driver = _driver(ctx)
    if driver is None:
        return _not_available(ctx)
    resolved = _resolve(ctx, plan)
    if isinstance(resolved, str):
        return resolved
    served, (url, label, arrival) = resolved
    result = await _send(driver, {
        "action": "navigate", "user_id": served.user_id, "url": url,
        "label": label, "arrival": arrival, "mode": "direct"})
    return _reply(result, label=label, profile=served.username)


def register(mcp: FastMCP, ctx: ServerContext) -> None:
    """Add the screen tools to ``mcp``."""
    screens = ", ".join(sorted(DESTINATIONS))

    @mcp.tool(description=(
        "Move WIMI's window to a screen, for the student to look at: one of "
        f"{screens}. tree-editor and session-setup need exam_id; analytics "
        "and entry-browser take one to open on that exam. Saves nothing. The "
        "screen moves at once. A page with unsaved changes or an open dialog "
        "refuses (unsaved_changes, dialog_open)."))
    async def open_screen(screen: str, exam_id: Optional[int] = None) -> str:
        def plan(_served, db):
            if exam_id is not None and not db.get_exam_context_config(exam_id):
                raise LookupError(f"Exam {exam_id} not found")
            return destination_url(screen, exam_id), label_of(screen), {}
        return await _navigate(ctx, plan)

    @mcp.tool(description=(
        "Move WIMI's window to one subject's page (its deep dive), for the "
        "student to look at. Saves nothing; the screen moves at once."))
    async def open_subject(subject_id: int) -> str:
        def plan(_served, db):
            row = db.fetchone(
                "SELECT sn.id, sn.name, ec.id AS exam_id FROM subject_nodes sn"
                " LEFT JOIN exam_contexts ec ON ec.exam_name = sn.exam_context"
                " AND ec.user_id = ? WHERE sn.id = ? AND sn.status = 'active'",
                (db.user_id, subject_id))
            if row is None:
                raise LookupError(f"Subject {subject_id} not found")
            url = page_url("subject-deep-dive",
                           {"subject": row["id"], "exam": row["exam_id"]})
            return url, f"the page for {row['name']}", {}
        return await _navigate(ctx, plan)

    @mcp.tool(description=(
        "Move WIMI's window to the entry form on one entry, for the student "
        "to look at: use it to show the student an entry you just made "
        "(propose_entry's reply names its entry_id). The entry opens as the "
        "draft it is, with each field you filled marked \"Entered by the AI "
        "assistant\"; the student goes through it and saves it themselves. "
        "Saves nothing; the screen moves at once. A page with unsaved "
        "changes or an open dialog refuses."))
    async def open_entry_in_form(entry_id: int) -> str:
        def plan(_served, db):
            row = db.fetchone(
                "SELECT qe.id, qe.question_id, qe.review_session_id FROM question_entries qe"
                " JOIN review_sessions rs ON rs.id = qe.review_session_id"
                " WHERE qe.id = ? AND rs.user_id = ?", (entry_id, db.user_id))
            if row is None:
                raise LookupError(f"Entry {entry_id} not found")
            url = page_url("entry-form", {"session_id": row["review_session_id"],
                                          "entry": row["id"]})
            name = f"entry {row['question_id']}" if row["question_id"] else "the entry"
            return url, f"the entry form, on {name}", {}
        return await _navigate(ctx, plan)

    @mcp.tool(description=(
        "Point at one card on the Analytics page that is open in WIMI now: "
        f"one of {', '.join(ANALYTICS_CARDS)}. Open Analytics first with "
        "open_screen. A card that is not shown (turned off, or nothing to "
        "show for this exam) answers card_hidden and nothing is pointed at."))
    async def highlight_card(card: str) -> str:
        driver = _driver(ctx)
        if driver is None:
            return _not_available(ctx)
        if card not in ANALYTICS_CARDS:
            return _error("unknown_card", f"There is no card called {card!r}. "
                          f"The cards are: {', '.join(ANALYTICS_CARDS)}.")
        resolved = _resolve(ctx, lambda served, _db: None)
        if isinstance(resolved, str):
            return resolved
        served, _ = resolved
        where = await _send(driver, {"action": "status", "user_id": served.user_id})
        if not where.get("ok"):
            return _reply(where, label="the card", profile=served.username)
        if where.get("route") != "analytics":
            return _error("not_on_analytics",
                          "WIMI is not showing Analytics, so there is no card "
                          "to point at. Open it first with "
                          "open_screen('analytics').", profile=served.username)
        result = await _send(driver, {"action": "highlight",
                                      "user_id": served.user_id, "card": card})
        return _reply(result, label=f"the {card} card", profile=served.username)
