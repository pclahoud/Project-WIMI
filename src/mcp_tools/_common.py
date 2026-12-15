"""What every tool module shares (#984 Wave 2).

``call(ctx, fn)`` is the one way a tool reads: open the served profile
read-only, run ``fn(db)``, close it, and serialise the result through
``_paging.dump``. Every result, a page or not, is kept under the reply
cap by :func:`fit`, so no tool can send more than ``MAX_REPLY_BYTES``
whatever the domain method returns.

Two reply rules live here because they must hold for every tool, not for
the ones somebody remembered:

* :func:`strip_efficiency` removes every key naming the efficiency score,
  at any depth (#146: the score was retired on 2026-11-17 and no payload
  carries it; this keeps a stray key from ever reaching a client).
* :func:`fit` cuts long text at ``MAX_TEXT_CHARS`` and, when a reply is
  still over the cap, drops items from the end of its longest list and
  says so under ``omitted``, so a shortened list never reads as whole.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Optional

from mcp_tools._paging import MAX_REPLY_BYTES, cut_all_text, dump, reply_bytes
from mcp_tools.context import ProfileUnavailable, ServerContext, open_served_profile

__all__ = [
    "BadArgument", "NotFound", "call", "error", "fit", "is_envelope",
    "opt_date", "require_exam", "strip_efficiency",
]


class NotFound(Exception):
    """A tool's argument names nothing in the served profile."""


class BadArgument(Exception):
    """A tool's argument is out of range; the message says what is allowed."""


def error(code: str, message: str, **extra) -> str:
    return json.dumps({"error": message, "code": code, **extra}, indent=2)


def is_envelope(value: Any) -> bool:
    return isinstance(value, dict) and {"items", "total", "next_offset"} <= set(value)


def strip_efficiency(value: Any) -> Any:
    """``value`` with every dict key containing ``efficiency`` removed, at
    any depth (#146). Returns ``value``."""
    if isinstance(value, dict):
        for key in [k for k in value if "efficiency" in str(k).lower()]:
            del value[key]
        for item in value.values():
            strip_efficiency(item)
    elif isinstance(value, list):
        for item in value:
            strip_efficiency(item)
    return value


def _lists(value: Any, path=()):
    """Every (owner dict, key, list) inside ``value``."""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, list):
                yield value, key, item
            yield from _lists(item, path + (key,))
    elif isinstance(value, list):
        for item in value:
            yield from _lists(item, path)


def fit(value: Any) -> Any:
    """``value`` with long text cut and, if still over the reply cap, its
    longest lists shortened from the end.

    A shortened list that is an envelope's ``items`` (a page, at any depth)
    keeps at least one item and moves that envelope's ``next_offset`` and
    ``truncated`` with it, so a client following ``next_offset`` reaches
    every item; it once kept the old ``next_offset`` and the dropped items
    were skipped for good. Any other shortened list is recorded in its
    owner's ``omitted`` map as ``{shown, total}``."""
    cut_all_text(value)
    if not isinstance(value, (dict, list)) or reply_bytes(value) <= MAX_REPLY_BYTES:
        return value
    totals = {}
    while reply_bytes(value) > MAX_REPLY_BYTES:
        candidates = []
        for owner, key, lst in _lists(value):
            if not lst or key == "omitted":
                continue
            paged = key == "items" and is_envelope(owner)
            if paged and len(lst) < 2:
                continue
            candidates.append((len(dump(lst)), owner, key, lst, paged))
        if not candidates:
            break
        _, owner, key, lst, paged = max(candidates, key=lambda c: c[0])
        lst.pop()
        if paged:
            end = (owner.get("offset") or 0) + len(lst)
            owner["truncated"] = True
            owner["next_offset"] = end if end < (owner.get("total") or 0) else None
            continue
        totals.setdefault((id(owner), key), len(lst) + 1)
        owner.setdefault("omitted", {})[key] = {
            "shown": len(lst), "total": totals[(id(owner), key)]}
    return value


def call(ctx: ServerContext, fn: Callable[[Any], Any]) -> str:
    """Open the served profile, run ``fn(db)``, close it, serialise."""
    from database.exceptions import ProfileSchemaMismatchError
    try:
        with open_served_profile(ctx) as (_served, db):
            # Every reply goes through fit(), envelopes included: an envelope
            # once skipped it, so a bank's description or a plan's notes went
            # out uncut, and one top-level subject nesting its whole subtree
            # sent 102 KB.
            return dump(fit(fn(db)))
    except ProfileUnavailable as exc:
        return error(exc.code, str(exc))
    except ProfileSchemaMismatchError as exc:
        return error(f"profile_schema_{exc.state}", str(exc),
                     missing_migrations=exc.missing,
                     unknown_migrations=exc.unknown)
    except NotFound as exc:
        return error("not_found", str(exc))
    except BadArgument as exc:
        return error("bad_argument", str(exc))


def require_exam(db, exam_context_id: int):
    """The exam's config, or NotFound."""
    exam = db.get_exam_context_config(exam_context_id)
    if not exam:
        raise NotFound(f"Exam {exam_context_id} not found")
    return exam


def opt_date(value: Optional[str], name: str):
    """An ISO date string as a ``date``, or BadArgument naming the field."""
    from datetime import date
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise BadArgument(f"{name} must be a date written YYYY-MM-DD, "
                          f"not {value!r}")
