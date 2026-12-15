"""The one envelope every MCP list tool returns (#984 Wave 0).

``{items, total, offset, limit, truncated, next_offset}``

* ``limit`` defaults to :data:`DEFAULT_LIMIT` and is capped at
  :data:`MAX_LIMIT`; a negative ``offset`` is read as 0.
* ``total`` is how many items the query has, not how many came back.
* ``next_offset`` is where the next page starts, or ``None`` on the last.
* The reply is kept under :data:`MAX_REPLY_BYTES` of JSON, measured on
  the very string a tool sends (:func:`dump`), by dropping
  **whole items** from the end, never by cutting one in half; when that
  happens ``truncated`` is ``True`` and ``next_offset`` points at the first
  item dropped, so nothing is lost, only deferred. At least one item is
  always returned, however large, so a page can never be empty while items
  remain.
* A long text field is cut at :data:`MAX_TEXT_CHARS` by :func:`cut_text`,
  which records the original length in the item's ``full_length`` map, so
  a reader can tell a cut from a short text.

Media is listed by metadata only; no tool puts file bytes in a reply.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional, Sequence

__all__ = [
    "DEFAULT_LIMIT", "MAX_LIMIT", "MAX_REPLY_BYTES", "MAX_TEXT_CHARS",
    "clamp", "cut_all_text", "cut_text", "dump", "envelope", "page_of",
    "reply_bytes",
]

DEFAULT_LIMIT = 25
MAX_LIMIT = 100
MAX_REPLY_BYTES = 40_000
MAX_TEXT_CHARS = 2_000


def clamp(limit: Optional[int], offset: Optional[int]) -> tuple[int, int]:
    """``(limit, offset)`` with the defaults and the cap applied."""
    if limit is None:
        limit = DEFAULT_LIMIT
    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset or 0))
    return limit, offset


def cut_text(item: dict, *fields: str) -> dict:
    """Cut each named string field of ``item`` at :data:`MAX_TEXT_CHARS`.

    A cut field's original length is recorded under
    ``item['full_length'][field]``. Fields that are absent, not strings or
    short enough are left alone. Returns ``item`` for chaining.
    """
    for field in fields:
        value = item.get(field)
        if isinstance(value, str) and len(value) > MAX_TEXT_CHARS:
            item[field] = value[:MAX_TEXT_CHARS]
            item.setdefault('full_length', {})[field] = len(value)
    return item


def cut_all_text(obj: Any) -> Any:
    """:func:`cut_text` applied to every string field of every dict inside
    ``obj``, at any depth (an entry's detail nests its text one level down).
    Returns ``obj``."""
    if isinstance(obj, dict):
        for value in list(obj.values()):
            cut_all_text(value)
        cut_text(obj, *[k for k, v in obj.items() if isinstance(v, str)])
    elif isinstance(obj, list):
        for value in obj:
            cut_all_text(value)
    return obj


def dump(obj: Any) -> str:
    """The one serialisation every tool reply goes through.

    The size cap is measured on this string and nothing else: it was once
    measured on compact JSON while replies were sent indented, and a page the
    envelope called 38 KB went out at 65 KB.
    """
    return json.dumps(obj, indent=2, default=str)


def reply_bytes(obj: Any) -> int:
    """How many bytes ``obj`` takes as a reply."""
    return len(dump(obj).encode('utf-8'))


_size = reply_bytes


def envelope(items: Sequence[Any], total: int, offset: int, limit: int) -> dict:
    """Wrap one already-fetched page, applying the reply-size cap."""
    # Text is cut before the page is measured, so a long field costs the
    # page 2,000 characters rather than an item.
    kept = cut_all_text(list(items))
    truncated = False
    while len(kept) > 1 and _size({
        'items': kept, 'total': total, 'offset': offset, 'limit': limit,
        'truncated': True, 'next_offset': offset + len(kept),
    }) > MAX_REPLY_BYTES:
        kept.pop()
        truncated = True
    end = offset + len(kept)
    return {
        'items': kept,
        'total': total,
        'offset': offset,
        'limit': limit,
        'truncated': truncated,
        'next_offset': end if end < total else None,
    }


def page_of(all_items: Iterable[Any], limit: Optional[int] = None,
            offset: Optional[int] = None) -> dict:
    """Page a list that is cheap to hold whole (a profile's exams, a tree's
    roots). For large tables, fetch one page in SQL and call
    :func:`envelope` instead."""
    limit, offset = clamp(limit, offset)
    all_items = list(all_items)
    return envelope(all_items[offset:offset + limit], len(all_items),
                    offset, limit)
