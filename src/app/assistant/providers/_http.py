"""The HTTP half both adapters share: one streamed POST, its failures
mapped to sentences, and its body handed over as lines.

The key travels only in the request header built by the adapter; nothing
here logs a header, a body or an exception's repr (which for httpx can
carry the request), so a key cannot reach WIMI's log through this path.
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, Callable, Dict, Optional

import httpx

from .base import CancelToken, Event, Failure
from .errors import failure_for_exception, failure_for_status, malformed

__all__ = ["TIMEOUT", "error_detail", "stream_post"]

#: Connect fast, but give a model a long time between chunks: a large local
#: model on a laptop can think for a minute before its first token.
TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)


def error_detail(body: bytes) -> Optional[str]:
    """The provider's own error message from a JSON error body, if any.
    Both APIs put it at ``error.message``."""
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return None
    err = obj.get("error") if isinstance(obj, dict) else None
    if isinstance(err, dict):
        return err.get("message")
    if isinstance(err, str):
        return err
    return None


async def stream_post(*, url: str, headers: Dict[str, str], body: Dict[str, Any],
                      transport: Optional[httpx.AsyncBaseTransport],
                      kind: str, endpoint: Optional[str], model: str,
                      cancel: CancelToken,
                      parse: Callable[[AsyncIterator[str]], AsyncIterator[Event]],
                      reasoning: Optional[str] = None,
                      ) -> AsyncIterator[Event]:
    """POST ``body`` and yield ``parse``'s events from the streamed reply.

    ``parse`` gets the body as lines, already cut off at the first line read
    after ``cancel`` is set: that is THE cancel check, one per chunk. Leaving
    the ``async with`` closes the response, which is what stops the provider
    generating.
    """
    async def lines(resp: httpx.Response) -> AsyncIterator[str]:
        async for line in resp.aiter_lines():
            if cancel.is_set():
                return
            yield line

    try:
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT) as client:
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                if resp.status_code != 200:
                    detail = error_detail(await resp.aread())
                    yield failure_for_status(resp.status_code, kind=kind,
                                             endpoint=endpoint, model=model,
                                             detail=detail, reasoning=reasoning)
                    return
                async for event in parse(lines(resp)):
                    if cancel.is_set():
                        return
                    yield event
                    if isinstance(event, Failure):
                        return
    except httpx.HTTPError as exc:
        yield failure_for_exception(exc, kind=kind, endpoint=endpoint)
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        yield malformed()
