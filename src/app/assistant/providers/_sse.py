"""Server-sent events framing, for both wire adapters.

Per the HTML living standard's event-stream rules, as far as these two
APIs use them: ``event:`` names the event, ``data:`` lines accumulate
(joined with newlines), a blank line dispatches, a line starting with ``:``
is a comment, and one space after the colon is dropped. A stream that ends
without a final blank line still dispatches what it gathered.
"""
from __future__ import annotations

from typing import AsyncIterator, Optional, Tuple

__all__ = ["iter_sse"]


async def iter_sse(lines: AsyncIterator[str]) -> AsyncIterator[Tuple[Optional[str], str]]:
    """Yield ``(event_name_or_None, data)`` for each dispatched event."""
    event: Optional[str] = None
    data: list = []
    async for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data:
                yield event, "\n".join(data)
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
        # "id" and "retry" carry nothing these APIs need.
    if data:
        yield event, "\n".join(data)
